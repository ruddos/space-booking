from datetime import datetime, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from main import app
from auth import create_access_token, hash_password
from database import async_session_maker, init_db
from models import (
    User, Room, Booking, BookingStatus, UserRole, PromoCode, Service,
    ServiceCategory, Schedule, Review, Payment, PaymentStatus, PaymentMethod
)
from services.pricing_service import calculate_pricing_breakdown
from main import calculate_slots


@pytest.mark.asyncio
async def test_completed_status_and_revenue_only_completed():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()

        room_res = await session.execute(select(Room).limit(1))
        room = room_res.scalar_one()

        now = datetime.now()
        ts = int(now.timestamp() * 1000)

        # 1. Прошедшая оплаченная подтвержденная бронь -> должна стать COMPLETED и войти в выручку
        b_past_confirmed = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"CMP-{ts}",
            start_time=now - timedelta(days=3, hours=2),
            end_time=now - timedelta(days=3),
            status=BookingStatus.CONFIRMED,
            total_price=10000,
        )
        # 1б. Прошедшая, но НЕоплаченная бронь -> станет COMPLETED, но НЕ должна попасть в выручку
        b_past_unpaid = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"UNP-{ts}",
            start_time=now - timedelta(days=6, hours=2),
            end_time=now - timedelta(days=6),
            status=BookingStatus.CONFIRMED,
            total_price=7777,
        )
        # 2. Будущая подтвержденная бронь -> остается CONFIRMED и НЕ входит в выручку
        b_future_confirmed = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"FUT-{ts}",
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3, hours=2),
            status=BookingStatus.CONFIRMED,
            total_price=25000,
        )
        # 3. Прошедшая pending бронь -> остается PENDING и НЕ входит в выручку
        b_past_pending = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"PND-{ts}",
            start_time=now - timedelta(days=4, hours=2),
            end_time=now - timedelta(days=4),
            status=BookingStatus.PENDING,
            total_price=5000,
        )
        session.add_all([b_past_confirmed, b_past_unpaid, b_future_confirmed, b_past_pending])
        await session.flush()
        session.add(Payment(
            payment_number=f"PAY-CMP-{ts}",
            booking_id=b_past_confirmed.id,
            amount=10000,
            status=PaymentStatus.PAID,
            payment_method=PaymentMethod.CARD,
            paid_at=now - timedelta(days=3, hours=3),
        ))
        await session.commit()
        past_id, unpaid_id, future_id, pending_id = b_past_confirmed.id, b_past_unpaid.id, b_future_confirmed.id, b_past_pending.id

        # Считаем ожидаемую выручку по уже существующим оплаченным COMPLETED записям + новая
        existing_completed_res = await session.execute(
            select(Booking).options(selectinload(Booking.payments)).where(Booking.status == BookingStatus.COMPLETED)
        )
        existing_rev = sum(b.total_price for b in existing_completed_res.scalars().all() if b.is_paid)
        expected_revenue = existing_rev + 10000

    token = create_access_token(data={"sub": str(admin.id), "email": admin.email, "role": "admin"})
    headers = {"Authorization": f"Bearer {token}"}

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            stats_res = await client.get("/api/admin/stats", headers=headers)
            assert stats_res.status_code == 200
            stats = stats_res.json()
            assert stats["revenue"] == expected_revenue

            bookings_res = await client.get("/api/admin/bookings", headers=headers)
            assert bookings_res.status_code == 200
            by_id = {b["id"]: b for b in bookings_res.json()}
            assert by_id[past_id]["status"] == "completed"
            assert by_id[past_id]["is_paid"] is True
            assert by_id[unpaid_id]["is_paid"] is False
            assert by_id[future_id]["status"] == "confirmed"
            assert by_id[pending_id]["status"] == "pending"
    finally:
        # Очистка тестовых записей
        async with async_session_maker() as session:
            for bid in (past_id, unpaid_id, future_id, pending_id):
                obj = await session.get(Booking, bid)
                if obj:
                    await session.delete(obj)
            await session.commit()


