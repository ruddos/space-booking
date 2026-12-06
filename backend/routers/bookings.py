from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, and_, or_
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
    Schedule,
    User,
    UserRole,
)
from schemas import (
    BookingCancelRequest,
    BookingCreate,
    BookingResponse,
    RefundPreviewResponse,
)
from services.booking_helpers import (
    ADDITIONAL_SERVICES_PRICING,
    cancel_booking_with_reason,
    normalize_and_validate_interval,
    resolve_active_services,
    resolve_valid_promo,
)
from services.booking_service import (
    calculate_cancellation_refund,
    check_overbooking,
    generate_booking_number,
    generate_payment_number,
    refresh_bookings_lifecycle,
)
from services.pricing_service import calculate_pricing_breakdown
from services.room_service import schedule_bounds

router = APIRouter(prefix="/api/bookings", tags=["Bookings"])


@router.post("", response_model=BookingResponse, status_code=status.HTTP_201_CREATED)
async def create_booking(
    booking_data: BookingCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await refresh_bookings_lifecycle(db)
    start_time, end_time = normalize_and_validate_interval(booking_data.start_time, booking_data.end_time)

    if start_time < datetime.now() - timedelta(minutes=5):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя забронировать зал на прошедшее время",
        )

    # Блокировка строки зала до завершения транзакции защищает от race condition при одновременной броне
    room = (
        await db.execute(select(Room).where(Room.id == booking_data.room_id, Room.is_active == True).with_for_update())
    ).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    day_of_week = start_time.weekday()
    sched = (
        await db.execute(select(Schedule).where(Schedule.room_id == room.id, Schedule.day_of_week == day_of_week))
    ).scalar_one_or_none()
    if not sched:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="В выбранный день зал не работает")

    open_dt, close_dt = schedule_bounds(start_time.date(), sched.open_time, sched.close_time)
    if start_time < open_dt or end_time > close_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Зал работает с {sched.open_time.strftime('%H:%M')} до {sched.close_time.strftime('%H:%M')}",
        )

    if await check_overbooking(db, room.id, start_time, end_time):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Выбранное время уже занято другой бронью",
        )

    promo_obj = await resolve_valid_promo(db, booking_data.promo_code, for_update=True)
    if promo_obj:
        promo_obj.current_uses += 1

    selected_services = await resolve_active_services(db, booking_data.service_ids)
    pricing = calculate_pricing_breakdown(
        price_per_hour=room.price_per_hour,
        start_time=start_time,
        end_time=end_time,
        services=selected_services,
        promo_code=promo_obj,
    )

    extra_text_price = sum(ADDITIONAL_SERVICES_PRICING.get(s, 0) for s in booking_data.additional_services)
    total_price = pricing["final_total"] + extra_text_price
    booking_code = generate_booking_number()

    new_booking = Booking(
        booking_number=booking_code,
        user_id=current_user.id,
        room_id=room.id,
        promo_code_id=promo_obj.id if promo_obj else None,
        start_time=start_time,
        end_time=end_time,
        status=BookingStatus.PENDING,
        total_price=total_price,
        discount_amount=pricing["promo_discount_amount"] + pricing["duration_discount_amount"],
        additional_services=", ".join(booking_data.additional_services) if booking_data.additional_services else None,
        comment=booking_data.comment,
        contact_name=booking_data.contact_name or current_user.full_name,
        contact_phone=booking_data.contact_phone or current_user.phone,
    )
    db.add(new_booking)
    await db.flush()

    for svc, qty in selected_services:
        db.add(BookingService(
            booking_id=new_booking.id,
            service_id=svc.id,
            quantity=qty,
            price_at_booking=svc.price,
        ))

    db.add(Payment(
        payment_number=generate_payment_number(),
        booking_id=new_booking.id,
        amount=total_price,
        status=PaymentStatus.PENDING,
        payment_method=PaymentMethod.CARD,
        transaction_id=None,
        paid_at=None,
    ))
    db.add(BookingStatusLog(
        booking_id=new_booking.id,
        old_status=None,
        new_status=BookingStatus.PENDING.value,
        changed_by_user_id=current_user.id,
        comment="Бронирование создано клиентом, ожидает оплаты",
    ))
    db.add(Notification(
        user_id=current_user.id,
        title="Бронирование создано",
        message=f"Зал «{room.name}» забронирован на {start_time.strftime('%d.%m.%Y %H:%M')}. Номер: {booking_code}. Ожидает оплаты.",
        type="info",
    ))
    await db.commit()

    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments),
        )
        .where(Booking.id == new_booking.id)
    )
    return (await db.execute(query)).scalar_one()


