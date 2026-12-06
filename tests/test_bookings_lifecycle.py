from datetime import datetime, timedelta
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from auth import create_access_token
from database import async_session_maker, init_db
from main import app
from models import (
    Booking, BookingStatus, Payment, PaymentMethod, PaymentStatus, Room, User, UserRole,
)


@pytest.mark.asyncio
async def test_completed_status_and_revenue_only_completed():
    await init_db()
    async with async_session_maker() as session:
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        room = (await session.execute(select(Room).limit(1))).scalar_one()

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
        past_id, unpaid_id, future_id, pending_id = (
            b_past_confirmed.id, b_past_unpaid.id, b_future_confirmed.id, b_past_pending.id
        )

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
        admin = (await session.execute(select(User).where(User.role == UserRole.ADMIN).limit(1))).scalar_one()
        room = (await session.execute(select(Room).limit(1))).scalar_one()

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