@pytest.mark.asyncio
async def test_cancellation_reason_past_forbidden_and_restore_rules():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()

        room_res = await session.execute(select(Room).limit(1))
        room = room_res.scalar_one()

        now = datetime.now()
        ts = int(now.timestamp() * 1000)

        b_past = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"PST-{ts}",
            start_time=now - timedelta(days=2, hours=2),
            end_time=now - timedelta(days=2),
            status=BookingStatus.PENDING,
            total_price=2000,
        )
        b_past_cancelled = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"PSC-{ts}",
            start_time=now - timedelta(days=5, hours=2),
            end_time=now - timedelta(days=5),
            status=BookingStatus.CANCELLED,
            total_price=2000,
        )
        b_future = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"FTR-{ts}",
            start_time=now + timedelta(days=10),
            end_time=now + timedelta(days=10, hours=2),
            status=BookingStatus.CONFIRMED,
            total_price=4000,
        )
        session.add_all([b_past, b_past_cancelled, b_future])
        await session.commit()
        past_id, past_canc_id, future_id = b_past.id, b_past_cancelled.id, b_future.id

    token = create_access_token(data={"sub": str(admin.id), "email": admin.email, "role": "admin"})
    headers = {"Authorization": f"Bearer {token}"}

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Прошедшую запись нельзя отменить (ни клиенту, ни админу)
            res_past_client = await client.patch(
                f"/api/bookings/{past_id}/cancel",
                headers=headers,
                json={"reason": "Передумал"},
            )
            assert res_past_client.status_code == 400

            res_past_admin = await client.patch(
                f"/api/admin/bookings/{past_id}/status",
                headers=headers,
                json={"status": "cancelled", "cancellation_reason": "Тест"},
            )
            assert res_past_admin.status_code == 400

            # 2. Отмененную запись в прошлом нельзя "вернуть"
            res_past_restore = await client.post(
                f"/api/admin/bookings/{past_canc_id}/restore",
                headers=headers,
            )
            assert res_past_restore.status_code == 400

            res_past_pending = await client.patch(
                f"/api/admin/bookings/{past_canc_id}/status",
                headers=headers,
                json={"status": "pending"},
            )
            assert res_past_pending.status_code == 400

            # 3. Отмена будущей записи без причины -> ошибка
            res_no_reason = await client.patch(
                f"/api/bookings/{future_id}/cancel",
                headers=headers,
                json={},
            )
            assert res_no_reason.status_code == 422

            res_admin_no_reason = await client.patch(
                f"/api/admin/bookings/{future_id}/status",
                headers=headers,
                json={"status": "cancelled"},
            )
            assert res_admin_no_reason.status_code == 400

            # 4. Отмена будущей записи с причиной -> 200 и причина сохранена
            res_cancel_ok = await client.patch(
                f"/api/bookings/{future_id}/cancel",
                headers=headers,
                json={"reason": "Перенесли дату съемки"},
            )
            assert res_cancel_ok.status_code == 200
            data_cancel = res_cancel_ok.json()
            assert data_cancel["status"] == "cancelled"
            assert data_cancel["cancellation_reason"] == "Перенесли дату съемки"

            # 5. Попытка вернуть подтвержденную бронь в статус pending -> 400
            res_bad_restore = await client.patch(
                f"/api/admin/bookings/{future_id}/status",
                headers=headers,
                json={"status": "pending"},
            )
            assert res_bad_restore.status_code == 400

            # 6. Восстановление через /restore -> возвращает в confirmed и очищает причину
            res_restore_ok = await client.post(
                f"/api/admin/bookings/{future_id}/restore",
                headers=headers,
            )
            assert res_restore_ok.status_code == 200
            data_restored = res_restore_ok.json()
            assert data_restored["status"] == "confirmed"
            assert data_restored["cancellation_reason"] is None
    finally:
        async with async_session_maker() as session:
            for bid in (past_id, past_canc_id, future_id):
                obj = await session.get(Booking, bid)
                if obj:
                    await session.delete(obj)
            await session.commit()


@pytest.mark.asyncio
async def test_admin_crud_entities():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()

        client_res = await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))
        client_user = client_res.scalar_one()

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
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    ts = int(datetime.now().timestamp() * 1000)
    transport = ASGITransport(app=app)
    created_ids = []
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Админ создает пользователя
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

            # 2. Сам пользователь редактирует свой профиль через PATCH /api/auth/me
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

            # 3. Админ меняет данные и роль пользователя через PATCH /api/admin/users/{id}
            adm_upd = await client.patch(
                f"/api/admin/users/{uid}",
                headers=admin_headers,
                json={"full_name": "Иван Админский", "role": "admin"},
            )
            assert adm_upd.status_code == 200
            assert adm_upd.json()["full_name"] == "Иван Админский"
            assert adm_upd.json()["role"] == "admin"

            # 4. Админ не может удалить сам себя -> 400
            self_del = await client.delete(f"/api/admin/users/{admin.id}", headers=admin_headers)
            assert self_del.status_code == 400

            # 5. Админ удаляет тестового пользователя
            adm_del = await client.delete(f"/api/admin/users/{uid}", headers=admin_headers)
            assert adm_del.status_code == 200
            assert adm_del.json()["status"] == "deleted"
            created_ids.remove(uid)

            # 6. Самостоятельное удаление аккаунта через DELETE /api/auth/me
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