@router.get("/my", response_model=List[BookingResponse])
async def get_my_bookings(
    tab: Optional[str] = Query(None, description="Фильтр для личного кабинета: upcoming, past, cancelled"),
    booking_status: Optional[BookingStatus] = Query(None, alias="status", description="Фильтр по точному статусу"),
    search: Optional[str] = Query(None, description="Поиск по номеру брони, залу, имени или телефону"),
    current_user: User = Depends(get_current_user),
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
        .where(Booking.user_id == current_user.id)
    )

    now = datetime.now()
    if tab == "upcoming":
        query = query.where(
            Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
            Booking.end_time >= now,
        )
    elif tab == "past":
        query = query.where(
            or_(
                Booking.status == BookingStatus.COMPLETED,
                and_(Booking.status != BookingStatus.CANCELLED, Booking.end_time < now),
            )
        )
    elif tab == "cancelled":
        query = query.where(Booking.status == BookingStatus.CANCELLED)

    if booking_status is not None:
        query = query.where(Booking.status == booking_status)

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Booking.booking_number.ilike(term),
                Booking.contact_name.ilike(term),
                Booking.contact_phone.ilike(term),
                Booking.room.has(Room.name.ilike(term)),
            )
        )

    query = query.order_by(Booking.start_time.desc())
    return (await db.execute(query)).scalars().all()


@router.patch("/{booking_id}/cancel", response_model=BookingResponse)
async def cancel_booking(
    booking_id: int,
    cancel_data: BookingCancelRequest,
    current_user: User = Depends(get_current_user),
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
    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на отмену этой брони")
    if booking.status == BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Бронирование уже отменено")
    if booking.status == BookingStatus.COMPLETED or booking.end_time <= datetime.now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отменить уже прошедшую или завершенную запись",
        )
    if current_user.role != UserRole.ADMIN and booking.start_time <= datetime.now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отменить уже начавшуюся запись",
        )

    reason = cancel_data.reason.strip()
    if len(reason) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Необходимо указать причину отмены (минимум 3 символа)",
        )

    await cancel_booking_with_reason(db, booking, current_user.id, reason)
    await db.commit()
    await db.refresh(booking)
    return booking


@router.get("/{booking_id}/refund-preview", response_model=RefundPreviewResponse)
async def preview_booking_refund(
    booking_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Предпросмотр условий и суммы возврата перед отменой бронирования"""
    await refresh_bookings_lifecycle(db)
    booking = (
        await db.execute(select(Booking).options(selectinload(Booking.payments)).where(Booking.id == booking_id))
    ).scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")
    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на просмотр возврата")

    is_paid = any(p.status == PaymentStatus.PAID for p in booking.payments)
    if booking.status == BookingStatus.CANCELLED:
        return RefundPreviewResponse(
            booking_id=booking.id, status=booking.status, can_cancel=False,
            reason_if_blocked="Бронирование уже отменено", is_paid=is_paid,
            refund_percent=0, refund_amount=0, description="Бронирование уже отменено",
        )
    if booking.status == BookingStatus.COMPLETED or booking.end_time <= datetime.now():
        return RefundPreviewResponse(
            booking_id=booking.id, status=booking.status, can_cancel=False,
            reason_if_blocked="Нельзя отменить уже прошедшую или завершенную запись", is_paid=is_paid,
            refund_percent=0, refund_amount=0, description="Отмена прошедших записей недоступна",
        )
    if current_user.role != UserRole.ADMIN and booking.start_time <= datetime.now():
        return RefundPreviewResponse(
            booking_id=booking.id, status=booking.status, can_cancel=False,
            reason_if_blocked="Нельзя отменить уже начавшуюся запись", is_paid=is_paid,
            refund_percent=0, refund_amount=0, description="Отмена после начала аренды недоступна клиенту",
        )
    if not is_paid:
        return RefundPreviewResponse(
            booking_id=booking.id, status=booking.status, can_cancel=True, is_paid=False,
            refund_percent=0, refund_amount=0, description="Бронирование еще не оплачено, удержания отсутствуют",
        )

    pct, amt, desc = calculate_cancellation_refund(booking.start_time, booking.total_price)
    return RefundPreviewResponse(
        booking_id=booking.id, status=booking.status, can_cancel=True, is_paid=True,
        refund_percent=pct, refund_amount=amt, description=desc,
    )
