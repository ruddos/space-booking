from datetime import datetime
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from auth import create_access_token
from database import async_session_maker, init_db
from main import app
from models import User, UserRole


@pytest.mark.asyncio
async def test_admin_crud_entities():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        client_user = (await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))).scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    client_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(client_user.id), 'email': client_user.email, 'role': 'client'})}"
    }

    ts = int(datetime.now().timestamp() * 1000)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Клиент не может создавать зал -> 403
        forbidden_res = await client.post(
            "/api/admin/rooms",
            headers=client_headers,
            json={"name": "Nope", "price_per_hour": 1000, "capacity": 5},
        )
        assert forbidden_res.status_code == 403

        # 1. Room CRUD
        r_create = await client.post(
            "/api/admin/rooms",
            headers=admin_headers,
            json={
                "name": f"TestRoom-{ts}",
                "category": "Фотостудия",
                "price_per_hour": 3000,
                "capacity": 12,
                "area": 75,
                "amenities": ["Циклорама", "Гримёрка"],
            },
        )
        assert r_create.status_code == 201
        room_id = r_create.json()["id"]
        assert len(r_create.json()["amenities"]) == 2

        r_update = await client.patch(
            f"/api/admin/rooms/{room_id}",
            headers=admin_headers,
            json={"price_per_hour": 3500, "amenities": ["Парковка"]},
        )
        assert r_update.status_code == 200
        assert r_update.json()["price_per_hour"] == 3500
        assert [a["name"] for a in r_update.json()["amenities"]] == ["Парковка"]

        r_del = await client.delete(f"/api/admin/rooms/{room_id}", headers=admin_headers)
        assert r_del.status_code == 200
        assert r_del.json()["status"] == "deleted"

        # 2. Service CRUD
        s_create = await client.post(
            "/api/admin/services",
            headers=admin_headers,
            json={"name": f"Дым-{ts}", "category": "equipment", "price": 900, "is_per_hour": False},
        )
        assert s_create.status_code == 201
        svc_id = s_create.json()["id"]

        s_upd = await client.patch(
            f"/api/admin/services/{svc_id}",
            headers=admin_headers,
            json={"price": 1200},
        )
        assert s_upd.status_code == 200
        assert s_upd.json()["price"] == 1200

        s_del = await client.delete(f"/api/admin/services/{svc_id}", headers=admin_headers)
        assert s_del.status_code == 200
        assert s_del.json()["status"] == "deleted"

        # 3. PromoCode CRUD
        p_create = await client.post(
            "/api/admin/promo-codes",
            headers=admin_headers,
            json={"code": f"test{ts}", "discount_percent": 20, "max_uses": 10},
        )
        assert p_create.status_code == 201
        assert p_create.json()["code"] == f"TEST{ts}"
        promo_id = p_create.json()["id"]

        p_upd = await client.patch(
            f"/api/admin/promo-codes/{promo_id}",
            headers=admin_headers,
            json={"discount_percent": 25},
        )
        assert p_upd.status_code == 200
        assert p_upd.json()["discount_percent"] == 25

        p_del = await client.delete(f"/api/admin/promo-codes/{promo_id}", headers=admin_headers)
        assert p_del.status_code == 200
        assert p_del.json()["status"] == "deleted"

        # 4. BlogPost CRUD
        b_create = await client.post(
            "/api/admin/blog/posts",
            headers=admin_headers,
            json={"title": f"Пост {ts}", "category": "Гайды", "description": "Полезный текст для статьи"},
        )
        assert b_create.status_code == 201
        post_id = b_create.json()["id"]

        b_upd = await client.patch(
            f"/api/admin/blog/posts/{post_id}",
            headers=admin_headers,
            json={"title": f"Обновленный пост {ts}"},
        )
        assert b_upd.status_code == 200
        assert b_upd.json()["title"] == f"Обновленный пост {ts}"

        b_del = await client.delete(f"/api/admin/blog/posts/{post_id}", headers=admin_headers)
        assert b_del.status_code == 200
        assert b_del.json()["status"] == "deleted"


@pytest.mark.asyncio
async def test_user_profile_edit_and_admin_users_crud():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    ts = int(datetime.now().timestamp() * 1000)
    transport = ASGITransport(app=app)
    created_ids = []
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            u_create = await client.post(
                "/api/admin/users",
                headers=admin_headers,
                json={
                    "email": f"u_{ts}@space.ru",
                    "full_name": "Иван Тестовый",
                    "phone": "+79990001122",
                    "password": "password123",
                    "role": "client",
                },
            )
            assert u_create.status_code == 201
            uid = u_create.json()["id"]
            created_ids.append(uid)

            u_headers = {
                "Authorization": f"Bearer {create_access_token({'sub': str(uid), 'email': f'u_{ts}@space.ru', 'role': 'client'})}"
            }
            me_upd = await client.patch(
                "/api/auth/me",
                headers=u_headers,
                json={"full_name": "Иван Обновлённый", "phone": "+79990009988"},
            )
            assert me_upd.status_code == 200
            assert me_upd.json()["full_name"] == "Иван Обновлённый"
            assert me_upd.json()["phone"] == "+79990009988"

            adm_upd = await client.patch(
                f"/api/admin/users/{uid}",
                headers=admin_headers,
                json={"full_name": "Иван Админский", "role": "admin"},
            )
            assert adm_upd.status_code == 200
            assert adm_upd.json()["full_name"] == "Иван Админский"
            assert adm_upd.json()["role"] == "admin"

            self_del = await client.delete(f"/api/admin/users/{admin.id}", headers=admin_headers)
            assert self_del.status_code == 400

            adm_del = await client.delete(f"/api/admin/users/{uid}", headers=admin_headers)
            assert adm_del.status_code == 200
            assert adm_del.json()["status"] == "deleted"
            created_ids.remove(uid)

            u2_res = await client.post(
                "/api/auth/register",
                json={
                    "email": f"u2_{ts}@space.ru",
                    "full_name": "Временный Клиент",
                    "password": "password123",
                },
            )
            assert u2_res.status_code == 201
            u2_id = u2_res.json()["user"]["id"]
            created_ids.append(u2_id)
            u2_headers = {"Authorization": f"Bearer {u2_res.json()['access_token']}"}

            del_me = await client.delete("/api/auth/me", headers=u2_headers)
            assert del_me.status_code == 200
            created_ids.remove(u2_id)
    finally:
        if created_ids:
            async with async_session_maker() as session:
                for uid in created_ids:
                    u = await session.get(User, uid)
                    if u:
                        await session.delete(u)
                await session.commit()