@pytest.mark.asyncio
async def test_backend_filters_search_and_sorting():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()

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
async def test_promo_services_interval_slots_and_reviews_fixes():
    await init_db()
    async with async_session_maker() as session:
        user_res = await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))
        client_user = user_res.scalar_one()
        room_res = await session.execute(select(Room).where(Room.is_active == True).limit(1))
        room = room_res.scalar_one()

        ts = int(datetime.now().timestamp() * 1000)
        exhausted_promo = PromoCode(code=f"EXH{ts}", discount_percent=50, max_uses=1, current_uses=1, is_active=True)
        limited_promo = PromoCode(code=f"LIM{ts}", discount_percent=10, max_uses=2, current_uses=0, is_active=True)
        inactive_svc = Service(name=f"OldSvc{ts}", category=ServiceCategory.EXTRA, price=500, is_per_hour=False, is_active=False)
        session.add_all([exhausted_promo, limited_promo, inactive_svc])
        await session.commit()
        exh_id, lim_id, inact_svc_id = exhausted_promo.id, limited_promo.id, inactive_svc.id

    # 1. calculate_pricing_breakdown не применяет исчерпанный промокод
    bd = calculate_pricing_breakdown(
        price_per_hour=2000,
        start_time=datetime(2026, 12, 9, 10, 0),
        end_time=datetime(2026, 12, 9, 12, 0),
        promo_code=exhausted_promo,
    )
    assert bd["promo_discount_amount"] == 0
    assert bd["final_total"] == 4000

    # 2. calculate_slots не выдает обрезанный слот 22:00 при закрытии в 22:30
    from datetime import time as dt_time
    sched = Schedule(room_id=1, day_of_week=2, open_time=dt_time(20, 0), close_time=dt_time(22, 30))
    slots = calculate_slots(sched, [], (datetime.now() + timedelta(days=3)).date())
    assert [s.time for s in slots] == ["20:00", "21:00"]

    u_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(client_user.id), 'email': client_user.email, 'role': 'client'})}"
    }
    future_day = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")
    next_day = (datetime.now() + timedelta(days=15)).strftime("%Y-%m-%d")
    created_booking_id = None

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 3. Исчерпанный промокод отклоняется при создании брони -> 400
            r_exh = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{future_day}T12:00:00",
                    "promo_code": f"EXH{ts}",
                },
            )
            assert r_exh.status_code == 400

            # 4. Неактивная услуга отклоняется -> 400
            r_inact = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{future_day}T12:00:00",
                    "service_ids": [inact_svc_id],
                },
            )
            assert r_inact.status_code == 400

            # 5. Многодневная бронь и некратная часу бронь отклоняются -> 400
            r_multiday = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{next_day}T12:00:00",
                },
            )
            assert r_multiday.status_code == 400

            r_frac = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{future_day}T11:59:00",
                },
            )
            assert r_frac.status_code == 400

            # 6. Валидная бронь с промокодом увеличивает current_uses, а при отмене возвращает его
            r_ok = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{future_day}T12:00:00",
                    "promo_code": f"LIM{ts}",
                },
            )
            assert r_ok.status_code == 201
            created_booking_id = r_ok.json()["id"]

            async with async_session_maker() as s2:
                p_after_create = await s2.get(PromoCode, lim_id)
                assert p_after_create.current_uses == 1

            r_canc = await client.patch(
                f"/api/bookings/{created_booking_id}/cancel",
                headers=u_headers,
                json={"reason": "Изменились планы"},
            )
            assert r_canc.status_code == 200

            async with async_session_maker() as s3:
                p_after_cancel = await s3.get(PromoCode, lim_id)
                assert p_after_cancel.current_uses == 0
    finally:
        async with async_session_maker() as session:
            if created_booking_id:
                b = await session.get(Booking, created_booking_id)
                if b:
                    await session.delete(b)
            for cls, oid in ((PromoCode, exh_id), (PromoCode, lim_id), (Service, inact_svc_id)):
                obj = await session.get(cls, oid)
                if obj:
                    await session.delete(obj)
            await session.commit()


