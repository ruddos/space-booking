from collections import Counter
from datetime import datetime, time, timedelta
from typing import Optional, List
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import (
    Booking,
    BookingStatus,
    BookingStatusLog,
    Notification,
    Payment,
    PaymentStatus,
    PromoCode,
    Room,
    Service,
)
from services.booking_service import calculate_cancellation_refund, check_overbooking

ADDITIONAL_SERVICES_PRICING = {
    "Доп. комплект света": 800,
    "Цветной бумажный фон": 500,
    "Визажист": 3500,
    "Ассистент на площадке": 1500,
}


async def resolve_active_services(db: AsyncSession, service_ids: List[int]) -> List[tuple[Service, int]]:
    """Загружает активные услуги по списку ID с учетом количества, отклоняя несуществующие/неактивные."""
    if not service_ids:
        return []
    counts = Counter(service_ids)
    res = await db.execute(select(Service).where(Service.id.in_(counts.keys()), Service.is_active == True))
    services_map = {s.id: s for s in res.scalars().all()}
    missing = [sid for sid in counts if sid not in services_map]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Выбраны несуществующие или неактивные услуги: {missing}",
        )
    return [(services_map[sid], qty) for sid, qty in counts.items()]


async def resolve_valid_promo(
    db: AsyncSession,
    promo_code_str: Optional[str],
    for_update: bool = False,
) -> Optional[PromoCode]:
    """Проверяет существование, активность и лимит использований промокода."""
    if not promo_code_str or not promo_code_str.strip():
        return None
    query = select(PromoCode).where(
        PromoCode.code == promo_code_str.strip().upper(),
        PromoCode.is_active == True,
    )
    if for_update:
        query = query.with_for_update()
    promo = (await db.execute(query)).scalar_one_or_none()
    if not promo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Промокод не найден или срок его действия истек",
        )
    if promo.current_uses >= promo.max_uses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Лимит использований данного промокода исчерпан",
        )
    return promo


def normalize_and_validate_interval(raw_start: datetime, raw_end: datetime) -> tuple[datetime, datetime]:
    start_time = raw_start.replace(tzinfo=None) if raw_start.tzinfo else raw_start
    end_time = raw_end.replace(tzinfo=None) if raw_end.tzinfo else raw_end

    if start_time >= end_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Время окончания брони должно быть позже времени начала",
        )
    is_midnight_end = (
        end_time.time() == time(0, 0)
        and end_time.date() == start_time.date() + timedelta(days=1)
    )
    if start_time.date() != end_time.date() and not is_midnight_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Бронирование должно начинаться и заканчиваться в пределах одного календарного дня",
        )
    duration_sec = (end_time - start_time).total_seconds()
    if duration_sec < 3600:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Минимальная продолжительность бронирования — 1 час",
        )
    if duration_sec % 3600 != 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Продолжительность бронирования должна быть кратна 1 часу",
        )
    return start_time, end_time


