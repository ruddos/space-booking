from datetime import datetime
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth import get_current_user
from database import get_db
from models import (
    Booking,
    BookingService,
    BookingStatus,
    BookingStatusLog,
    Notification,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Room,
    User,
    UserRole,
)
from services.booking_helpers import ADDITIONAL_SERVICES_PRICING
from services.booking_service import generate_payment_number, refresh_bookings_lifecycle

router = APIRouter(prefix="/api/bookings")


@router.post("/{booking_id}/pay", tags=["Payments"])
async def pay_booking(
    booking_id: int,
    payment_method: str = Query("card", description="card, sbp, invoice, cash"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Проведение оплаты бронирования через платежный шлюз (симуляция транзакции)"""
    await refresh_bookings_lifecycle(db)

    method_map = {
        "card": PaymentMethod.CARD,
        "sbp": PaymentMethod.SBP,
        "invoice": PaymentMethod.INVOICE,
        "cash": PaymentMethod.CASH,
    }
    method_enum = method_map.get(payment_method.strip().lower())
    if not method_enum:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недопустимый способ оплаты. Доступны: card, sbp, invoice, cash",
        )

    booking = (await db.execute(select(Booking).where(Booking.id == booking_id))).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")
    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на оплату этой брони")
    if booking.status == BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя оплатить отменённое бронирование")
    if booking.status == BookingStatus.COMPLETED or booking.end_time <= datetime.now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя оплатить уже прошедшее или завершённое бронирование",
        )

    payment = (await db.execute(select(Payment).where(Payment.booking_id == booking.id))).scalars().first()
    if payment and payment.status == PaymentStatus.PAID:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Бронирование уже оплачено")

    is_offline_method = method_enum in (PaymentMethod.CASH, PaymentMethod.INVOICE)
    if booking.status == BookingStatus.CONFIRMED and (not payment or payment.status != PaymentStatus.PENDING):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Бронирование уже подтверждено")

    now_utc = datetime.utcnow()
    tx_code = None if is_offline_method else f"TX-{uuid.uuid4().hex[:10].upper()}"
    new_pay_status = PaymentStatus.PENDING if is_offline_method else PaymentStatus.PAID
    paid_at_val = None if is_offline_method else now_utc
    old_status = booking.status.value

    if not payment:
        payment = Payment(
            payment_number=generate_payment_number(),
            booking_id=booking.id,
            amount=booking.total_price,
            status=new_pay_status,
            payment_method=method_enum,
            transaction_id=tx_code,
            paid_at=paid_at_val,
        )
        db.add(payment)
    else:
        payment.status = new_pay_status
        payment.payment_method = method_enum
        payment.transaction_id = tx_code
        payment.paid_at = paid_at_val

    booking.status = BookingStatus.CONFIRMED

    log_comment = (
        f"Выбран способ оплаты ({method_enum.value.upper()}). Ожидается фактическая оплата."
        if is_offline_method
        else f"Оплата успешно проведена ({method_enum.value.upper()}). Транзакция: {tx_code}"
    )
    db.add(BookingStatusLog(
        booking_id=booking.id,
        old_status=old_status,
        new_status=BookingStatus.CONFIRMED.value,
        changed_by_user_id=current_user.id,
        comment=log_comment,
    ))

    if is_offline_method:
        db.add(Notification(
            user_id=booking.user_id,
            title="Бронирование подтверждено",
            message=f"Бронь {booking.booking_number} подтверждена ({method_enum.value.upper()}). Оплата {booking.total_price} ₽ при посещении/по счёту.",
            type="info",
        ))
    else:
        db.add(Notification(
            user_id=booking.user_id,
            title="Оплата успешно проведена",
            message=f"Платеж на сумму {booking.total_price} ₽ по брони {booking.booking_number} успешно зачислен.",
            type="success",
        ))

    await db.commit()
    await db.refresh(payment)

    return {
        "success": True,
        "is_paid": not is_offline_method,
        "message": (
            "Бронирование подтверждено, ожидается оплата при посещении или по счёту"
            if is_offline_method
            else "Оплата успешно подтверждена"
        ),
        "payment": {
            "payment_number": payment.payment_number,
            "amount": payment.amount,
            "status": payment.status.value,
            "payment_method": payment.payment_method.value,
            "transaction_id": payment.transaction_id,
            "paid_at": payment.paid_at.isoformat() if payment.paid_at else None,
        },
    }


@router.get("/{booking_id}/receipt", tags=["Bookings"])
async def get_booking_receipt(
    booking_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Генерация электронного чека / ваучера бронирования"""
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.studio),
            selectinload(Booking.services).selectinload(BookingService.service),
            selectinload(Booking.payments),
            selectinload(Booking.user),
        )
        .where(Booking.id == booking_id)
    )
    booking = (await db.execute(query)).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")
    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на просмотр квитанции")

    duration_hours = max(1, int((booking.end_time - booking.start_time).total_seconds() // 3600))
    paid_payment = next((p for p in booking.payments if p.status == PaymentStatus.PAID), None)
    refunded_payment = next((p for p in booking.payments if p.status == PaymentStatus.REFUNDED), None)
    pending_payment = next((p for p in booking.payments if p.status == PaymentStatus.PENDING), None)
    active_payment = paid_payment or refunded_payment or pending_payment

    items = [
        {
            "name": f"Аренда зала «{booking.room.name}» ({duration_hours} ч.)",
            "quantity": duration_hours,
            "unit_price": booking.room.price_per_hour,
            "total_price": booking.room.price_per_hour * duration_hours,
            "price": booking.room.price_per_hour * duration_hours,
        }
    ]

    is_weekend = booking.start_time.weekday() in (5, 6)
    effective_rate = int(booking.room.price_per_hour * 1.15) if is_weekend else booking.room.price_per_hour
    if is_weekend:
        weekend_surcharge = (effective_rate - booking.room.price_per_hour) * duration_hours
        items.append({
            "name": "Надбавка за выходной день (+15%)",
            "quantity": 1,
            "unit_price": weekend_surcharge,
            "total_price": weekend_surcharge,
            "price": weekend_surcharge,
        })

    for bs in booking.services:
        hours_mult = duration_hours if (bs.service and bs.service.is_per_hour) else 1
        line_qty = bs.quantity * hours_mult
        line_total = bs.price_at_booking * line_qty
        items.append({
            "name": bs.service.name if bs.service else "Доп. услуга",
            "quantity": line_qty,
            "unit_price": bs.price_at_booking,
            "total_price": line_total,
            "price": line_total,
        })

    if booking.additional_services:
        for raw_svc in booking.additional_services.split(","):
            svc_name = raw_svc.strip()
            svc_price = ADDITIONAL_SERVICES_PRICING.get(svc_name, 0)
            if svc_name and svc_price:
                items.append({
                    "name": svc_name,
                    "quantity": 1,
                    "unit_price": svc_price,
                    "total_price": svc_price,
                    "price": svc_price,
                })

    if booking.discount_amount and booking.discount_amount > 0:
        hall_base = effective_rate * duration_hours
        duration_disc = int(hall_base * 0.10) if duration_hours >= 4 else 0
        duration_disc = min(duration_disc, booking.discount_amount)
        promo_disc = max(0, booking.discount_amount - duration_disc)
        if duration_disc > 0:
            items.append({
                "name": "Скидка за длительность (-10% от 4 ч.)",
                "quantity": 1,
                "unit_price": -duration_disc,
                "total_price": -duration_disc,
                "price": -duration_disc,
            })
        if promo_disc > 0:
            items.append({
                "name": "Скидка по промокоду",
                "quantity": 1,
                "unit_price": -promo_disc,
                "total_price": -promo_disc,
                "price": -promo_disc,
            })

    return {
        "receipt_number": f"RCP-{booking.booking_number}",
        "issued_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "booking_number": booking.booking_number,
        "status": booking.status.value,
        "cancellation_reason": booking.cancellation_reason,
        "studio_name": booking.room.studio.name if booking.room.studio else "SPACE Studios",
        "hall_name": booking.room.name,
        "address": booking.room.address or "Ростов-на-Дону, ул. Большая Садовая, 47",
        "date": booking.start_time.strftime("%d.%m.%Y"),
        "time_interval": f"{booking.start_time.strftime('%H:%M')} – {booking.end_time.strftime('%H:%M')}",
        "customer": {
            "name": booking.contact_name or (booking.user.full_name if booking.user else current_user.full_name),
            "phone": booking.contact_phone or (booking.user.phone if booking.user else current_user.phone),
            "email": booking.user.email if booking.user else current_user.email,
        },
        "items": items,
        "discount_amount": booking.discount_amount,
        "total_amount": booking.total_price,
        "payment": {
            "is_paid": paid_payment is not None,
            "is_refunded": refunded_payment is not None,
            "payment_status": active_payment.status.value if active_payment else None,
            "payment_number": active_payment.payment_number if active_payment else None,
            "payment_method": active_payment.payment_method.value if active_payment else None,
            "transaction_id": active_payment.transaction_id if active_payment else None,
            "paid_at": active_payment.paid_at.isoformat() if active_payment and active_payment.paid_at else None,
        },
    }
