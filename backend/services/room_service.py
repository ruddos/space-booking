from datetime import datetime, date, time, timedelta
from typing import Optional, List
from fastapi import HTTPException, status
from sqlalchemy import select, and_, or_, func
from sqlalchemy.ext.asyncio import AsyncSession

from models import Room, RoomAmenity, Schedule, Booking, BookingStatus, Review, Studio
from schemas import SlotResponse
from services.booking_service import refresh_bookings_lifecycle

TIME_OF_DAY_RANGES = {
    "morning": (0, 12),
    "day": (12, 17),
    "evening": (17, 24),
}

ROOM_FEATURE_KEYWORDS = {
    "cyclorama": ["циклорам"],
    "daylight": ["дневн", "окна"],
    "makeup": ["грим"],
    "flash": ["импульс", "profoto", "godox"],
    "parking": ["парков"],
    "pets": ["животн"],
}


def schedule_bounds(target_date: date, open_time: time, close_time: time) -> tuple[datetime, datetime]:
    """Границы рабочего дня; close_time=00:00 при открытии > 00:00 означает полночь следующего дня (24:00)."""
    open_dt = datetime.combine(target_date, open_time)
    close_dt = datetime.combine(target_date, close_time)
    if close_time == time(0, 0) and open_time > time(0, 0):
        close_dt += timedelta(days=1)
    return open_dt, close_dt


def paginate(items: list, offset: int, limit: Optional[int]) -> list:
    if limit is not None:
        return items[offset:offset + limit]
    if offset:
        return items[offset:]
    return items


def calculate_slots(
    schedule: Schedule,
    bookings: List[Booking],
    target_date: date
) -> List[SlotResponse]:
    slots = []
    open_dt, close_dt = schedule_bounds(target_date, schedule.open_time, schedule.close_time)
    slot_start = open_dt
    now = datetime.now()

    while slot_start + timedelta(hours=1) <= close_dt:
        slot_end = slot_start + timedelta(hours=1)
        is_booked = any(
            b.status != BookingStatus.CANCELLED and
            b.start_time < slot_end and
            b.end_time > slot_start
            for b in bookings
        )
        is_past = slot_start < now
        slots.append(SlotResponse(
            time=slot_start.strftime("%H:%M"),
            is_available=(not is_booked) and (not is_past)
        ))
        slot_start = slot_end

    return slots


def apply_room_filters(
    query,
    category: Optional[str] = None,
    search: Optional[str] = None,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    capacity: Optional[int] = None,
    min_area: Optional[int] = None,
    max_area: Optional[int] = None,
    area_range: Optional[List[str]] = None,
    features: Optional[List[str]] = None,
    sort: Optional[str] = None,
):
    if category and category != "Все":
        query = query.where(Room.category.ilike(f"%{category}%"))

    if search and search.strip():
        search_term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Room.name.ilike(search_term),
                Room.description.ilike(search_term),
                Room.metro.ilike(search_term),
                Room.address.ilike(search_term),
            )
        )

    if min_price is not None:
        query = query.where(Room.price_per_hour >= min_price)
    if max_price is not None:
        query = query.where(Room.price_per_hour <= max_price)
    if capacity is not None:
        query = query.where(Room.capacity >= capacity)
    if min_area is not None:
        query = query.where(Room.area >= min_area)
    if max_area is not None:
        query = query.where(Room.area <= max_area)

    if area_range:
        area_tokens = [t.strip().lower() for item in area_range for t in item.split(",") if t.strip()]
        area_conds = []
        for token in area_tokens:
            if token == "s":
                area_conds.append(Room.area < 50)
            elif token == "m":
                area_conds.append(and_(Room.area >= 50, Room.area <= 100))
            elif token == "l":
                area_conds.append(Room.area > 100)
        if area_conds:
            query = query.where(or_(*area_conds))

    if features:
        feature_tokens = [t.strip().lower() for item in features for t in item.split(",") if t.strip()]
        for feat in feature_tokens:
            keywords = ROOM_FEATURE_KEYWORDS.get(feat, [feat])
            kw_conds = []
            for kw in keywords:
                pattern = f"%{kw}%"
                kw_conds.append(Room.description.ilike(pattern))
                kw_conds.append(Room.amenities.any(RoomAmenity.name.ilike(pattern)))
            query = query.where(or_(*kw_conds))

    if sort == "cheap":
        query = query.order_by(Room.price_per_hour.asc(), Room.id.asc())
    elif sort == "expensive":
        query = query.order_by(Room.price_per_hour.desc(), Room.id.asc())
    elif sort == "rating":
        query = query.order_by(Room.rating.desc(), Room.reviews_count.desc(), Room.id.asc())
    else:
        query = query.order_by(Room.id.asc())

    return query


async def recalc_room_rating(db: AsyncSession, room_id: int) -> None:
    """Пересчёт кэша среднего рейтинга и количества отзывов зала."""
    res = await db.execute(
        select(func.count(Review.id), func.avg(Review.rating)).where(Review.room_id == room_id)
    )
    count, avg_rating = res.one()

    room = (await db.execute(select(Room).where(Room.id == room_id))).scalar_one_or_none()
    if room:
        room.reviews_count = count or 0
        room.rating = round(float(avg_rating), 1) if avg_rating is not None else 0.0
        await db.commit()


async def ensure_studio_exists(db: AsyncSession, studio_id: Optional[int]) -> None:
    if studio_id is None:
        return
    exists = (await db.execute(select(Studio.id).where(Studio.id == studio_id))).scalar_one_or_none()
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Студия с ID {studio_id} не найдена",
        )


async def ensure_no_future_active_bookings_for_room(
    db: AsyncSession,
    room_id: int,
    action_label: str,
) -> None:
    await refresh_bookings_lifecycle(db)
    active = (
        await db.execute(
            select(Booking)
            .where(
                Booking.room_id == room_id,
                Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
                Booking.end_time > datetime.now(),
            )
            .order_by(Booking.start_time.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Нельзя {action_label} площадку: есть активная будущая бронь #{active.booking_number}",
        )
