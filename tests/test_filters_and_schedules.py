from datetime import datetime, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from auth import create_access_token
from database import async_session_maker, init_db
from main import app
from models import Booking, Room, User, UserRole


@pytest.mark.asyncio
async def test_backend_filters_search_and_sorting():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Каталог: фильтр по площади area_range=l (>100 м2)
        res_area = await client.get("/api/rooms", params={"area_range": "l"})
        assert res_area.status_code == 200
        rooms_l = res_area.json()
        assert len(rooms_l) > 0
        assert all(r["area"] > 100 for r in rooms_l)

        # 2. Каталог: фильтр по особенностям (features=cyclorama,makeup)
        res_feat = await client.get("/api/rooms", params=[("features", "cyclorama"), ("features", "makeup")])
        assert res_feat.status_code == 200
        rooms_feat = res_feat.json()
        assert len(rooms_feat) > 0
        for r in rooms_feat:
            text_blob = (r.get("description") or "").lower() + " " + " ".join(a["name"].lower() for a in r["amenities"])
            assert "циклорам" in text_blob
            assert "грим" in text_blob

        # 3. Каталог: поиск по адресу
        res_addr = await client.get("/api/rooms", params={"search": "Большая Садовая"})
        assert res_addr.status_code == 200
        assert any("Большая Садовая" in r["address"] for r in res_addr.json())

        # 4. Каталог: сортировка cheap / expensive
        res_cheap = await client.get("/api/rooms", params={"sort": "cheap"})
        assert res_cheap.status_code == 200
        prices_cheap = [r["price_per_hour"] for r in res_cheap.json()]
        assert prices_cheap == sorted(prices_cheap)

        res_exp = await client.get("/api/rooms", params={"sort": "expensive"})
        assert res_exp.status_code == 200
        prices_exp = [r["price_per_hour"] for r in res_exp.json()]
        assert prices_exp == sorted(prices_exp, reverse=True)

        # 5. Блог и услуги: поиск
        res_blog = await client.get("/api/blog/posts", params={"search": "циклорам"})
        assert res_blog.status_code == 200
        assert len(res_blog.json()) >= 1

        res_svc = await client.get("/api/services", params={"category": "equipment"})
        assert res_svc.status_code == 200
        assert all(s["category"] == "equipment" for s in res_svc.json())

        # 6. Админка: фильтрация залов, броней и пользователей на бэке
        res_adm_rooms = await client.get("/api/admin/rooms", headers=admin_headers, params={"search": "Moody"})
        assert res_adm_rooms.status_code == 200
        assert any(r["name"] == "Moody" for r in res_adm_rooms.json())

        res_adm_users = await client.get("/api/admin/users", headers=admin_headers, params={"role": "admin", "search": "admin@"})
        assert res_adm_users.status_code == 200
        assert len(res_adm_users.json()) >= 1
        assert all(u["role"] == "admin" for u in res_adm_users.json())

        res_adm_bookings = await client.get("/api/admin/bookings", headers=admin_headers, params={"status": "cancelled"})
        assert res_adm_bookings.status_code == 200
        assert all(b["status"] == "cancelled" for b in res_adm_bookings.json())


