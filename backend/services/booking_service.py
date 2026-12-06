from datetime import datetime, timedelta
import uuid
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from models import (
    Booking, BookingStatus, BookingService, 
    Payment, PaymentStatus, PaymentMethod, 
    BookingStatusLog, Notification, Service, PromoCode
)

class BookingServiceError(Exception):
    pass

def generate_booking_number() -> str:
    return f"SP-{uuid.uuid4().hex[:6].upper()}"

def generate_payment_number() -> str:
    return f"PAY-{uuid.uuid4().hex[:8].upper()}"

def calculate_cancellation_refund(start_time: datetime, total_price: int) -> tuple[int, int, str]:
    """
    Политика отмены:
    - Более 24 часов до начала: возврат 100%
    - От 6 до 24 часов: возврат 50% (50% удержание)
    - Менее 6 часов: возврат 0% (штраф 100%)
    Возвращает: (refund_percent, refund_amount, description)
    """
    now = datetime.now()
    hours_left = (start_time - now).total_seconds() / 3600.0

    if hours_left >= 24:
        return 100, total_price, "Полный возврат (отмена более чем за 24ч)"
    elif hours_left >= 6:
        refund_amount = int(total_price * 0.5)
        return 50, refund_amount, "Возврат 50% (отмена от 6 до 24ч до начала)"
    else:
        return 0, 0, "Без возврата (отмена менее чем за 6ч до начала)"

async def check_overbooking(session: AsyncSession, room_id: int, start_time: datetime, end_time: datetime) -> bool:
    """Проверка пересечения интервалов времени бронирований"""
    query = select(Booking).where(
        and_(
            Booking.room_id == room_id,
            Booking.status != BookingStatus.CANCELLED,
            Booking.start_time < end_time,
            Booking.end_time > start_time
        )
    )
    result = await session.execute(query)
    conflicts = result.scalars().all()
    return len(conflicts) > 0


async def sync_completed_bookings(session: AsyncSession) -> int:
    """
    Переводит подтвержденные записи (CONFIRMED), время окончания которых уже прошло
    (end_time <= now), в статус завершенных (COMPLETED).
    """
    now = datetime.now()
    query = select(Booking).where(
        Booking.status == BookingStatus.CONFIRMED,
        Booking.end_time <= now,
    )
    result = await session.execute(query)
    finished = result.scalars().all()
    if not finished:
        return 0

    for booking in finished:
        booking.status = BookingStatus.COMPLETED
        session.add(BookingStatusLog(
            booking_id=booking.id,
            old_status=BookingStatus.CONFIRMED.value,
            new_status=BookingStatus.COMPLETED.value,
            comment="Запись автоматически завершена по истечении времени бронирования"
        ))

    await session.commit()
    return len(finished)


PENDING_PAYMENT_TTL_MINUTES = 15


async def expire_stale_pending_bookings(session: AsyncSession) -> int:
    """
    Автоматически отменяет неоплаченные онлайн-брони (PENDING), по которым
    оплата не поступила в течение PENDING_PAYMENT_TTL_MINUTES, чтобы не блокировать слот.
    """
    cutoff = datetime.utcnow() - timedelta(minutes=PENDING_PAYMENT_TTL_MINUTES)
    query = (
        select(Booking)
        .options(selectinload(Booking.payments))
        .where(
            Booking.status == BookingStatus.PENDING,
            Booking.created_at < cutoff,
        )
    )
    stale = (await session.execute(query)).scalars().all()
    expired_count = 0

    for booking in stale:
        if any(p.status == PaymentStatus.PAID for p in booking.payments):
            continue
        if any(p.payment_method in (PaymentMethod.CASH, PaymentMethod.INVOICE) for p in booking.payments):
            continue

        booking.status = BookingStatus.CANCELLED
        booking.cancellation_reason = f"Истекло время ожидания оплаты ({PENDING_PAYMENT_TTL_MINUTES} минут)"
        booking.cancelled_at = datetime.utcnow()

        for p in booking.payments:
            if p.status == PaymentStatus.PENDING:
                p.status = PaymentStatus.FAILED

        if booking.promo_code_id:
            promo = (
                await session.execute(select(PromoCode).where(PromoCode.id == booking.promo_code_id))
            ).scalar_one_or_none()
            if promo and promo.current_uses > 0:
                promo.current_uses -= 1

        session.add(BookingStatusLog(
            booking_id=booking.id,
            old_status=BookingStatus.PENDING.value,
            new_status=BookingStatus.CANCELLED.value,
            comment=booking.cancellation_reason,
        ))
        session.add(Notification(
            user_id=booking.user_id,
            title="Бронь отменена по таймауту оплаты",
            message=f"Бронь {booking.booking_number} автоматически отменена: оплата не поступила за {PENDING_PAYMENT_TTL_MINUTES} минут.",
            type="warning",
        ))
        expired_count += 1

    if expired_count:
        await session.commit()
    return expired_count


async def refresh_bookings_lifecycle(session: AsyncSession) -> None:
    await expire_stale_pending_bookings(session)
    await sync_completed_bookings(session)
