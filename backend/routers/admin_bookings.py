from datetime import datetime, date, time
from typing import Optional, List
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth import get_current_admin
from database import get_db
from models import (
    Booking,
    BookingStatus,
    BookingStatusLog,
    Notification,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Room,
    User,
)
from schemas import (
    AdminStatsResponse,
    BookingResponse,
    BookingStatusLogResponse,
    BookingStatusUpdate,
)
from services.booking_helpers import (
    cancel_booking_with_reason,
    determine_restore_status,
    restore_cancelled_booking,
)
from services.booking_service import generate_payment_number, refresh_bookings_lifecycle

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/stats", response_model=AdminStatsResponse)
async def get_admin_stats(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await refresh_bookings_lifecycle(db)
    bookings = (await db.execute(select(Booking).options(selectinload(Booking.payments)))).scalars().all()
    today_str = date.today()

    pending_cnt = sum(1 for b in bookings if b.status == BookingStatus.PENDING)
    confirmed_cnt = sum(1 for b in bookings if b.status == BookingStatus.CONFIRMED)
    completed_cnt = sum(1 for b in bookings if b.status == BookingStatus.COMPLETED)
    cancelled_cnt = sum(1 for b in bookings if b.status == BookingStatus.CANCELLED)
    revenue = sum(b.total_price for b in bookings if b.status == BookingStatus.COMPLETED and b.is_paid)
    today_cnt = sum(1 for b in bookings if b.status != BookingStatus.CANCELLED and b.start_time.date() == today_str)

    return AdminStatsResponse(
        total_bookings=len(bookings),
        active_bookings=pending_cnt + confirmed_cnt,
        pending_bookings=pending_cnt,
        confirmed_bookings=confirmed_cnt,
        completed_bookings=completed_cnt,
        cancelled_bookings=cancelled_cnt,
        today_bookings=today_cnt,
        revenue=revenue,
        revenue_rule="Выручка рассчитывается только по завершённым и фактически оплаченным записям (status=completed и payment=paid)",
    )


@router.get("/bookings", response_model=List[BookingResponse])
async def get_all_bookings(
    booking_status: Optional[BookingStatus] = Query(None, alias="status", description="Фильтр по статусу: pending, confirmed, completed, cancelled"),
    search: Optional[str] = Query(None, description="Поиск по номеру, клиенту, телефону, email или залу"),
    room_id: Optional[int] = Query(None, description="Фильтр по залу"),
    user_id: Optional[int] = Query(None, description="Фильтр по пользователю"),
    date_from: Optional[date] = Query(None, description="Начало периода (YYYY-MM-DD)"),
    date_to: Optional[date] = Query(None, description="Конец периода (YYYY-MM-DD)"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await refresh_bookings_lifecycle(db)
    query = select(Booking).options(
        selectinload(Booking.room).selectinload(Room.amenities),
        selectinload(Booking.review),
        selectinload(Booking.payments),
    )

    if booking_status is not None:
        query = query.where(Booking.status == booking_status)
    if room_id is not None:
        query = query.where(Booking.room_id == room_id)
    if user_id is not None:
        query = query.where(Booking.user_id == user_id)
    if date_from is not None:
        query = query.where(Booking.start_time >= datetime.combine(date_from, time.min))
    if date_to is not None:
        query = query.where(Booking.start_time <= datetime.combine(date_to, time.max))

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Booking.booking_number.ilike(term),
                Booking.contact_name.ilike(term),
                Booking.contact_phone.ilike(term),
                Booking.room.has(Room.name.ilike(term)),
                Booking.user.has(or_(User.full_name.ilike(term), User.email.ilike(term))),
            )
        )

    return (await db.execute(query.order_by(Booking.created_at.desc()))).scalars().all()


@router.patch("/bookings/{booking_id}/status", response_model=BookingResponse)
async def update_booking_status(
    booking_id: int,
    status_update: BookingStatusUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments),
        )
        .where(Booking.id == booking_id)
    )
    booking = (await db.execute(query)).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    old_status = booking.status
    new_status = status_update.status
    if old_status == new_status:
        return booking
    if old_status == BookingStatus.COMPLETED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Завершенную запись нельзя изменить или отменить")
    if booking.end_time <= datetime.now():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя отменять или восстанавливать уже прошедшую запись")
    if new_status == BookingStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отметить будущую запись как завершенную до окончания времени",
        )

    if new_status == BookingStatus.CANCELLED:
        reason = (status_update.cancellation_reason or "").strip()
        if len(reason) < 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="При отмене записи необходимо указать причину (минимум 3 символа)",
            )
        await cancel_booking_with_reason(db, booking, admin.id, reason)
    elif old_status == BookingStatus.CANCELLED:
        expected_restore = await determine_restore_status(db, booking)
        if new_status == BookingStatus.PENDING and expected_restore == BookingStatus.CONFIRMED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Оплаченную/подтвержденную бронь нельзя вернуть в статус 'Ожидает' — восстановите в 'Подтверждена'",
            )
        await restore_cancelled_booking(db, booking, new_status, admin.id, "Бронирование восстановлено администратором")
    else:
        if old_status == BookingStatus.PENDING and new_status == BookingStatus.CONFIRMED and not booking.is_paid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя подтвердить неоплаченную бронь вручную — зафиксируйте оплату через confirm-payment",
            )
        if old_status == BookingStatus.CONFIRMED and new_status == BookingStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Подтверждённое бронирование нельзя перевести обратно в статус 'Ожидает оплаты'",
            )
        booking.status = new_status
        db.add(BookingStatusLog(
            booking_id=booking.id,
            old_status=old_status.value,
            new_status=new_status.value,
            changed_by_user_id=admin.id,
            comment="Статус изменен администратором",
        ))

    await db.commit()
    await db.refresh(booking)
    return booking


