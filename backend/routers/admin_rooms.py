from datetime import datetime, time
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth import get_current_admin
from database import get_db
from models import (
    Booking,
    BookingStatus,
    Room,
    RoomAmenity,
    Schedule,
    Studio,
    User,
)
from schemas import (
    RoomCreate,
    RoomResponse,
    RoomUpdate,
    ScheduleItemUpdate,
    ScheduleResponse,
)
from services.booking_service import refresh_bookings_lifecycle
from services.room_service import (
    apply_room_filters,
    ensure_no_future_active_bookings_for_room,
    ensure_studio_exists,
    schedule_bounds,
)

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/studios")
async def admin_list_studios(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    studios = (await db.execute(select(Studio).order_by(Studio.id.asc()))).scalars().all()
    return [
        {"id": s.id, "name": s.name, "city": s.city, "address": s.address, "metro": s.metro}
        for s in studios
    ]


@router.get("/rooms", response_model=List[RoomResponse])
async def admin_list_rooms(
    category: Optional[str] = Query(None, description="Фильтр по категории"),
    search: Optional[str] = Query(None, description="Поиск по названию, району, адресу или описанию"),
    is_active: Optional[bool] = Query(None, description="Фильтр активности площадки"),
    min_price: Optional[int] = Query(None),
    max_price: Optional[int] = Query(None),
    min_area: Optional[int] = Query(None),
    max_area: Optional[int] = Query(None),
    area_range: Optional[List[str]] = Query(None),
    features: Optional[List[str]] = Query(None),
    sort: Optional[str] = Query(None),
    limit: Optional[int] = Query(None, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(Room).options(selectinload(Room.amenities))
    if is_active is not None:
        query = query.where(Room.is_active == is_active)
    query = apply_room_filters(
        query,
        category=category,
        search=search,
        min_price=min_price,
        max_price=max_price,
        min_area=min_area,
        max_area=max_area,
        area_range=area_range,
        features=features,
        sort=sort,
    )
    if offset:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)
    return (await db.execute(query)).scalars().all()


@router.post("/rooms", response_model=RoomResponse, status_code=status.HTTP_201_CREATED)
async def admin_create_room(
    room_data: RoomCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    await ensure_studio_exists(db, room_data.studio_id)
    new_room = Room(
        name=room_data.name,
        studio_id=room_data.studio_id,
        category=room_data.category,
        description=room_data.description,
        price_per_hour=room_data.price_per_hour,
        capacity=room_data.capacity,
        area=room_data.area,
        metro=room_data.metro,
        address=room_data.address,
        image_url=room_data.image_url,
        is_active=room_data.is_active,
    )
    db.add(new_room)
    await db.flush()

    for am in room_data.amenities:
        am_name = am.strip()
        if am_name:
            db.add(RoomAmenity(room_id=new_room.id, name=am_name))

    for dow in range(7):
        db.add(Schedule(
            room_id=new_room.id,
            day_of_week=dow,
            open_time=time(9, 0),
            close_time=time(22, 0),
        ))

    await db.commit()
    res = await db.execute(select(Room).options(selectinload(Room.amenities)).where(Room.id == new_room.id))
    return res.scalar_one()


@router.patch("/rooms/{room_id}", response_model=RoomResponse)
async def admin_update_room(
    room_id: int,
    room_data: RoomUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    room = (
        await db.execute(select(Room).options(selectinload(Room.amenities)).where(Room.id == room_id))
    ).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    updates = room_data.model_dump(exclude_unset=True)
    amenities_list = updates.pop("amenities", None)

    if updates.get("is_active") is False and room.is_active:
        await ensure_no_future_active_bookings_for_room(db, room_id, "отключить")

    if "studio_id" in updates:
        await ensure_studio_exists(db, updates["studio_id"])

    for field, value in updates.items():
        setattr(room, field, value)

    if amenities_list is not None:
        room.amenities.clear()
        for am in amenities_list:
            am_name = am.strip()
            if am_name:
                room.amenities.append(RoomAmenity(room_id=room.id, name=am_name))

    await db.commit()
    res = await db.execute(select(Room).options(selectinload(Room.amenities)).where(Room.id == room.id))
    return res.scalar_one()


@router.delete("/rooms/{room_id}")
async def admin_delete_room(
    room_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    room = (await db.execute(select(Room).where(Room.id == room_id))).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    await ensure_no_future_active_bookings_for_room(db, room_id, "удалить или отключить")

    has_bookings = (
        await db.execute(select(Booking.id).where(Booking.room_id == room_id).limit(1))
    ).scalar_one_or_none()
    if has_bookings is not None:
        room.is_active = False
        await db.commit()
        return {"status": "deactivated", "id": room_id}

    await db.delete(room)
    await db.commit()
    return {"status": "deleted", "id": room_id}


@router.get("/rooms/{room_id}/schedules", response_model=List[ScheduleResponse])
async def admin_get_room_schedules(
    room_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    if not (await db.execute(select(Room).where(Room.id == room_id))).scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    res = await db.execute(select(Schedule).where(Schedule.room_id == room_id).order_by(Schedule.day_of_week.asc()))
    return res.scalars().all()


@router.put("/rooms/{room_id}/schedules", response_model=List[ScheduleResponse])
async def admin_replace_room_schedules(
    room_id: int,
    items: List[ScheduleItemUpdate],
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Обновление расписания работы площадки по дням недели (неуказанные дни становятся выходными)"""
    await refresh_bookings_lifecycle(db)
    room = (
        await db.execute(select(Room).options(selectinload(Room.schedules)).where(Room.id == room_id))
    ).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    seen_days = set()
    new_schedule_by_day: dict[int, tuple[time, time]] = {}
    for item in items:
        if item.day_of_week in seen_days:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Дни недели не должны повторяться")
        is_midnight_close = item.close_time == time(0, 0) and item.open_time > time(0, 0)
        if not is_midnight_close and item.open_time >= item.close_time:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Время открытия должно быть раньше закрытия")
        seen_days.add(item.day_of_week)
        new_schedule_by_day[item.day_of_week] = (item.open_time, item.close_time)

    active_bookings = (
        await db.execute(
            select(Booking).where(
                Booking.room_id == room_id,
                Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
                Booking.end_time > datetime.now(),
            )
        )
    ).scalars().all()
    for booking in active_bookings:
        b_day = booking.start_time.date()
        sched_times = new_schedule_by_day.get(b_day.weekday())
        if not sched_times:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Нельзя сделать {b_day.strftime('%d.%m.%Y')} выходным: есть активная бронь #{booking.booking_number}",
            )
        open_dt, close_dt = schedule_bounds(b_day, sched_times[0], sched_times[1])
        if booking.start_time < open_dt or booking.end_time > close_dt:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Новое расписание конфликтует с активной бронью #{booking.booking_number} "
                    f"({booking.start_time.strftime('%d.%m.%Y %H:%M')}–{booking.end_time.strftime('%H:%M')})"
                ),
            )

    room.schedules.clear()
    for item in items:
        room.schedules.append(
            Schedule(
                room_id=room.id,
                day_of_week=item.day_of_week,
                open_time=item.open_time,
                close_time=item.close_time,
            )
        )

    await db.commit()
    res = await db.execute(select(Schedule).where(Schedule.room_id == room_id).order_by(Schedule.day_of_week.asc()))
    return res.scalars().all()
