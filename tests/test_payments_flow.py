from datetime import datetime, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from auth import create_access_token
from database import async_session_maker, init_db
from main import app
from models import (
    Booking, BookingStatus, Payment, PaymentMethod, PaymentStatus,
    PromoCode, Room, Service, ServiceCategory, User, UserRole,
)


@pytest.mark.asyncio
async def test_payment_lifecycle_receipt_math_pending_review_and_favorites():
    await init_db()
    async with async_session_maker() as session:
        client_user = (await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))).scalar_one()
        room = (await session.execute(select(Room).where(Room.is_active == True).limit(1))).scalar_one()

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
    base_day = datetime.now() + timedelta(days=20)
    while base_day.weekday() != 2:
        base_day += timedelta(days=1)
    day_str = base_day.strftime("%Y-%m-%d")

    booking_id = None
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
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

            r_bad_pay = await client.post(
                f"/api/bookings/{booking_id}/pay?payment_method=crypto",
                headers=u_headers,
            )
            assert r_bad_pay.status_code == 400

            r_pay = await client.post(
                f"/api/bookings/{booking_id}/pay?payment_method=sbp",
                headers=u_headers,
            )
            assert r_pay.status_code == 200
            assert r_pay.json()["payment"]["payment_method"] == "sbp"

            r_pay_again = await client.post(
                f"/api/bookings/{booking_id}/pay?payment_method=card",
                headers=u_headers,
            )
            assert r_pay_again.status_code == 400

            r_rec = await client.get(f"/api/bookings/{booking_id}/receipt", headers=u_headers)
            assert r_rec.status_code == 200
            rec = r_rec.json()
            assert rec["payment"]["is_paid"] is True
            assert sum(it["total_price"] for it in rec["items"]) == rec["total_amount"]

            r_canc = await client.patch(
                f"/api/bookings/{booking_id}/cancel",
                headers=u_headers,
                json={"reason": "Отменяем тест"},
            )
            assert r_canc.status_code == 200
            r_pay_canc = await client.post(f"/api/bookings/{booking_id}/pay", headers=u_headers)
            assert r_pay_canc.status_code == 400

            r_rev = await client.post(
                f"/api/rooms/{room.id}/reviews",
                headers=u_headers,
                json={"booking_id": past_pend_id, "rating": 5, "text": "Попытка отзыва без оплаты брони"},
            )
            assert r_rev.status_code == 400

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
async def test_cash_payment_confirm_and_stale_pending_expiration():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        client_user = (await session.execute(select(User).where(User.role == UserRole.CLIENT).limit(1))).scalar_one()
        room = (await session.execute(select(Room).where(Room.is_active == True).limit(1))).scalar_one()

        ts = int(datetime.now().timestamp() * 1000)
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
            r_list = await client.get("/api/bookings/my", headers=client_headers, params={"tab": "cancelled"})
            assert r_list.status_code == 200
            stale_row = next((b for b in r_list.json() if b["id"] == stale_id), None)
            assert stale_row is not None
            assert stale_row["status"] == "cancelled"
            assert stale_row["payment"]["status"] == "failed"
            assert "15 минут" in (stale_row["cancellation_reason"] or "")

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

            r_prev = await client.get(f"/api/bookings/{cash_booking_id}/refund-preview", headers=client_headers)
            assert r_prev.json()["is_paid"] is False
            assert r_prev.json()["refund_amount"] == 0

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
