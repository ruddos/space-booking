from datetime import datetime, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from auth import create_access_token
from database import async_session_maker, init_db
from main import app
from models import (
    Booking, BookingStatus, Payment, PaymentMethod, PaymentStatus, Room, User, UserRole,
)


@pytest.mark.asyncio
async def test_input_validation_and_email_normalization():
    await init_db()
    ts = int(datetime.now().timestamp() * 1000)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_short_pwd = await client.post(
            "/api/auth/register",
            json={"email": f"v1_{ts}@space.ru", "full_name": "Тест", "password": "1"},
        )
        assert r_short_pwd.status_code == 422

        r_empty_name = await client.post(
            "/api/auth/register",
            json={"email": f"v2_{ts}@space.ru", "full_name": "", "password": "password123"},
        )
        assert r_empty_name.status_code == 422

        r_bad_phone = await client.post(
            "/api/auth/register",
            json={"email": f"v3_{ts}@space.ru", "full_name": "Тест", "phone": "abc", "password": "password123"},
        )
        assert r_bad_phone.status_code == 422

        r_dup_case = await client.post(
            "/api/auth/register",
            json={"email": "Admin@Space.ru", "full_name": "Дубль", "password": "password123"},
        )
        assert r_dup_case.status_code == 400

        r_contact = await client.post(
            "/api/contact",
            json={"name": "", "email": "x@space.ru", "topic": "", "message": ""},
        )
        assert r_contact.status_code == 422

        r_promo = await client.post(
            "/api/promo/validate",
            json={"code": "WELCOME", "total_amount": -100},
        )
        assert r_promo.status_code == 422


@pytest.mark.asyncio
async def test_user_cascade_delete_studio_check_and_whitespace_rejection():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        room = (await session.execute(select(Room).where(Room.is_active == True).limit(1))).scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    ts = int(datetime.now().timestamp() * 1000)
    future_day = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    uid = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_reg = await client.post(
                "/api/auth/register",
                json={"email": f"delbook_{ts}@space.ru", "full_name": "Клиент С Бронью", "password": "password123"},
            )
            assert r_reg.status_code == 201
            uid = r_reg.json()["user"]["id"]
            u_headers = {"Authorization": f"Bearer {r_reg.json()['access_token']}"}

            r_book = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{future_day}T12:00:00",
                },
            )
            assert r_book.status_code == 201

            r_del_me = await client.delete("/api/auth/me", headers=u_headers)
            assert r_del_me.status_code == 200
            uid = None

            r_bad_studio = await client.post(
                "/api/admin/rooms",
                headers=admin_headers,
                json={"name": f"BadStudio-{ts}", "price_per_hour": 2000, "capacity": 5, "studio_id": 999999},
            )
            assert r_bad_studio.status_code == 404

            r_studios = await client.get("/api/admin/studios", headers=admin_headers)
            assert r_studios.status_code == 200
            assert len(r_studios.json()) >= 1

            r_ws_contact = await client.post(
                "/api/contact",
                json={"name": "     ", "email": "x@space.ru", "topic": "     ", "message": "          "},
            )
            assert r_ws_contact.status_code == 422

            r_ws_reg = await client.post(
                "/api/auth/register",
                json={"email": f"ws_{ts}@space.ru", "full_name": "    ", "password": "password123"},
            )
            assert r_ws_reg.status_code == 422
    finally:
        if uid:
            async with async_session_maker() as session:
                u = await session.get(User, uid)
                if u:
                    await session.delete(u)
                await session.commit()


@pytest.mark.asyncio
async def test_admin_receipt_uses_owner_email_and_user_delete_recalculates_room_rating():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        base_room = (await session.execute(select(Room).limit(1))).scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    now = datetime.now()
    ts = int(now.timestamp() * 1000)
    temp_room_id = None
    temp_user_id = None
    temp_booking_id = None

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_room = await client.post(
                "/api/admin/rooms",
                headers=admin_headers,
                json={
                    "studio_id": base_room.studio_id,
                    "name": f"Rating Recalc {ts}",
                    "category": "Фотостудия",
                    "description": "Проверка пересчета рейтинга при удалении пользователя",
                    "price_per_hour": 1500,
                    "area": 40,
                    "capacity": 4,
                    "metro": "Сокол",
                    "address": "ул. Рейтинговая, 1",
                },
            )
            assert r_room.status_code == 201
            temp_room_id = r_room.json()["id"]

            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "email": f"owner_{ts}@space.ru",
                    "password": "Password123",
                    "full_name": "Владелец Чека",
                    "phone": "+79991112233",
                },
            )
            assert r_reg.status_code == 201
            temp_user_id = r_reg.json()["user"]["id"]
            owner_headers = {"Authorization": f"Bearer {r_reg.json()['access_token']}"}

            async with async_session_maker() as session:
                b = Booking(
                    user_id=temp_user_id,
                    room_id=temp_room_id,
                    booking_number=f"RCE-{ts}",
                    start_time=now - timedelta(days=2, hours=2),
                    end_time=now - timedelta(days=2),
                    status=BookingStatus.COMPLETED,
                    total_price=3000,
                )
                session.add(b)
                await session.flush()
                session.add(Payment(
                    payment_number=f"PAY-RCE-{ts}",
                    booking_id=b.id,
                    amount=3000,
                    status=PaymentStatus.PAID,
                    payment_method=PaymentMethod.CARD,
                    paid_at=now - timedelta(days=2, hours=3),
                ))
                await session.commit()
                temp_booking_id = b.id

            r_rec = await client.get(f"/api/bookings/{temp_booking_id}/receipt", headers=admin_headers)
            assert r_rec.status_code == 200
            assert r_rec.json()["customer"]["email"] == f"owner_{ts}@space.ru"

            r_rev = await client.post(
                f"/api/rooms/{temp_room_id}/reviews",
                headers=owner_headers,
                json={"booking_id": temp_booking_id, "rating": 4, "text": "Отличная площадка для теста"},
            )
            assert r_rev.status_code == 201

            r_room_before = await client.get(f"/api/rooms/{temp_room_id}")
            assert r_room_before.json()["reviews_count"] == 1
            assert r_room_before.json()["rating"] == 4.0

            r_del_u = await client.delete(f"/api/admin/users/{temp_user_id}", headers=admin_headers)
            assert r_del_u.status_code == 200
            temp_user_id = None
            temp_booking_id = None

            r_room_after = await client.get(f"/api/rooms/{temp_room_id}")
            assert r_room_after.json()["reviews_count"] == 0
            assert r_room_after.json()["rating"] == 0.0
    finally:
        async with async_session_maker() as session:
            if temp_booking_id:
                b = await session.get(Booking, temp_booking_id)
                if b:
                    await session.delete(b)
            if temp_user_id:
                u = await session.get(User, temp_user_id)
                if u:
                    await session.delete(u)
            if temp_room_id:
                r = await session.get(Room, temp_room_id)
                if r:
                    await session.delete(r)
            await session.commit()