@pytest.mark.asyncio
async def test_midnight_schedule_conflict_and_rooms_filters_pagination():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        client_user = (await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))).scalar_one()
        base_room = (await session.execute(select(Room).limit(1))).scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    client_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(client_user.id), 'email': client_user.email, 'role': 'client'})}"
    }

    target_date = (datetime.now() + timedelta(days=40)).date()
    next_date = target_date + timedelta(days=1)
    dow = target_date.weekday()
    ts = int(datetime.now().timestamp() * 1000)
    temp_room_id = None
    midnight_booking_id = None

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_room = await client.post(
                "/api/admin/rooms",
                headers=admin_headers,
                json={
                    "studio_id": base_room.studio_id,
                    "name": f"Night Hall {ts}",
                    "category": "Фотостудия",
                    "description": "Тестовый зал с работой до полуночи",
                    "price_per_hour": 3000,
                    "area": 60,
                    "capacity": 8,
                    "metro": "Тверская",
                    "address": "ул. Тестовая, 1",
                },
            )
            assert r_room.status_code == 201
            temp_room_id = r_room.json()["id"]

            r_sched = await client.put(
                f"/api/admin/rooms/{temp_room_id}/schedules",
                headers=admin_headers,
                json=[{"day_of_week": dow, "open_time": "18:00:00", "close_time": "00:00:00"}],
            )
            assert r_sched.status_code == 200

            r_slots = await client.get(
                f"/api/rooms/{temp_room_id}/available-slots",
                params={"date": target_date.strftime("%Y-%m-%d")},
            )
            assert r_slots.status_code == 200
            slot_times = [s["time"] for s in r_slots.json()["slots"]]
            assert slot_times == ["18:00", "19:00", "20:00", "21:00", "22:00", "23:00"]

            r_ev = await client.get(
                "/api/rooms",
                params={"date": target_date.strftime("%Y-%m-%d"), "time_of_day": "evening", "search": f"Night Hall {ts}"},
            )
            assert r_ev.status_code == 200
            assert len(r_ev.json()) == 1
            assert "18:00" in r_ev.json()[0]["today_available_slots"]

            r_morn = await client.get(
                "/api/rooms",
                params={"date": target_date.strftime("%Y-%m-%d"), "time_of_day": "morning", "search": f"Night Hall {ts}"},
            )
            assert r_morn.status_code == 200
            assert r_morn.json() == []

            r_bad_tod = await client.get("/api/rooms", params={"time_of_day": "midnight"})
            assert r_bad_tod.status_code == 400

            r_bad_cross = await client.post(
                "/api/bookings",
                headers=client_headers,
                json={
                    "room_id": temp_room_id,
                    "start_time": f"{target_date.strftime('%Y-%m-%d')}T22:00:00",
                    "end_time": f"{next_date.strftime('%Y-%m-%d')}T01:00:00",
                },
            )
            assert r_bad_cross.status_code == 400

            r_mid_book = await client.post(
                "/api/bookings",
                headers=client_headers,
                json={
                    "room_id": temp_room_id,
                    "start_time": f"{target_date.strftime('%Y-%m-%d')}T22:00:00",
                    "end_time": f"{next_date.strftime('%Y-%m-%d')}T00:00:00",
                },
            )
            assert r_mid_book.status_code == 201
            midnight_booking_id = r_mid_book.json()["id"]

            r_conflict_hours = await client.put(
                f"/api/admin/rooms/{temp_room_id}/schedules",
                headers=admin_headers,
                json=[{"day_of_week": dow, "open_time": "18:00:00", "close_time": "22:00:00"}],
            )
            assert r_conflict_hours.status_code == 409

            r_conflict_drop = await client.put(
                f"/api/admin/rooms/{temp_room_id}/schedules",
                headers=admin_headers,
                json=[],
            )
            assert r_conflict_drop.status_code == 409

            r_all = await client.get("/api/rooms")
            assert r_all.status_code == 200
            if len(r_all.json()) >= 2:
                r_page = await client.get("/api/rooms", params={"limit": 1, "offset": 1})
                assert r_page.status_code == 200
                assert len(r_page.json()) == 1
                assert r_page.json()[0]["id"] == r_all.json()[1]["id"]

            r_adm_page = await client.get("/api/admin/rooms", headers=admin_headers, params={"limit": 1, "offset": 0})
            assert r_adm_page.status_code == 200
            assert len(r_adm_page.json()) <= 1
    finally:
        async with async_session_maker() as session:
            if midnight_booking_id:
                b = await session.get(Booking, midnight_booking_id)
                if b:
                    await session.delete(b)
            if temp_room_id:
                r = await session.get(Room, temp_room_id)
                if r:
                    await session.delete(r)
            await session.commit()
