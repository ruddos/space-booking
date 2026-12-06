from datetime import datetime, time as dt_time, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from auth import create_access_token
from database import async_session_maker, init_db
from main import app, calculate_slots
from models import (
    Booking, BookingStatus, PromoCode, Room, Schedule, Service, ServiceCategory, User, UserRole,
)
from services.pricing_service import calculate_pricing_breakdown


@pytest.mark.asyncio
async def test_promo_services_interval_slots_and_reviews_fixes():
    await init_db()
    async with async_session_maker() as session:
        client_user = (await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))).scalar_one()
        room = (await session.execute(select(Room).where(Room.is_active == True).limit(1))).scalar_one()

        ts = int(datetime.now().timestamp() * 1000)
        exhausted_promo = PromoCode(code=f"EXH{ts}", discount_percent=50, max_uses=1, current_uses=1, is_active=True)
        limited_promo = PromoCode(code=f"LIM{ts}", discount_percent=10, max_uses=2, current_uses=0, is_active=True)
        inactive_svc = Service(name=f"OldSvc{ts}", category=ServiceCategory.EXTRA, price=500, is_per_hour=False, is_active=False)
        session.add_all([exhausted_promo, limited_promo, inactive_svc])
        await session.commit()
        exh_id, lim_id, inact_svc_id = exhausted_promo.id, limited_promo.id, inactive_svc.id

    bd = calculate_pricing_breakdown(
        price_per_hour=2000,
        start_time=datetime(2026, 12, 9, 10, 0),
        end_time=datetime(2026, 12, 9, 12, 0),
        promo_code=exhausted_promo,
    )
    assert bd["promo_discount_amount"] == 0
    assert bd["final_total"] == 4000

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
async def test_additional_scenarios_refund_logs_schedules_contacts_and_reviews():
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
    future_day = (datetime.now() + timedelta(days=25)).strftime("%Y-%m-%d")
    temp_room_id = None
    temp_booking_id = None
    temp_past_booking_id = None

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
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
                json=[{"day_of_week": d, "open_time": "10:00:00", "close_time": "20:00:00"} for d in range(7)],
            )
            assert r_sched_ok.status_code == 200
            assert len(r_sched_ok.json()) == 7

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

            r_prev_unpaid = await client.get(f"/api/bookings/{temp_booking_id}/refund-preview", headers=client_headers)
            assert r_prev_unpaid.status_code == 200
            assert r_prev_unpaid.json()["is_paid"] is False
            assert r_prev_unpaid.json()["refund_amount"] == 0

            assert (await client.post(f"/api/bookings/{temp_booking_id}/pay", headers=client_headers)).status_code == 200
            r_prev_paid = await client.get(f"/api/bookings/{temp_booking_id}/refund-preview", headers=client_headers)
            assert r_prev_paid.status_code == 200
            assert r_prev_paid.json()["is_paid"] is True
            assert r_prev_paid.json()["refund_percent"] == 100

            r_logs = await client.get(f"/api/admin/bookings/{temp_booking_id}/logs", headers=admin_headers)
            assert r_logs.status_code == 200
            assert len(r_logs.json()) >= 2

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