@pytest.mark.asyncio
async def test_payment_lifecycle_receipt_math_pending_review_and_favorites():
    await init_db()
    async with async_session_maker() as session:
        user_res = await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))
        client_user = user_res.scalar_one()
        room_res = await session.execute(select(Room).where(Room.is_active == True).limit(1))
        room = room_res.scalar_one()

        ts = int(datetime.now().timestamp() * 1000)
        hourly_svc = Service(name=f"HourlySvc{ts}", category=ServiceCategory.EQUIPMENT, price=500, is_per_hour=True, is_active=True)
        promo = PromoCode(code=f"RCP{ts}", discount_percent=10, max_uses=5, current_uses=0, is_active=True)
        past_pending = Booking(
            user_id=client_user.id,
            room_id=room.id,
            booking_number=f"PRV-{ts}",
            start_time=datetime.now() - timedelta(days=3, hours=2),
            end_time=datetime.now() - timedelta(days=3),
            status=BookingStatus.PENDING,
            total_price=3000,
        )
        session.add_all([hourly_svc, promo, past_pending])
        await session.commit()
        svc_id, promo_id, past_pend_id = hourly_svc.id, promo.id, past_pending.id

    u_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(client_user.id), 'email': client_user.email, 'role': 'client'})}"
    }
    # Будний день через ~3 недели (подбираем среду)
    base_day = datetime.now() + timedelta(days=20)
    while base_day.weekday() != 2:
        base_day += timedelta(days=1)
    day_str = base_day.strftime("%Y-%m-%d")

    booking_id = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Создание брони на 4 часа с почасовой услугой и промокодом -> статус pending
            r_create = await client.post(
                "/api/bookings",
                headers=u_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{day_str}T10:00:00",
                    "end_time": f"{day_str}T14:00:00",
                    "service_ids": [svc_id],
                    "promo_code": f"RCP{ts}",
                },
            )
            assert r_create.status_code == 201
            booking_id = r_create.json()["id"]
            assert r_create.json()["status"] == "pending"

            # 2. Неверный способ оплаты -> 400
            r_bad_pay = await client.post(
                f"/api/bookings/{booking_id}/pay?payment_method=crypto",
                headers=u_headers,
            )
            assert r_bad_pay.status_code == 400

            # 3. Успешная оплата через sbp -> confirmed
            r_pay = await client.post(
                f"/api/bookings/{booking_id}/pay?payment_method=sbp",
                headers=u_headers,
            )
            assert r_pay.status_code == 200
            assert r_pay.json()["payment"]["payment_method"] == "sbp"

            # 4. Повторная оплата той же брони -> 400
            r_pay_again = await client.post(
                f"/api/bookings/{booking_id}/pay?payment_method=card",
                headers=u_headers,
            )
            assert r_pay_again.status_code == 400

            # 5. Чек: сумма строк должна сходиться с total_amount даже при скидках и почасовых услугах
            r_rec = await client.get(f"/api/bookings/{booking_id}/receipt", headers=u_headers)
            assert r_rec.status_code == 200
            rec = r_rec.json()
            assert rec["payment"]["is_paid"] is True
            assert sum(it["total_price"] for it in rec["items"]) == rec["total_amount"]

            # 6. Отмена -> последующая попытка оплаты отмененной брони -> 400
            r_canc = await client.patch(
                f"/api/bookings/{booking_id}/cancel",
                headers=u_headers,
                json={"reason": "Отменяем тест"},
            )
            assert r_canc.status_code == 200
            r_pay_canc = await client.post(f"/api/bookings/{booking_id}/pay", headers=u_headers)
            assert r_pay_canc.status_code == 400

            # 7. Нельзя оставить отзыв на прошедшую неоплаченную (pending) бронь -> 400
            r_rev = await client.post(
                f"/api/rooms/{room.id}/reviews",
                headers=u_headers,
                json={"booking_id": past_pend_id, "rating": 5, "text": "Попытка отзыва без оплаты брони"},
            )
            assert r_rev.status_code == 400

            # 8. Добавление несуществующего зала в избранное -> 404 (не 500)
            r_fav = await client.post("/api/favorites/999999", headers=u_headers)
            assert r_fav.status_code == 404
    finally:
        async with async_session_maker() as session:
            for bid in (booking_id, past_pend_id):
                if bid:
                    b = await session.get(Booking, bid)
                    if b:
                        await session.delete(b)
            for cls, oid in ((Service, svc_id), (PromoCode, promo_id)):
                obj = await session.get(cls, oid)
                if obj:
                    await session.delete(obj)
            await session.commit()


@pytest.mark.asyncio
async def test_input_validation_and_email_normalization():
    await init_db()
    ts = int(datetime.now().timestamp() * 1000)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Короткий пароль, пустое имя и кривой телефон -> 422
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

        # 2. Регистронезависимая проверка дубликата email при регистрации
        r_dup_case = await client.post(
            "/api/auth/register",
            json={"email": "Admin@Space.ru", "full_name": "Дубль", "password": "password123"},
        )
        assert r_dup_case.status_code == 400

        # 3. Пустая форма обратной связи -> 422
        r_contact = await client.post(
            "/api/contact",
            json={"name": "", "email": "x@space.ru", "topic": "", "message": ""},
        )
        assert r_contact.status_code == 422

        # 4. Отрицательная сумма в промокоде -> 422
        r_promo = await client.post(
            "/api/promo/validate",
            json={"code": "WELCOME", "total_amount": -100},
        )
        assert r_promo.status_code == 422


