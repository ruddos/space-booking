import math
from datetime import datetime, date, time, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database import get_db
from models import Booking, BookingStatus, Room, Schedule
from schemas import AvailableSlotsResponse, RoomDetailResponse, RoomResponse
from services.booking_service import refresh_bookings_lifecycle
from services.room_service import (
    TIME_OF_DAY_RANGES,
    apply_room_filters,
    calculate_slots,
    paginate,
)

router = APIRouter(prefix="/api/rooms", tags=["Rooms"])


@router.get("", response_model=List[RoomResponse])
async def get_rooms(
    category: Optional[str] = Query(None, description="Категория: Фотостудия, Залы, Коворкинги"),
    search: Optional[str] = Query(None, description="Поиск по названию, описанию, метро или адресу"),
    min_price: Optional[int] = Query(None, description="Минимальная цена за час"),
    max_price: Optional[int] = Query(None, description="Максимальная цена за час"),
    capacity: Optional[int] = Query(None, description="Вместимость от N человек"),
    min_area: Optional[int] = Query(None, description="Минимальная площадь (м2)"),
    max_area: Optional[int] = Query(None, description="Максимальная площадь (м2)"),
    area_range: Optional[List[str]] = Query(None, description="Диапазоны площади: s (<50), m (50-100), l (>100)"),
    features: Optional[List[str]] = Query(None, description="Особенности/оснащение: cyclorama, daylight, makeup, flash, parking, pets"),
    sort: Optional[str] = Query("rec", description="Сортировка: rec, cheap, expensive, rating"),
    only_available_today: bool = Query(False, description="Только залы со свободными слотами сегодня"),
    time_of_day: Optional[str] = Query(None, description="Время суток для слотов: morning, day, evening"),
    slot_date: Optional[date] = Query(None, alias="date", description="Дата для расчета доступных слотов"),
    limit: Optional[int] = Query(None, ge=1, le=100, description="Максимум залов в ответе"),
    offset: int = Query(0, ge=0, description="Смещение для пагинации"),
    db: AsyncSession = Depends(get_db),
):
    tod = None
    if time_of_day and time_of_day.strip():
        tod = time_of_day.strip().lower()
        if tod not in TIME_OF_DAY_RANGES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Недопустимое значение time_of_day (ожидается morning, day или evening)",
            )

    await refresh_bookings_lifecycle(db)
    query = (
        select(Room)
        .options(selectinload(Room.amenities), selectinload(Room.schedules))
        .where(Room.is_active == True)
    )
    query = apply_room_filters(
        query,
        category=category,
        search=search,
        min_price=min_price,
        max_price=max_price,
        capacity=capacity,
        min_area=min_area,
        max_area=max_area,
        area_range=area_range,
        features=features,
        sort=sort,
    )

    rooms = (await db.execute(query)).scalars().all()

    target_date = slot_date or date.today()
    target_dow = target_date.weekday()
    day_start = datetime.combine(target_date, time.min)
    day_end = day_start + timedelta(days=1)

    response_rooms = []
    for room in rooms:
        sched = next((s for s in room.schedules if s.day_of_week == target_dow), None)
        today_free_slots = []

        if sched:
            b_query = select(Booking).where(
                Booking.room_id == room.id,
                Booking.status != BookingStatus.CANCELLED,
                Booking.start_time < day_end,
                Booking.end_time > day_start,
            )
            bookings_today = (await db.execute(b_query)).scalars().all()

            calculated = calculate_slots(sched, bookings_today, target_date)
            free_slots = [s.time for s in calculated if s.is_available]
            if tod:
                start_h, end_h = TIME_OF_DAY_RANGES[tod]
                free_slots = [t for t in free_slots if start_h <= int(t.split(":")[0]) < end_h]
            today_free_slots = free_slots[:4]

        if (only_available_today or tod) and not today_free_slots:
            continue

        room_dict = RoomResponse.model_validate(room).model_dump()
        room_dict["today_available_slots"] = today_free_slots
        response_rooms.append(RoomResponse(**room_dict))

    if not sort or sort == "rec":
        response_rooms.sort(
            key=lambda r: (
                len(r.today_available_slots) > 0,
                (r.rating or 0.0) * math.log((r.reviews_count or 0) + 1),
            ),
            reverse=True,
        )

    return paginate(response_rooms, offset, limit)


@router.get("/{room_id}", response_model=RoomDetailResponse)
async def get_room_detail(room_id: int, db: AsyncSession = Depends(get_db)):
    query = (
        select(Room)
        .options(
            selectinload(Room.amenities),
            selectinload(Room.schedules),
            selectinload(Room.reviews),
        )
        .where(Room.id == room_id, Room.is_active == True)
    )
    room = (await db.execute(query)).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")
    return room


@router.get("/{room_id}/available-slots", response_model=AvailableSlotsResponse)
async def get_available_slots(
    room_id: int,
    target_date_str: Optional[str] = Query(None, alias="date", description="Дата YYYY-MM-DD (по умолчанию сегодня)"),
    db: AsyncSession = Depends(get_db),
):
    await refresh_bookings_lifecycle(db)
    if target_date_str:
        try:
            target_date = datetime.strptime(target_date_str, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Неверный формат даты. Используйте YYYY-MM-DD",
            )
    else:
        target_date = date.today()

    room = (await db.execute(select(Room).where(Room.id == room_id, Room.is_active == True))).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    day_of_week = target_date.weekday()
    sched = (
        await db.execute(select(Schedule).where(Schedule.room_id == room_id, Schedule.day_of_week == day_of_week))
    ).scalar_one_or_none()

    if not sched:
        return AvailableSlotsResponse(
            room_id=room_id,
            date=str(target_date),
            open_time="00:00",
            close_time="00:00",
            slots=[],
        )

    day_start = datetime.combine(target_date, time.min)
    day_end = datetime.combine(target_date, time.max)
    bookings = (
        await db.execute(
            select(Booking).where(
                Booking.room_id == room_id,
                Booking.status != BookingStatus.CANCELLED,
                Booking.start_time < day_end,
                Booking.end_time > day_start,
            )
        )
    ).scalars().all()

    slots = calculate_slots(sched, bookings, target_date)
    return AvailableSlotsResponse(
        room_id=room_id,
        date=str(target_date),
        open_time=sched.open_time.strftime("%H:%M"),
        close_time=sched.close_time.strftime("%H:%M"),
        slots=slots,
    )
