from datetime import datetime, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from main import app
from auth import create_access_token, hash_password
from database import async_session_maker, init_db
from models import User, Room, Booking, BookingStatus, UserRole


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

        # 1. Прошедшая подтвержденная бронь -> должна стать COMPLETED и войти в выручку
        b_past_confirmed = Booking(
            user_id=admin.id,
            room_id=room.id,
            booking_number=f"CMP-{ts}",
            start_time=now - timedelta(days=3, hours=2),
            end_time=now - timedelta(days=3),
            status=BookingStatus.CONFIRMED,
            total_price=10000,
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
        session.add_all([b_past_confirmed, b_future_confirmed, b_past_pending])
        await session.commit()
        past_id, future_id, pending_id = b_past_confirmed.id, b_future_confirmed.id, b_past_pending.id

        # Считаем ожидаемую выручку по уже существующим COMPLETED записям + новая
        existing_completed_res = await session.execute(
            select(Booking).where(Booking.status == BookingStatus.COMPLETED)
        )
        existing_rev = sum(b.total_price for b in existing_completed_res.scalars().all())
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
            assert by_id[future_id]["status"] == "confirmed"
            assert by_id[pending_id]["status"] == "pending"
    finally:
        # Очистка тестовых записей
        async with async_session_maker() as session:
            for bid in (past_id, future_id, pending_id):
                obj = await session.get(Booking, bid)
                if obj:
                    await session.delete(obj)
            await session.commit()
