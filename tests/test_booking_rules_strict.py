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

            r_deact = await client.patch(
                f"/api/admin/rooms/{temp_room_id}",
                headers=admin_headers,
                json={"is_active": False},
            )
            assert r_deact.status_code == 409
            r_del_busy = await client.delete(f"/api/admin/rooms/{temp_room_id}", headers=admin_headers)
            assert r_del_busy.status_code == 409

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

            r_back_pend = await client.patch(
                f"/api/admin/bookings/{cash_bid}/status",
                headers=admin_headers,
                json={"status": "pending"},
            )
            assert r_back_pend.status_code == 400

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