@pytest.mark.asyncio
async def test_additional_scenarios_refund_logs_schedules_contacts_and_reviews():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()
        client_res = await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))
        client_user = client_res.scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    client_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(client_user.id), 'email': client_user.email, 'role': 'client'})}"
    }

    ts = int(datetime.now().timestamp() * 1000)
    future_day = (datetime.now() + timedelta(days=25)).strftime("%Y-%m-%d")
    temp_room_id = None
    temp_booking_id = None
    temp_past_booking_id = None

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Расписание зала (создаем временный зал, меняем ему график)
            r_room = await client.post(
                "/api/admin/rooms",
                headers=admin_headers,
                json={"name": f"SchedRoom-{ts}", "price_per_hour": 2000, "capacity": 5},
            )
            assert r_room.status_code == 201
            temp_room_id = r_room.json()["id"]

            r_sched_bad = await client.put(
                f"/api/admin/rooms/{temp_room_id}/schedules",
                headers=admin_headers,
                json=[{"day_of_week": 0, "open_time": "18:00:00", "close_time": "10:00:00"}],
            )
            assert r_sched_bad.status_code == 400

            r_sched_ok = await client.put(
                f"/api/admin/rooms/{temp_room_id}/schedules",
                headers=admin_headers,
                json=[
                    {"day_of_week": d, "open_time": "10:00:00", "close_time": "20:00:00"}
                    for d in range(7)
                ],
            )
            assert r_sched_ok.status_code == 200
            assert len(r_sched_ok.json()) == 7

            # 2. Предпросмотр возврата + аудит-лог брони
            r_book = await client.post(
                "/api/bookings",
                headers=client_headers,
                json={
                    "room_id": temp_room_id,
                    "start_time": f"{future_day}T12:00:00",
                    "end_time": f"{future_day}T14:00:00",
                },
            )
            assert r_book.status_code == 201
            temp_booking_id = r_book.json()["id"]

            # Пока не оплачена -> is_paid=False, refund_amount=0
            r_prev_unpaid = await client.get(f"/api/bookings/{temp_booking_id}/refund-preview", headers=client_headers)
            assert r_prev_unpaid.status_code == 200
            assert r_prev_unpaid.json()["is_paid"] is False
            assert r_prev_unpaid.json()["refund_amount"] == 0

            # Оплачиваем -> is_paid=True, refund_percent=100
            assert (await client.post(f"/api/bookings/{temp_booking_id}/pay", headers=client_headers)).status_code == 200
            r_prev_paid = await client.get(f"/api/bookings/{temp_booking_id}/refund-preview", headers=client_headers)
            assert r_prev_paid.status_code == 200
            assert r_prev_paid.json()["is_paid"] is True
            assert r_prev_paid.json()["refund_percent"] == 100

            # Журнал аудита в админке содержит создание и оплату
            r_logs = await client.get(f"/api/admin/bookings/{temp_booking_id}/logs", headers=admin_headers)
            assert r_logs.status_code == 200
            assert len(r_logs.json()) >= 2

            # 3. Обращения из формы обратной связи в админке
            r_c_post = await client.post(
                "/api/contact",
                json={"name": "Ольга", "email": "olga@space.ru", "topic": f"Тема {ts}", "message": "Подскажите по парковке"},
            )
            assert r_c_post.status_code == 201

            r_c_list = await client.get(
                "/api/admin/contact-messages",
                headers=admin_headers,
                params={"search": f"Тема {ts}"},
            )
            assert r_c_list.status_code == 200
            msgs = r_c_list.json()
            assert len(msgs) == 1
            msg_id = msgs[0]["id"]

            r_c_del = await client.delete(f"/api/admin/contact-messages/{msg_id}", headers=admin_headers)
            assert r_c_del.status_code == 200

            # 4. Создание и удаление отзыва с пересчетом рейтинга
            async with async_session_maker() as session:
                pb = Booking(
                    user_id=client_user.id,
                    room_id=temp_room_id,
                    booking_number=f"RMOD-{ts}",
                    start_time=datetime.now() - timedelta(days=2, hours=2),
                    end_time=datetime.now() - timedelta(days=2),
                    status=BookingStatus.CONFIRMED,
                    total_price=4000,
                )
                session.add(pb)
                await session.commit()
                temp_past_booking_id = pb.id

            r_rev = await client.post(
                f"/api/rooms/{temp_room_id}/reviews",
                headers=client_headers,
                json={"booking_id": temp_past_booking_id, "rating": 5, "text": "Отличный зал для теста удаления отзыва"},
            )
            assert r_rev.status_code == 201
            rev_id = r_rev.json()["id"]

            r_room_rated = await client.get(f"/api/rooms/{temp_room_id}")
            assert r_room_rated.json()["reviews_count"] == 1
            assert r_room_rated.json()["rating"] == 5.0

            r_rev_del = await client.delete(f"/api/reviews/{rev_id}", headers=client_headers)
            assert r_rev_del.status_code == 200

            r_room_unrated = await client.get(f"/api/rooms/{temp_room_id}")
            assert r_room_unrated.json()["reviews_count"] == 0
            assert r_room_unrated.json()["rating"] == 0.0
    finally:
        async with async_session_maker() as session:
            for bid in (temp_booking_id, temp_past_booking_id):
                if bid:
                    b = await session.get(Booking, bid)
                    if b:
                        await session.delete(b)
            await session.commit()
            if temp_room_id:
                r = await session.get(Room, temp_room_id)
                if r:
                    await session.delete(r)
                await session.commit()