@router.post("/bookings/{booking_id}/restore", response_model=BookingResponse)
async def restore_booking(
    booking_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Восстановление отмененной будущей записи в ее корректный статус (confirmed или pending)"""
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments),
        )
        .where(Booking.id == booking_id)
    )
    booking = (await db.execute(query)).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")
    if booking.status != BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Восстановить можно только отмененную запись")
    if booking.end_time <= datetime.now():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя восстановить уже прошедшую запись")

    target_status = await determine_restore_status(db, booking)
    await restore_cancelled_booking(
        db,
        booking,
        target_status,
        admin.id,
        f"Запись восстановлена администратором в статус {target_status.value}",
    )
    await db.commit()
    await db.refresh(booking)
    return booking


@router.post("/bookings/{booking_id}/confirm-payment", response_model=BookingResponse)
async def admin_confirm_payment(
    booking_id: int,
    payment_method: Optional[str] = Query(None, description="Способ фактической оплаты: card, sbp, invoice, cash"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Фиксация фактической оплаты администратором (например, наличными на месте или по счёту)"""
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments),
        )
        .where(Booking.id == booking_id)
    )
    booking = (await db.execute(query)).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")
    if booking.status == BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя отметить оплаченной отменённую бронь")
    if any(p.status == PaymentStatus.PAID for p in booking.payments):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Бронирование уже оплачено")

    method_map = {
        "card": PaymentMethod.CARD,
        "sbp": PaymentMethod.SBP,
        "invoice": PaymentMethod.INVOICE,
        "cash": PaymentMethod.CASH,
    }
    chosen_method = None
    if payment_method:
        chosen_method = method_map.get(payment_method.strip().lower())
        if not chosen_method:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Недопустимый способ оплаты")

    now_utc = datetime.utcnow()
    tx_code = f"TX-{uuid.uuid4().hex[:10].upper()}"
    payment = booking.payments[0] if booking.payments else None

    if not payment:
        payment = Payment(
            payment_number=generate_payment_number(),
            booking_id=booking.id,
            amount=booking.total_price,
            status=PaymentStatus.PAID,
            payment_method=chosen_method or PaymentMethod.CASH,
            transaction_id=tx_code,
            paid_at=now_utc,
        )
        db.add(payment)
    else:
        if chosen_method:
            payment.payment_method = chosen_method
        payment.status = PaymentStatus.PAID
        payment.transaction_id = tx_code
        payment.paid_at = now_utc

    old_status = booking.status.value
    if booking.status == BookingStatus.PENDING:
        booking.status = BookingStatus.COMPLETED if booking.end_time <= datetime.now() else BookingStatus.CONFIRMED

    db.add(BookingStatusLog(
        booking_id=booking.id,
        old_status=old_status,
        new_status=booking.status.value,
        changed_by_user_id=admin.id,
        comment=f"Администратор подтвердил фактическую оплату ({payment.payment_method.value.upper()}). Транзакция: {tx_code}",
    ))
    db.add(Notification(
        user_id=booking.user_id,
        title="Оплата подтверждена",
        message=f"Поступление оплаты {booking.total_price} ₽ по брони {booking.booking_number} подтверждено администратором.",
        type="success",
    ))

    await db.commit()
    return (await db.execute(query)).scalar_one()


@router.get("/bookings/{booking_id}/logs", response_model=List[BookingStatusLogResponse])
async def admin_get_booking_logs(
    booking_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Журнал аудита переходов статусов конкретного бронирования"""
    if not (await db.execute(select(Booking.id).where(Booking.id == booking_id))).scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    res = await db.execute(
        select(BookingStatusLog)
        .where(BookingStatusLog.booking_id == booking_id)
        .order_by(BookingStatusLog.created_at.asc(), BookingStatusLog.id.asc())
    )
    return res.scalars().all()