async def determine_restore_status(db: AsyncSession, booking: Booking) -> BookingStatus:
    """Определяет корректный статус при восстановлении отмененной записи (confirmed если была оплачена/подтверждена, иначе pending)."""
    cancel_log = (
        await db.execute(
            select(BookingStatusLog)
            .where(
                BookingStatusLog.booking_id == booking.id,
                BookingStatusLog.new_status == BookingStatus.CANCELLED.value,
            )
            .order_by(BookingStatusLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if cancel_log and cancel_log.old_status == BookingStatus.CONFIRMED.value:
        return BookingStatus.CONFIRMED

    paid_or_refunded = (
        await db.execute(
            select(Payment).where(
                Payment.booking_id == booking.id,
                Payment.status.in_([PaymentStatus.PAID, PaymentStatus.REFUNDED]),
            )
        )
    ).scalars().first()
    if paid_or_refunded:
        return BookingStatus.CONFIRMED

    return BookingStatus.PENDING


async def cancel_booking_with_reason(
    db: AsyncSession,
    booking: Booking,
    actor_user_id: int,
    reason: str,
) -> None:
    """Общая логика отмены будущей записи с обязательной причиной, возвратом оплаты и логом."""
    old_status = booking.status.value
    payments = (await db.execute(select(Payment).where(Payment.booking_id == booking.id))).scalars().all()
    paid_payment = next((p for p in payments if p.status == PaymentStatus.PAID), None)

    if paid_payment:
        refund_pct, refund_amt, refund_desc = calculate_cancellation_refund(booking.start_time, booking.total_price)
        paid_payment.status = PaymentStatus.REFUNDED
        refund_msg = f"{refund_desc}. Возврат: {refund_amt} ₽ ({refund_pct}%)"
    else:
        for p in payments:
            if p.status == PaymentStatus.PENDING:
                p.status = PaymentStatus.FAILED
        refund_msg = "Бронирование не было оплачено, возврат не требуется"

    booking.status = BookingStatus.CANCELLED
    booking.cancellation_reason = reason
    booking.cancelled_at = datetime.utcnow()

    if booking.promo_code_id:
        promo_obj = (
            await db.execute(select(PromoCode).where(PromoCode.id == booking.promo_code_id))
        ).scalar_one_or_none()
        if promo_obj and promo_obj.current_uses > 0:
            promo_obj.current_uses -= 1

    db.add(BookingStatusLog(
        booking_id=booking.id,
        old_status=old_status,
        new_status=BookingStatus.CANCELLED.value,
        changed_by_user_id=actor_user_id,
        comment=f"Отменено. Причина: {reason}. {refund_msg}.",
    ))
    db.add(Notification(
        user_id=booking.user_id,
        title="Бронирование отменено",
        message=f"Бронь {booking.booking_number} отменена. Причина: {reason}. {refund_msg}.",
        type="warning",
    ))


async def restore_cancelled_booking(
    db: AsyncSession,
    booking: Booking,
    target_status: BookingStatus,
    admin_id: int,
    comment: str,
) -> None:
    """Восстанавливает отменённую бронь, проверяя активность площадки, овербукинг, промокод и платежи."""
    room = (
        await db.execute(select(Room).where(Room.id == booking.room_id).with_for_update())
    ).scalar_one_or_none()
    if not room or not room.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя восстановить бронь: площадка отключена или удалена",
        )
    if await check_overbooking(db, booking.room_id, booking.start_time, booking.end_time):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Выбранное время уже занято другой бронью",
        )

    old_status = booking.status.value
    booking.status = target_status
    booking.cancellation_reason = None
    booking.cancelled_at = None

    if booking.promo_code_id:
        promo_obj = (
            await db.execute(select(PromoCode).where(PromoCode.id == booking.promo_code_id).with_for_update())
        ).scalar_one_or_none()
        if promo_obj and promo_obj.current_uses < promo_obj.max_uses:
            promo_obj.current_uses += 1

    payments = (
        await db.execute(
            select(Payment).where(Payment.booking_id == booking.id).order_by(Payment.id.desc())
        )
    ).scalars().all()
    if target_status == BookingStatus.CONFIRMED:
        refunded = [p for p in payments if p.status == PaymentStatus.REFUNDED]
        if refunded:
            for p in refunded:
                p.status = PaymentStatus.PAID
        else:
            failed = next((p for p in payments if p.status == PaymentStatus.FAILED), None)
            if failed:
                failed.status = PaymentStatus.PENDING
    elif target_status == BookingStatus.PENDING:
        failed = next((p for p in payments if p.status == PaymentStatus.FAILED), None)
        if failed:
            failed.status = PaymentStatus.PENDING

    db.add(BookingStatusLog(
        booking_id=booking.id,
        old_status=old_status,
        new_status=target_status.value,
        changed_by_user_id=admin_id,
        comment=comment,
    ))