@pytest.mark.asyncio
async def test_user_cascade_delete_studio_check_and_whitespace_rejection():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()
        room_res = await session.execute(select(Room).where(Room.is_active == True).limit(1))
        room = room_res.scalar_one()

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    ts = int(datetime.now().timestamp() * 1000)
    future_day = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    uid = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Регистрируем пользователя, создаем ему бронь и удаляем аккаунт (не должно падать с 500!)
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

            # 2. Несуществующий studio_id при создании/обновлении зала -> 404 (не 500)
            r_bad_studio = await client.post(
                "/api/admin/rooms",
                headers=admin_headers,
                json={"name": f"BadStudio-{ts}", "price_per_hour": 2000, "capacity": 5, "studio_id": 999999},
            )
            assert r_bad_studio.status_code == 404

            r_studios = await client.get("/api/admin/studios", headers=admin_headers)
            assert r_studios.status_code == 200
            assert len(r_studios.json()) >= 1

            # 3. Строка из одних пробелов отклоняется (422)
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
async def test_cash_payment_confirm_and_stale_pending_expiration():
    await init_db()
    async with async_session_maker() as session:
        admin_res = await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))
        admin = admin_res.scalar_one()
        client_res = await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))
        client_user = client_res.scalar_one()
        room_res = await session.execute(select(Room).where(Room.is_active == True).limit(1))
        room = room_res.scalar_one()

        ts = int(datetime.now().timestamp() * 1000)
        # Просроченная неоплаченная онлайн-бронь (created_at > 20 мин назад)
        stale_booking = Booking(
            user_id=client_user.id,
            room_id=room.id,
            booking_number=f"STL-{ts}",
            start_time=datetime.now() + timedelta(days=32, hours=1),
            end_time=datetime.now() + timedelta(days=32, hours=3),
            status=BookingStatus.PENDING,
            total_price=4000,
            created_at=datetime.utcnow() - timedelta(minutes=25),
        )
        session.add(stale_booking)
        await session.flush()
        session.add(Payment(
            payment_number=f"PAY-STL-{ts}",
            booking_id=stale_booking.id,
            amount=4000,
            status=PaymentStatus.PENDING,
            payment_method=PaymentMethod.CARD,
        ))
        await session.commit()
        stale_id = stale_booking.id

    admin_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(admin.id), 'email': admin.email, 'role': 'admin'})}"
    }
    client_headers = {
        "Authorization": f"Bearer {create_access_token({'sub': str(client_user.id), 'email': client_user.email, 'role': 'client'})}"
    }
    future_day = (datetime.now() + timedelta(days=33)).strftime("%Y-%m-%d")
    cash_booking_id = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Просроченная pending-бронь автоматически отменяется при обращении
            r_list = await client.get("/api/bookings/my", headers=client_headers, params={"tab": "cancelled"})
            assert r_list.status_code == 200
            stale_row = next((b for b in r_list.json() if b["id"] == stale_id), None)
            assert stale_row is not None
            assert stale_row["status"] == "cancelled"
            assert stale_row["payment"]["status"] == "failed"
            assert "15 минут" in (stale_row["cancellation_reason"] or "")

            # 2. Оплата "наличными" подтверждает бронь, но НЕ помечает её оплаченной (is_paid=False)
            r_cash_b = await client.post(
                "/api/bookings",
                headers=client_headers,
                json={
                    "room_id": room.id,
                    "start_time": f"{future_day}T14:00:00",
                    "end_time": f"{future_day}T16:00:00",
                },
            )
            assert r_cash_b.status_code == 201
            cash_booking_id = r_cash_b.json()["id"]
            assert r_cash_b.json()["payment"]["status"] == "pending"

            r_pay_cash = await client.post(
                f"/api/bookings/{cash_booking_id}/pay?payment_method=cash",
                headers=client_headers,
            )
            assert r_pay_cash.status_code == 200
            assert r_pay_cash.json()["is_paid"] is False
            assert r_pay_cash.json()["payment"]["status"] == "pending"

            r_my_cash = await client.get("/api/bookings/my", headers=client_headers, params={"tab": "upcoming"})
            assert r_my_cash.status_code == 200
            my_cash_row = next((b for b in r_my_cash.json() if b["id"] == cash_booking_id), None)
            assert my_cash_row is not None
            assert my_cash_row["is_paid"] is False
            assert my_cash_row["payment"]["payment_method"] == "cash"
            assert my_cash_row["payment"]["status"] == "pending"

            # Чек показывает неоплачено, предпросмотр возврата -> 0
            r_prev = await client.get(f"/api/bookings/{cash_booking_id}/refund-preview", headers=client_headers)
            assert r_prev.json()["is_paid"] is False
            assert r_prev.json()["refund_amount"] == 0

            # 3. Админ фиксирует фактическое получение наличных через confirm-payment
            r_confirm = await client.post(
                f"/api/admin/bookings/{cash_booking_id}/confirm-payment",
                headers=admin_headers,
            )
            assert r_confirm.status_code == 200
            assert r_confirm.json()["is_paid"] is True
            assert r_confirm.json()["payment"]["status"] == "paid"
            assert r_confirm.json()["payment"]["payment_method"] == "cash"
    finally:
        async with async_session_maker() as session:
            for bid in (stale_id, cash_booking_id):
                if bid:
                    b = await session.get(Booking, bid)
                    if b:
                        await session.delete(b)
            await session.commit()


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
            # Создаём временный зал для изоляции расписания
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

            # 1. Обновляем расписание с закрытием в 00:00 (полночь)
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

            # 2. Фильтр time_of_day: evening находит ночной зал, morning — нет, невалидный — 400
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

            # 3. Бронь до 00:00 следующего дня (22:00 -> next_date 00:00) разрешена, а 22:00 -> next_date 01:00 запрещена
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

            # 4. Запрет изменения расписания с активной бронью (сокращение до 22:00 или удаление дня -> 409)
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

            # 5. Пагинация limit/offset в /api/rooms и /api/admin/rooms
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


@pytest.mark.asyncio
async def test_strict_status_restore_cash_receipt_started_cancel_and_room_protection():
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

    now = datetime.now()
    ts = int(now.timestamp() * 1000)
    future_day = (now + timedelta(days=45)).strftime("%Y-%m-%d")
    temp_room_id = None
    pending_bid = None
    cash_bid = None
    started_bid = None
    past_cash_bid = None

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_room = await client.post(
                "/api/admin/rooms",
                headers=admin_headers,
                json={
                    "studio_id": base_room.studio_id,
                    "name": f"Strict Hall {ts}",
                    "category": "Фотостудия",
                    "description": "Тестовый зал для проверки бизнес-ограничений",
                    "price_per_hour": 2000,
                    "area": 50,
                    "capacity": 5,
                    "metro": "Арбатская",
                    "address": "ул. Новая, 2",
                },
            )
            assert r_room.status_code == 201
            temp_room_id = r_room.json()["id"]

            # 1. Создаём pending бронь и проверяем запрет ручного подтверждения без оплаты
            r_pend = await client.post(
                "/api/bookings",
                headers=client_headers,
                json={
                    "room_id": temp_room_id,
                    "start_time": f"{future_day}T10:00:00",
                    "end_time": f"{future_day}T12:00:00",
                },
            )
            assert r_pend.status_code == 201
            pending_bid = r_pend.json()["id"]

            r_manual_conf = await client.patch(
                f"/api/admin/bookings/{pending_bid}/status",
                headers=admin_headers,
                json={"status": "confirmed"},
            )
            assert r_manual_conf.status_code == 400

            # Нельзя отключить или удалить зал пока есть активная бронь -> 409
            r_deact = await client.patch(
                f"/api/admin/rooms/{temp_room_id}",
                headers=admin_headers,
                json={"is_active": False},
            )
            assert r_deact.status_code == 409
            r_del_busy = await client.delete(f"/api/admin/rooms/{temp_room_id}", headers=admin_headers)
            assert r_del_busy.status_code == 409

            # 2. Создаём cash бронь: чек показывает способ оплаты cash и payment_status=pending
            r_cash = await client.post(
                "/api/bookings",
                headers=client_headers,
                json={
                    "room_id": temp_room_id,
                    "start_time": f"{future_day}T13:00:00",
                    "end_time": f"{future_day}T15:00:00",
                },
            )
            assert r_cash.status_code == 201
            cash_bid = r_cash.json()["id"]

            r_choose_cash = await client.post(
                f"/api/bookings/{cash_bid}/pay?payment_method=cash",
                headers=client_headers,
            )
            assert r_choose_cash.status_code == 200

            r_rec = await client.get(f"/api/bookings/{cash_bid}/receipt", headers=client_headers)
            assert r_rec.status_code == 200
            assert r_rec.json()["payment"]["is_paid"] is False
            assert r_rec.json()["payment"]["payment_method"] == "cash"
            assert r_rec.json()["payment"]["payment_status"] == "pending"
            assert r_rec.json()["payment"]["payment_number"] is not None

            # Подтверждённую бронь нельзя вернуть в pending
            r_back_pend = await client.patch(
                f"/api/admin/bookings/{cash_bid}/status",
                headers=admin_headers,
                json={"status": "pending"},
            )
            assert r_back_pend.status_code == 400

            # Отменяем cash-бронь и восстанавливаем -> платёж должен вернуться из FAILED в PENDING, и карту можно оплатить
            r_canc_cash = await client.patch(
                f"/api/bookings/{cash_bid}/cancel",
                headers=client_headers,
                json={"reason": "Проверка восстановления наличной"},
            )
            assert r_canc_cash.status_code == 200

            r_rest_cash = await client.post(f"/api/admin/bookings/{cash_bid}/restore", headers=admin_headers)
            assert r_rest_cash.status_code == 200
            assert r_rest_cash.json()["status"] == "confirmed"

            r_online_after_restore = await client.post(
                f"/api/bookings/{cash_bid}/pay?payment_method=card",
                headers=client_headers,
            )
            assert r_online_after_restore.status_code == 200
            assert r_online_after_restore.json()["is_paid"] is True

            # 3. Уже начавшаяся бронь: клиент отменить не может (400 и can_cancel=False), админ может
            async with async_session_maker() as session:
                b_started = Booking(
                    user_id=client_user.id,
                    room_id=temp_room_id,
                    booking_number=f"STR-{ts}",
                    start_time=now - timedelta(minutes=20),
                    end_time=now + timedelta(hours=1),
                    status=BookingStatus.CONFIRMED,
                    total_price=2000,
                )
                session.add(b_started)
                await session.commit()
                started_bid = b_started.id

            r_prev_started = await client.get(f"/api/bookings/{started_bid}/refund-preview", headers=client_headers)
            assert r_prev_started.status_code == 200
            assert r_prev_started.json()["can_cancel"] is False

            r_canc_started_client = await client.patch(
                f"/api/bookings/{started_bid}/cancel",
                headers=client_headers,
                json={"reason": "Попытка отменить после старта"},
            )
            assert r_canc_started_client.status_code == 400

            r_canc_started_admin = await client.patch(
                f"/api/bookings/{started_bid}/cancel",
                headers=admin_headers,
                json={"reason": "Неявка клиента"},
            )
            assert r_canc_started_admin.status_code == 200

            # 4. Неоплаченная cash-бронь в прошлом: отзыв запрещён (400), после confirm-payment разрешён (201)
            async with async_session_maker() as session:
                b_past_cash = Booking(
                    user_id=client_user.id,
                    room_id=temp_room_id,
                    booking_number=f"PCSH-{ts}",
                    start_time=now - timedelta(days=2, hours=2),
                    end_time=now - timedelta(days=2),
                    status=BookingStatus.CONFIRMED,
                    total_price=4000,
                )
                session.add(b_past_cash)
                await session.flush()
                session.add(Payment(
                    payment_number=f"PAY-PCSH-{ts}",
                    booking_id=b_past_cash.id,
                    amount=4000,
                    status=PaymentStatus.PENDING,
                    payment_method=PaymentMethod.CASH,
                ))
                await session.commit()
                past_cash_bid = b_past_cash.id

            r_rev_unpaid = await client.post(
                f"/api/rooms/{temp_room_id}/reviews",
                headers=client_headers,
                json={"booking_id": past_cash_bid, "rating": 5, "text": "Отзыв без оплаты наличными"},
            )
            assert r_rev_unpaid.status_code == 400

            r_conf_past = await client.post(
                f"/api/admin/bookings/{past_cash_bid}/confirm-payment",
                headers=admin_headers,
            )
            assert r_conf_past.status_code == 200

            r_rev_paid = await client.post(
                f"/api/rooms/{temp_room_id}/reviews",
                headers=client_headers,
                json={"booking_id": past_cash_bid, "rating": 5, "text": "Теперь оплачено на месте"},
            )
            assert r_rev_paid.status_code == 201

            # 5. После отмены будущих броней зал можно отключить
            for bid in (pending_bid, cash_bid):
                r_c = await client.patch(
                    f"/api/admin/bookings/{bid}/status",
                    headers=admin_headers,
                    json={"status": "cancelled", "cancellation_reason": "Закрытие зала"},
                )
                assert r_c.status_code == 200
            r_deact_ok = await client.patch(
                f"/api/admin/rooms/{temp_room_id}",
                headers=admin_headers,
                json={"is_active": False},
            )
            assert r_deact_ok.status_code == 200
            assert r_deact_ok.json()["is_active"] is False
    finally:
        async with async_session_maker() as session:
            for bid in (pending_bid, cash_bid, started_bid, past_cash_bid):
                if bid:
                    b = await session.get(Booking, bid)
                    if b:
                        await session.delete(b)
            if temp_room_id:
                r = await session.get(Room, temp_room_id)
                if r:
                    await session.delete(r)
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
            owner_token = r_reg.json()["access_token"]
            owner_headers = {"Authorization": f"Bearer {owner_token}"}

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

            # 1. Админ открывает чек клиента -> email должен принадлежать клиенту, а не админу
            r_rec = await client.get(f"/api/bookings/{temp_booking_id}/receipt", headers=admin_headers)
            assert r_rec.status_code == 200
            assert r_rec.json()["customer"]["email"] == f"owner_{ts}@space.ru"

            # 2. Клиент оставляет отзыв -> рейтинг зала становится 4.0 (reviews_count=1)
            r_rev = await client.post(
                f"/api/rooms/{temp_room_id}/reviews",
                headers=owner_headers,
                json={"booking_id": temp_booking_id, "rating": 4, "text": "Отличная площадка для теста"},
            )
            assert r_rev.status_code == 201

            r_room_before = await client.get(f"/api/rooms/{temp_room_id}")
            assert r_room_before.json()["reviews_count"] == 1
            assert r_room_before.json()["rating"] == 4.0

            # 3. Удаляем пользователя -> отзыв каскадно удаляется, рейтинг зала пересчитывается обратно в 0.0 / 0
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
