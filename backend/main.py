from collections import Counter
import math
import random
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, date, time, timedelta
from typing import Optional, List

from fastapi import FastAPI, Depends, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text, and_, or_, func
from sqlalchemy.orm import selectinload

from database import init_db, get_db, engine
from models import (
    Room, RoomAmenity, Schedule, Booking, BookingStatus,
    User, UserRole, Review, Favorite, BlogPost, ContactMessage,
    Studio, Service, ServiceCategory, BookingService, PromoCode, Payment, PaymentStatus,
    PaymentMethod, BookingStatusLog, Notification
)
from schemas import (
    RoomCreate, RoomUpdate, RoomResponse, RoomDetailResponse,
    SlotResponse, AvailableSlotsResponse,
    BookingCreate, BookingResponse, BookingStatusUpdate, BookingCancelRequest,
    RefundPreviewResponse, ScheduleResponse, ScheduleItemUpdate,
    ContactMessageResponse,
    UserCreate, UserLogin, UserResponse, TokenResponse,
    UserProfileUpdate, AdminUserCreate, AdminUserUpdate,
    BlogPostResponse, BlogPostCreate, BlogPostUpdate,
    ContactMessageCreate, NewsletterSubscribe,
    ServiceResponse, ServiceCreate, ServiceUpdate,
    PromoValidateRequest, PromoValidateResponse,
    PromoCodeCreate, PromoCodeUpdate, PromoCodeResponse,
    PriceCalculationRequest, PriceCalculationResponse,
    PaymentResponse, BookingStatusLogResponse, NotificationResponse,
    ReviewCreate, ReviewResponse, LatestReviewResponse,
    AdminStatsResponse
)
from services.pricing_service import calculate_pricing_breakdown
from services.booking_service import (
    calculate_cancellation_refund, check_overbooking,
    generate_booking_number, generate_payment_number,
    sync_completed_bookings, refresh_bookings_lifecycle
)
from auth import (
    hash_password, verify_password,
    create_access_token, get_current_user, get_current_admin,
    ACCESS_TOKEN_EXPIRE_MINUTES
)

# Стоимость дополнительных услуг из макета Figma (Экран 04 Бронирование)
ADDITIONAL_SERVICES_PRICING = {
    "Доп. комплект света": 800,
    "Цветной бумажный фон": 500,
    "Визажист": 3500,
    "Ассистент на площадке": 1500
}

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield

app = FastAPI(title="SPACE Booking API", lifespan=lifespan)

# 1. CORS Middleware для React-фронтенда
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Проверка соединения с базой данных
@app.get("/api/check-db", tags=["System"])
async def check_db():
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
        )
        tables = [row[0] for row in result.fetchall()]
        return {"status": "connected", "tables": tables}

# --- Вспомогательная функция расчета слотов ---

TIME_OF_DAY_RANGES = {
    "morning": (0, 12),
    "day": (12, 17),
    "evening": (17, 24),
}


def _schedule_bounds(target_date: date, open_time: time, close_time: time) -> tuple[datetime, datetime]:
    """Границы рабочего дня; close_time=00:00 при открытии > 00:00 означает полночь следующего дня (24:00)."""
    open_dt = datetime.combine(target_date, open_time)
    close_dt = datetime.combine(target_date, close_time)
    if close_time == time(0, 0) and open_time > time(0, 0):
        close_dt += timedelta(days=1)
    return open_dt, close_dt


def _paginate(items: list, offset: int, limit: Optional[int]) -> list:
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
    open_dt, close_dt = _schedule_bounds(target_date, schedule.open_time, schedule.close_time)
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
        is_available = (not is_booked) and (not is_past)

        slots.append(SlotResponse(
            time=slot_start.strftime("%H:%M"),
            is_available=is_available
        ))

        slot_start = slot_end

    return slots

# --- 2. Аутентификация и пользователи (Auth) ---

@app.post(
    "/api/auth/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Auth"]
)
async def register(user_data: UserCreate, db: AsyncSession = Depends(get_db)):
    normalized_email = user_data.email.strip().lower()
    query = select(User).where(func.lower(User.email) == normalized_email)
    result = await db.execute(query)
    existing_user = result.scalar_one_or_none()

    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Пользователь с таким email уже зарегистрирован"
        )

    new_user = User(
        email=normalized_email,
        hashed_password=hash_password(user_data.password),
        full_name=user_data.full_name.strip(),
        phone=user_data.phone,
        role=UserRole.CLIENT
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    token = create_access_token(
        data={"sub": str(new_user.id), "email": new_user.email, "role": new_user.role.value}
    )
    return TokenResponse(access_token=token, token_type="bearer", user=new_user)

@app.post(
    "/api/auth/login",
    response_model=TokenResponse,
    tags=["Auth"]
)
async def login(login_data: UserLogin, db: AsyncSession = Depends(get_db)):
    normalized_email = login_data.email.strip().lower()
    query = select(User).where(func.lower(User.email) == normalized_email)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if not user or not verify_password(login_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Неверный email или пароль",
            headers={"WWW-Authenticate": "Bearer"},
        )

    expires_delta = timedelta(days=30) if login_data.remember else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(
        data={"sub": str(user.id), "email": user.email, "role": user.role.value},
        expires_delta=expires_delta
    )
    return TokenResponse(access_token=token, token_type="bearer", user=user)

async def _ensure_unique_user_email(db: AsyncSession, email: str, exclude_user_id: Optional[int] = None) -> str:
    normalized = email.strip().lower()
    query = select(User).where(func.lower(User.email) == normalized)
    if exclude_user_id is not None:
        query = query.where(User.id != exclude_user_id)
    if (await db.execute(query)).scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Пользователь с таким email уже зарегистрирован"
        )
    return normalized


@app.get(
    "/api/auth/me",
    response_model=UserResponse,
    tags=["Auth"]
)
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@app.patch(
    "/api/auth/me",
    response_model=UserResponse,
    tags=["Auth"]
)
async def update_me(
    profile_data: UserProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Самостоятельное редактирование профиля пользователем без обращения в поддержку"""
    updates = profile_data.model_dump(exclude_unset=True)
    new_password = updates.pop("password", None)
    current_password = updates.pop("current_password", None)

    if "email" in updates and updates["email"] is not None:
        updates["email"] = await _ensure_unique_user_email(db, updates["email"], exclude_user_id=current_user.id)

    if new_password is not None:
        if current_password is not None and not verify_password(current_password, current_user.hashed_password):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неверный текущий пароль")
        current_user.hashed_password = hash_password(new_password)

    for field, value in updates.items():
        setattr(current_user, field, value)

    await db.commit()
    await db.refresh(current_user)
    return current_user


async def _delete_user_and_recalc_reviews(db: AsyncSession, user: User) -> int:
    """Удаляет пользователя и пересчитывает рейтинг залов, отзывы о которых удаляются вместе с его бронями."""
    affected_room_ids = set(
        (
            await db.execute(
                select(Review.room_id)
                .join(Booking, Review.booking_id == Booking.id)
                .where(Booking.user_id == user.id)
            )
        ).scalars().all()
    )
    deleted_id = user.id
    await db.delete(user)
    await db.commit()
    for rid in affected_room_ids:
        await recalc_room_rating(db, rid)
    return deleted_id


@app.delete(
    "/api/auth/me",
    tags=["Auth"]
)
async def delete_me(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Самостоятельное удаление своего аккаунта пользователем"""
    if current_user.role == UserRole.ADMIN:
        other_admins = (
            await db.execute(
                select(User.id).where(User.role == UserRole.ADMIN, User.id != current_user.id).limit(1)
            )
        ).scalar_one_or_none()
        if other_admins is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя удалить единственного администратора"
            )

    deleted_id = await _delete_user_and_recalc_reviews(db, current_user)
    return {"status": "deleted", "id": deleted_id}

# --- 3. Каталог залов и расписание (Rooms & Slots) ---

ROOM_FEATURE_KEYWORDS = {
    "cyclorama": ["циклорам"],
    "daylight": ["дневн", "окна"],
    "makeup": ["грим"],
    "flash": ["импульс", "profoto", "godox"],
    "parking": ["парков"],
    "pets": ["животн"],
}


def _apply_room_filters(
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


@app.get("/api/rooms", response_model=List[RoomResponse], tags=["Rooms"])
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
    db: AsyncSession = Depends(get_db)
):
    tod = None
    if time_of_day and time_of_day.strip():
        tod = time_of_day.strip().lower()
        if tod not in TIME_OF_DAY_RANGES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Недопустимое значение time_of_day (ожидается morning, day или evening)"
            )

    await refresh_bookings_lifecycle(db)
    query = (
        select(Room)
        .options(selectinload(Room.amenities), selectinload(Room.schedules))
        .where(Room.is_active == True)
    )
    query = _apply_room_filters(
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

    result = await db.execute(query)
    rooms = result.scalars().all()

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
                Booking.end_time > day_start
            )
            b_res = await db.execute(b_query)
            bookings_today = b_res.scalars().all()

            calculated = calculate_slots(sched, bookings_today, target_date)
            free_slots = [s.time for s in calculated if s.is_available]
            if tod:
                start_h, end_h = TIME_OF_DAY_RANGES[tod]
                free_slots = [
                    t for t in free_slots
                    if start_h <= int(t.split(":")[0]) < end_h
                ]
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

    return _paginate(response_rooms, offset, limit)

@app.get("/api/rooms/{room_id}", response_model=RoomDetailResponse, tags=["Rooms"])
async def get_room_detail(room_id: int, db: AsyncSession = Depends(get_db)):
    query = (
        select(Room)
        .options(
            selectinload(Room.amenities),
            selectinload(Room.schedules),
            selectinload(Room.reviews)
        )
        .where(Room.id == room_id, Room.is_active == True)
    )
    result = await db.execute(query)
    room = result.scalar_one_or_none()

    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Зал не найден"
        )
    return room

@app.get(
    "/api/rooms/{room_id}/available-slots",
    response_model=AvailableSlotsResponse,
    tags=["Rooms"]
)
async def get_available_slots(
    room_id: int,
    target_date_str: Optional[str] = Query(None, alias="date", description="Дата YYYY-MM-DD (по умолчанию сегодня)"),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    if target_date_str:
        try:
            target_date = datetime.strptime(target_date_str, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Неверный формат даты. Используйте YYYY-MM-DD"
            )
    else:
        target_date = date.today()

    room_res = await db.execute(select(Room).where(Room.id == room_id, Room.is_active == True))
    room = room_res.scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    day_of_week = target_date.weekday()
    sched_res = await db.execute(
        select(Schedule).where(Schedule.room_id == room_id, Schedule.day_of_week == day_of_week)
    )
    sched = sched_res.scalar_one_or_none()

    if not sched:
        return AvailableSlotsResponse(
            room_id=room_id,
            date=str(target_date),
            open_time="00:00",
            close_time="00:00",
            slots=[]
        )

    day_start = datetime.combine(target_date, time.min)
    day_end = datetime.combine(target_date, time.max)
    bookings_res = await db.execute(
        select(Booking).where(
            Booking.room_id == room_id,
            Booking.status != BookingStatus.CANCELLED,
            Booking.start_time < day_end,
            Booking.end_time > day_start
        )
    )
    bookings = bookings_res.scalars().all()

    slots = calculate_slots(sched, bookings, target_date)

    return AvailableSlotsResponse(
        room_id=room_id,
        date=str(target_date),
        open_time=sched.open_time.strftime("%H:%M"),
        close_time=sched.close_time.strftime("%H:%M"),
        slots=slots
    )

# --- 3.1. Отзывы и рейтинги (Reviews) ---

async def recalc_room_rating(db: AsyncSession, room_id: int):
    """
    Пересчет рейтинга зала на основе отзывов:
    rating = round(avg(reviews.rating), 1), reviews_count = count(reviews).
    Если отзывов нет: rating = 0.0, reviews_count = 0.
    """
    query = select(
        func.count(Review.id),
        func.avg(Review.rating)
    ).where(Review.room_id == room_id)
    res = await db.execute(query)
    count, avg_rating = res.one()

    room_res = await db.execute(select(Room).where(Room.id == room_id))
    room = room_res.scalar_one_or_none()
    if room:
        room.reviews_count = count or 0
        room.rating = round(float(avg_rating), 1) if avg_rating is not None else 0.0
        await db.commit()

@app.post(
    "/api/rooms/{room_id}/reviews",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Reviews"]
)
async def create_room_review(
    room_id: int,
    review_data: ReviewCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Оставить отзыв о зале по завершенной брони"""
    await refresh_bookings_lifecycle(db)
    room_res = await db.execute(select(Room).where(Room.id == room_id, Room.is_active == True))
    room = room_res.scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    booking_res = await db.execute(
        select(Booking).options(selectinload(Booking.payments)).where(Booking.id == review_data.booking_id)
    )
    booking = booking_res.scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    if booking.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нельзя оставить отзыв на чужую бронь")

    if booking.room_id != room_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Бронь относится к другому залу")

    if booking.status == BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя оставить отзыв на отмененную бронь")

    if booking.status == BookingStatus.PENDING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя оставить отзыв на неоплаченную бронь")

    if booking.payments and not booking.is_paid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя оставить отзыв на неоплаченную бронь")

    if booking.end_time > datetime.now():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Отзыв можно оставить после посещения")

    existing_review_res = await db.execute(select(Review).where(Review.booking_id == booking.id))
    if existing_review_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="На эту бронь уже оставлен отзыв")

    parts = current_user.full_name.strip().split()
    if len(parts) >= 2:
        author_name = f"{parts[0]} {parts[1][0]}."
    elif len(parts) == 1:
        author_name = parts[0]
    else:
        author_name = "Гость"

    new_review = Review(
        room_id=room_id,
        user_id=current_user.id,
        booking_id=booking.id,
        author_name=author_name,
        rating=review_data.rating,
        text=review_data.text,
        created_at=datetime.utcnow()
    )
    db.add(new_review)
    await db.commit()
    await db.refresh(new_review)

    await recalc_room_rating(db, room_id)

    return new_review

@app.get(
    "/api/reviews/latest",
    response_model=List[LatestReviewResponse],
    tags=["Reviews"]
)
async def get_latest_reviews(
    limit: int = Query(3, ge=1, le=20, description="Количество последних отзывов"),
    db: AsyncSession = Depends(get_db)
):
    """Последние отзывы для главной страницы"""
    query = (
        select(Review)
        .join(Room, Review.room_id == Room.id)
        .options(selectinload(Review.room))
        .where(Room.is_active == True)
        .order_by(Review.created_at.desc())
        .limit(limit)
    )
    res = await db.execute(query)
    reviews = res.scalars().all()

    result = []
    for r in reviews:
        result.append(LatestReviewResponse(
            id=r.id,
            author_name=r.author_name,
            rating=r.rating,
            text=r.text,
            created_at=r.created_at,
            room_id=r.room_id,
            room_name=r.room.name if r.room else ""
        ))
    return result

@app.get(
    "/api/rooms/{room_id}/reviews",
    response_model=List[ReviewResponse],
    tags=["Reviews"]
)
async def get_room_reviews(
    room_id: int,
    db: AsyncSession = Depends(get_db)
):
    """Список отзывов по залу"""
    query = (
        select(Review)
        .where(Review.room_id == room_id)
        .order_by(Review.created_at.desc())
    )
    res = await db.execute(query)
    return res.scalars().all()

# --- Услуги, Промокоды и Калькулятор цен (Enterprise) ---

@app.get("/api/services", response_model=List[ServiceResponse], tags=["Services"])
async def get_services(
    category: Optional[ServiceCategory] = Query(None, description="Фильтр по категории услуги"),
    search: Optional[str] = Query(None, description="Поиск по названию или описанию услуги"),
    is_per_hour: Optional[bool] = Query(None, description="Почасовая оплата"),
    db: AsyncSession = Depends(get_db)
):
    """Получение каталога платных дополнительных услуг и оборудования"""
    query = select(Service).where(Service.is_active == True)
    if category is not None:
        query = query.where(Service.category == category)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(Service.name.ilike(term), Service.description.ilike(term)))
    if is_per_hour is not None:
        query = query.where(Service.is_per_hour == is_per_hour)
    query = query.order_by(Service.id.asc())
    res = await db.execute(query)
    return res.scalars().all()

@app.post("/api/promo/validate", response_model=PromoValidateResponse, tags=["Promo"])
async def validate_promo_code(
    promo_req: PromoValidateRequest,
    db: AsyncSession = Depends(get_db)
):
    """Проверка промокода и расчет скидки"""
    query = select(PromoCode).where(
        PromoCode.code == promo_req.code.strip().upper(),
        PromoCode.is_active == True
    )
    res = await db.execute(query)
    promo = res.scalar_one_or_none()

    if not promo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Промокод не найден или срок его действия истек"
        )

    if promo.current_uses >= promo.max_uses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Лимит использований данного промокода исчерпан"
        )

    calculated_discount = int(promo_req.total_amount * (promo.discount_percent / 100.0))
    if promo.max_discount and calculated_discount > promo.max_discount:
        discount_amount = promo.max_discount
    else:
        discount_amount = calculated_discount

    final_total = max(0, promo_req.total_amount - discount_amount)
    return PromoValidateResponse(
        valid=True,
        code=promo.code,
        discount_percent=promo.discount_percent,
        discount_amount=discount_amount,
        final_total=final_total,
        message=f"Промокод применен! Скидка {promo.discount_percent}% (-{discount_amount} ₽)"
    )

async def _resolve_active_services(db: AsyncSession, service_ids: List[int]) -> List[tuple[Service, int]]:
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
            detail=f"Выбраны несуществующие или неактивные услуги: {missing}"
        )
    return [(services_map[sid], qty) for sid, qty in counts.items()]


async def _resolve_valid_promo(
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
            detail="Промокод не найден или срок его действия истек"
        )
    if promo.current_uses >= promo.max_uses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Лимит использований данного промокода исчерпан"
        )
    return promo


def _normalize_and_validate_interval(raw_start: datetime, raw_end: datetime) -> tuple[datetime, datetime]:
    start_time = raw_start.replace(tzinfo=None) if raw_start.tzinfo else raw_start
    end_time = raw_end.replace(tzinfo=None) if raw_end.tzinfo else raw_end

    if start_time >= end_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Время окончания брони должно быть позже времени начала"
        )
    is_midnight_end = (
        end_time.time() == time(0, 0)
        and end_time.date() == start_time.date() + timedelta(days=1)
    )
    if start_time.date() != end_time.date() and not is_midnight_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Бронирование должно начинаться и заканчиваться в пределах одного календарного дня"
        )
    duration_sec = (end_time - start_time).total_seconds()
    if duration_sec < 3600:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Минимальная продолжительность бронирования — 1 час"
        )
    if duration_sec % 3600 != 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Продолжительность бронирования должна быть кратна 1 часу"
        )
    return start_time, end_time


@app.post("/api/pricing/calculate", response_model=PriceCalculationResponse, tags=["Bookings"])
async def calculate_price(
    req: PriceCalculationRequest,
    db: AsyncSession = Depends(get_db)
):
    """Калькулятор стоимости бронирования: выходные, скидка от 4 часов, услуги и промокод"""
    start_time, end_time = _normalize_and_validate_interval(req.start_time, req.end_time)

    room_res = await db.execute(select(Room).where(Room.id == req.room_id, Room.is_active == True))
    room = room_res.scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    services_with_qty = await _resolve_active_services(db, req.service_ids)
    promo = await _resolve_valid_promo(db, req.promo_code)

    breakdown = calculate_pricing_breakdown(
        price_per_hour=room.price_per_hour,
        start_time=start_time,
        end_time=end_time,
        services=services_with_qty,
        promo_code=promo
    )
    return PriceCalculationResponse(
        duration_hours=breakdown["duration_hours"],
        base_price_per_hour=breakdown["base_price_per_hour"],
        effective_hourly_rate=breakdown["effective_hourly_rate"],
        is_weekend=breakdown["is_weekend"],
        duration_discount_percent=breakdown["duration_discount_percent"],
        duration_discount_amount=breakdown["duration_discount_amount"],
        hall_subtotal=breakdown["hall_subtotal"],
        services_subtotal=breakdown["services_subtotal"],
        promo_discount_amount=breakdown["promo_discount_amount"],
        final_total=breakdown["final_total"]
    )

# --- 4. Бронирования (Bookings) ---

@app.post(
    "/api/bookings",
    response_model=BookingResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Bookings"]
)
async def create_booking(
    booking_data: BookingCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    start_time, end_time = _normalize_and_validate_interval(booking_data.start_time, booking_data.end_time)

    if start_time < datetime.now() - timedelta(minutes=5):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя забронировать зал на прошедшее время"
        )

    # Блокировка строки зала до завершения транзакции защищает от race condition при одновременной броне
    room_res = await db.execute(
        select(Room).where(Room.id == booking_data.room_id, Room.is_active == True).with_for_update()
    )
    room = room_res.scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    day_of_week = start_time.weekday()
    sched_res = await db.execute(
        select(Schedule).where(Schedule.room_id == room.id, Schedule.day_of_week == day_of_week)
    )
    sched = sched_res.scalar_one_or_none()
    if not sched:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="В выбранный день зал не работает")

    open_dt, close_dt = _schedule_bounds(start_time.date(), sched.open_time, sched.close_time)
    if start_time < open_dt or end_time > close_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Зал работает с {sched.open_time.strftime('%H:%M')} до {sched.close_time.strftime('%H:%M')}"
        )

    # Защита от овербукинга
    is_busy = await check_overbooking(db, room.id, start_time, end_time)
    if is_busy:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Выбранное время уже занято другой бронью"
        )

    # Проверка и списание промокода
    promo_obj = await _resolve_valid_promo(db, booking_data.promo_code, for_update=True)
    if promo_obj:
        promo_obj.current_uses += 1

    # Загрузка и проверка активных услуг
    selected_services = await _resolve_active_services(db, booking_data.service_ids)

    # Расчет цены
    pricing = calculate_pricing_breakdown(
        price_per_hour=room.price_per_hour,
        start_time=start_time,
        end_time=end_time,
        services=selected_services,
        promo_code=promo_obj
    )

    # Обратная совместимость с текстовыми услугами из фронтенда Даниэля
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
        contact_phone=booking_data.contact_phone or current_user.phone
    )
    db.add(new_booking)
    await db.flush()

    # Сохранение услуг в связующую таблицу (3НФ)
    for svc, qty in selected_services:
        db.add(BookingService(
            booking_id=new_booking.id,
            service_id=svc.id,
            quantity=qty,
            price_at_booking=svc.price
        ))

    # Создание записи в таблице платежей (ожидает оплаты через /pay)
    db.add(Payment(
        payment_number=generate_payment_number(),
        booking_id=new_booking.id,
        amount=total_price,
        status=PaymentStatus.PENDING,
        payment_method=PaymentMethod.CARD,
        transaction_id=None,
        paid_at=None
    ))

    # Запись в журнал аудита (BookingStatusLog)
    db.add(BookingStatusLog(
        booking_id=new_booking.id,
        old_status=None,
        new_status=BookingStatus.PENDING.value,
        changed_by_user_id=current_user.id,
        comment="Бронирование создано клиентом, ожидает оплаты"
    ))

    # Создание уведомления для клиента
    db.add(Notification(
        user_id=current_user.id,
        title="Бронирование создано",
        message=f"Зал «{room.name}» забронирован на {start_time.strftime('%d.%m.%Y %H:%M')}. Номер: {booking_code}. Ожидает оплаты.",
        type="info"
    ))

    await db.commit()

    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
        )
        .where(Booking.id == new_booking.id)
    )
    res = await db.execute(query)
    return res.scalar_one()

@app.get("/api/bookings/my", response_model=List[BookingResponse], tags=["Bookings"])
async def get_my_bookings(
    tab: Optional[str] = Query(None, description="Фильтр для личного кабинета: upcoming, past, cancelled"),
    booking_status: Optional[BookingStatus] = Query(None, alias="status", description="Фильтр по точному статусу"),
    search: Optional[str] = Query(None, description="Поиск по номеру брони, залу, имени или телефону"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
        )
        .where(Booking.user_id == current_user.id)
    )

    now = datetime.now()
    if tab == "upcoming":
        query = query.where(
            Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
            Booking.end_time >= now
        )
    elif tab == "past":
        query = query.where(
            or_(
                Booking.status == BookingStatus.COMPLETED,
                and_(Booking.status != BookingStatus.CANCELLED, Booking.end_time < now)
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
    res = await db.execute(query)
    return res.scalars().all()

async def _determine_restore_status(db: AsyncSession, booking: Booking) -> BookingStatus:
    """Определяет корректный статус при восстановлении отмененной записи (confirmed если была оплачена/подтверждена, иначе pending)."""
    log_res = await db.execute(
        select(BookingStatusLog)
        .where(
            BookingStatusLog.booking_id == booking.id,
            BookingStatusLog.new_status == BookingStatus.CANCELLED.value,
        )
        .order_by(BookingStatusLog.id.desc())
        .limit(1)
    )
    cancel_log = log_res.scalar_one_or_none()
    if cancel_log and cancel_log.old_status == BookingStatus.CONFIRMED.value:
        return BookingStatus.CONFIRMED

    pay_res = await db.execute(
        select(Payment).where(
            Payment.booking_id == booking.id,
            Payment.status.in_([PaymentStatus.PAID, PaymentStatus.REFUNDED]),
        )
    )
    if pay_res.scalars().first():
        return BookingStatus.CONFIRMED

    return BookingStatus.PENDING


async def _cancel_booking_with_reason(
    db: AsyncSession,
    booking: Booking,
    actor_user_id: int,
    reason: str,
) -> None:
    """Общая логика отмены будущей записи с обязательной причиной, возвратом оплаты и логом."""
    old_status = booking.status.value

    pay_res = await db.execute(
        select(Payment).where(Payment.booking_id == booking.id)
    )
    payments = pay_res.scalars().all()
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
        promo_res = await db.execute(select(PromoCode).where(PromoCode.id == booking.promo_code_id))
        promo_obj = promo_res.scalar_one_or_none()
        if promo_obj and promo_obj.current_uses > 0:
            promo_obj.current_uses -= 1

    db.add(BookingStatusLog(
        booking_id=booking.id,
        old_status=old_status,
        new_status=BookingStatus.CANCELLED.value,
        changed_by_user_id=actor_user_id,
        comment=f"Отменено. Причина: {reason}. {refund_msg}."
    ))

    db.add(Notification(
        user_id=booking.user_id,
        title="Бронирование отменено",
        message=f"Бронь {booking.booking_number} отменена. Причина: {reason}. {refund_msg}.",
        type="warning"
    ))


@app.patch("/api/bookings/{booking_id}/cancel", response_model=BookingResponse, tags=["Bookings"])
async def cancel_booking(
    booking_id: int,
    cancel_data: BookingCancelRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
        )
        .where(Booking.id == booking_id)
    )
    res = await db.execute(query)
    booking = res.scalar_one_or_none()

    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на отмену этой брони")

    if booking.status == BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Бронирование уже отменено")

    if booking.status == BookingStatus.COMPLETED or booking.end_time <= datetime.now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отменить уже прошедшую или завершенную запись"
        )

    if current_user.role != UserRole.ADMIN and booking.start_time <= datetime.now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отменить уже начавшуюся запись"
        )

    reason = cancel_data.reason.strip()
    if len(reason) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Необходимо указать причину отмены (минимум 3 символа)"
        )

    await _cancel_booking_with_reason(db, booking, current_user.id, reason)
    await db.commit()
    await db.refresh(booking)
    return booking

@app.post("/api/bookings/{booking_id}/pay", tags=["Payments"])
async def pay_booking(
    booking_id: int,
    payment_method: str = Query("card", description="card, sbp, invoice, cash"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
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
            detail="Недопустимый способ оплаты. Доступны: card, sbp, invoice, cash"
        )

    query = select(Booking).where(Booking.id == booking_id)
    res = await db.execute(query)
    booking = res.scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на оплату этой брони")

    if booking.status == BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя оплатить отменённое бронирование")

    if booking.status == BookingStatus.COMPLETED or booking.end_time <= datetime.now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя оплатить уже прошедшее или завершённое бронирование"
        )

    p_query = select(Payment).where(Payment.booking_id == booking.id)
    p_res = await db.execute(p_query)
    payment = p_res.scalars().first()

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
            paid_at=paid_at_val
        )
        db.add(payment)
    else:
        payment.status = new_pay_status
        payment.payment_method = method_enum
        payment.transaction_id = tx_code
        payment.paid_at = paid_at_val

    booking.status = BookingStatus.CONFIRMED

    # Лог аудита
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
        comment=log_comment
    ))

    # Уведомление
    if is_offline_method:
        db.add(Notification(
            user_id=booking.user_id,
            title="Бронирование подтверждено",
            message=f"Бронь {booking.booking_number} подтверждена ({method_enum.value.upper()}). Оплата {booking.total_price} ₽ при посещении/по счёту.",
            type="info"
        ))
    else:
        db.add(Notification(
            user_id=booking.user_id,
            title="Оплата успешно проведена",
            message=f"Платеж на сумму {booking.total_price} ₽ по брони {booking.booking_number} успешно зачислен.",
            type="success"
        ))

    await db.commit()
    await db.refresh(payment)

    return {
        "success": True,
        "is_paid": not is_offline_method,
        "message": "Бронирование подтверждено, ожидается оплата при посещении или по счёту" if is_offline_method else "Оплата успешно подтверждена",
        "payment": {
            "payment_number": payment.payment_number,
            "amount": payment.amount,
            "status": payment.status.value,
            "payment_method": payment.payment_method.value,
            "transaction_id": payment.transaction_id,
            "paid_at": payment.paid_at.isoformat() if payment.paid_at else None
        }
    }

@app.get("/api/bookings/{booking_id}/receipt", tags=["Bookings"])
async def get_booking_receipt(
    booking_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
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
    res = await db.execute(query)
    booking = res.scalar_one_or_none()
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
            "price": booking.room.price_per_hour * duration_hours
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
            "price": weekend_surcharge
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
            "price": line_total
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
                    "price": svc_price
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
                "price": -duration_disc
            })
        if promo_disc > 0:
            items.append({
                "name": "Скидка по промокоду",
                "quantity": 1,
                "unit_price": -promo_disc,
                "total_price": -promo_disc,
                "price": -promo_disc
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
            "email": booking.user.email if booking.user else current_user.email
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
            "paid_at": active_payment.paid_at.isoformat() if active_payment and active_payment.paid_at else None
        }
    }

# --- 5. Избранное (Favorites, Экран 07) ---

@app.get("/api/favorites", response_model=List[RoomResponse], tags=["Favorites"])
async def get_favorites(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    query = (
        select(Room)
        .join(Favorite, Favorite.room_id == Room.id)
        .options(selectinload(Room.amenities))
        .where(Favorite.user_id == current_user.id, Room.is_active == True)
    )
    res = await db.execute(query)
    return res.scalars().all()

@app.post("/api/favorites/{room_id}", status_code=status.HTTP_201_CREATED, tags=["Favorites"])
async def add_to_favorites(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    room_res = await db.execute(select(Room).where(Room.id == room_id, Room.is_active == True))
    if not room_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    fav_check = await db.execute(
        select(Favorite).where(Favorite.user_id == current_user.id, Favorite.room_id == room_id)
    )
    if fav_check.scalar_one_or_none():
        return {"status": "already_in_favorites"}

    new_fav = Favorite(user_id=current_user.id, room_id=room_id)
    db.add(new_fav)
    await db.commit()
    return {"status": "added"}

@app.delete("/api/favorites/{room_id}", tags=["Favorites"])
async def remove_from_favorites(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    fav_res = await db.execute(
        select(Favorite).where(Favorite.user_id == current_user.id, Favorite.room_id == room_id)
    )
    fav = fav_res.scalar_one_or_none()
    if fav:
        await db.delete(fav)
        await db.commit()
    return {"status": "removed"}

# --- 6. Блог SPACE (Экран 08) ---

@app.get("/api/blog/posts", response_model=List[BlogPostResponse], tags=["Blog"])
async def get_blog_posts(
    category: Optional[str] = Query(None, description="Категория: Гайды, Свет, Мероприятия, Владельцам"),
    search: Optional[str] = Query(None, description="Поиск по заголовку или описанию"),
    db: AsyncSession = Depends(get_db)
):
    query = select(BlogPost).order_by(BlogPost.is_featured.desc(), BlogPost.created_at.desc())
    if category and category != "Все":
        query = query.where(BlogPost.category.ilike(f"%{category}%"))
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(BlogPost.title.ilike(term), BlogPost.description.ilike(term)))
    res = await db.execute(query)
    return res.scalars().all()

# --- 7. Контакты и подписка (Экран 08 & 09) ---

@app.post("/api/contact", status_code=status.HTTP_201_CREATED, tags=["Feedback"])
async def submit_contact_form(
    contact_data: ContactMessageCreate,
    db: AsyncSession = Depends(get_db)
):
    new_msg = ContactMessage(
        name=contact_data.name,
        email=contact_data.email,
        topic=contact_data.topic,
        message=contact_data.message
    )
    db.add(new_msg)
    await db.commit()
    return {"status": "sent", "message": "Спасибо за ваше сообщение! Мы ответим в ближайшее время."}

@app.post("/api/newsletter/subscribe", status_code=status.HTTP_200_OK, tags=["Feedback"])
async def subscribe_newsletter(
    data: NewsletterSubscribe
):
    return {"status": "subscribed", "message": f"Email {data.email} успешно подписан на рассылку новых площадок!"}

# --- 8. Уведомления пользователей (Notifications) ---

@app.get("/api/notifications", response_model=List[NotificationResponse], tags=["Notifications"])
async def get_my_notifications(
    is_read: Optional[bool] = Query(None, description="Фильтр по прочитанности"),
    notif_type: Optional[str] = Query(None, alias="type", description="Тип уведомления"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Получение списка персональных уведомлений пользователя"""
    query = select(Notification).where(Notification.user_id == current_user.id)
    if is_read is not None:
        query = query.where(Notification.is_read == is_read)
    if notif_type and notif_type.strip():
        query = query.where(Notification.type == notif_type.strip())
    query = query.order_by(Notification.created_at.desc())
    res = await db.execute(query)
    return res.scalars().all()

@app.patch("/api/notifications/{notification_id}/read", tags=["Notifications"])
async def mark_notification_read(
    notification_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Пометить уведомление как прочитанное"""
    query = select(Notification).where(
        Notification.id == notification_id,
        Notification.user_id == current_user.id
    )
    res = await db.execute(query)
    notif = res.scalar_one_or_none()
    if not notif:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Уведомление не найдено")

    notif.is_read = True
    await db.commit()
    return {"success": True, "notification_id": notification_id}

@app.post("/api/notifications/read-all", tags=["Notifications"])
async def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Пометить все уведомления как прочитанные"""
    query = select(Notification).where(
        Notification.user_id == current_user.id,
        Notification.is_read == False
    )
    res = await db.execute(query)
    notifs = res.scalars().all()
    for n in notifs:
        n.is_read = True
    await db.commit()
    return {"success": True, "count": len(notifs)}

# --- 9. Административная панель (Admin) ---

@app.get("/api/admin/stats", response_model=AdminStatsResponse, tags=["Admin"])
async def get_admin_stats(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    res = await db.execute(select(Booking).options(selectinload(Booking.payments)))
    bookings = res.scalars().all()
    today_str = date.today()

    pending_cnt = sum(1 for b in bookings if b.status == BookingStatus.PENDING)
    confirmed_cnt = sum(1 for b in bookings if b.status == BookingStatus.CONFIRMED)
    completed_cnt = sum(1 for b in bookings if b.status == BookingStatus.COMPLETED)
    cancelled_cnt = sum(1 for b in bookings if b.status == BookingStatus.CANCELLED)
    revenue = sum(
        b.total_price
        for b in bookings
        if b.status == BookingStatus.COMPLETED and b.is_paid
    )
    today_cnt = sum(
        1 for b in bookings
        if b.status != BookingStatus.CANCELLED and b.start_time.date() == today_str
    )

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

@app.get("/api/admin/bookings", response_model=List[BookingResponse], tags=["Admin"])
async def get_all_bookings(
    booking_status: Optional[BookingStatus] = Query(None, alias="status", description="Фильтр по статусу: pending, confirmed, completed, cancelled"),
    search: Optional[str] = Query(None, description="Поиск по номеру, клиенту, телефону, email или залу"),
    room_id: Optional[int] = Query(None, description="Фильтр по залу"),
    user_id: Optional[int] = Query(None, description="Фильтр по пользователю"),
    date_from: Optional[date] = Query(None, description="Начало периода (YYYY-MM-DD)"),
    date_to: Optional[date] = Query(None, description="Конец периода (YYYY-MM-DD)"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
        )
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

    query = query.order_by(Booking.created_at.desc())
    res = await db.execute(query)
    return res.scalars().all()

async def _restore_cancelled_booking(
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


@app.patch("/api/admin/bookings/{booking_id}/status", response_model=BookingResponse, tags=["Admin"])
async def update_booking_status(
    booking_id: int,
    status_update: BookingStatusUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
        )
        .where(Booking.id == booking_id)
    )
    res = await db.execute(query)
    booking = res.scalar_one_or_none()

    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    old_status = booking.status
    new_status = status_update.status
    if old_status == new_status:
        return booking

    if old_status == BookingStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Завершенную запись нельзя изменить или отменить"
        )

    is_past = booking.end_time <= datetime.now()
    if is_past:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отменять или восстанавливать уже прошедшую запись"
        )

    if new_status == BookingStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя отметить будущую запись как завершенную до окончания времени"
        )

    if new_status == BookingStatus.CANCELLED:
        reason = (status_update.cancellation_reason or "").strip()
        if len(reason) < 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="При отмене записи необходимо указать причину (минимум 3 символа)"
            )
        await _cancel_booking_with_reason(db, booking, admin.id, reason)
    elif old_status == BookingStatus.CANCELLED:
        expected_restore = await _determine_restore_status(db, booking)
        if new_status == BookingStatus.PENDING and expected_restore == BookingStatus.CONFIRMED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Оплаченную/подтвержденную бронь нельзя вернуть в статус 'Ожидает' — восстановите в 'Подтверждена'"
            )
        await _restore_cancelled_booking(db, booking, new_status, admin.id, "Бронирование восстановлено администратором")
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
            comment="Статус изменен администратором"
        ))

    await db.commit()
    await db.refresh(booking)
    return booking


@app.post("/api/admin/bookings/{booking_id}/restore", response_model=BookingResponse, tags=["Admin"])
async def restore_booking(
    booking_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """Восстановление отмененной будущей записи в ее корректный статус (confirmed или pending)"""
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
        )
        .where(Booking.id == booking_id)
    )
    res = await db.execute(query)
    booking = res.scalar_one_or_none()

    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    if booking.status != BookingStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Восстановить можно только отмененную запись")

    if booking.end_time <= datetime.now():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя восстановить уже прошедшую запись")

    target_status = await _determine_restore_status(db, booking)
    await _restore_cancelled_booking(
        db,
        booking,
        target_status,
        admin.id,
        f"Запись восстановлена администратором в статус {target_status.value}",
    )

    await db.commit()
    await db.refresh(booking)
    return booking


@app.post("/api/admin/bookings/{booking_id}/confirm-payment", response_model=BookingResponse, tags=["Admin"])
async def admin_confirm_payment(
    booking_id: int,
    payment_method: Optional[str] = Query(None, description="Способ фактической оплаты: card, sbp, invoice, cash"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """Фиксация фактической оплаты администратором (например, наличными на месте или по счёту)"""
    await refresh_bookings_lifecycle(db)
    query = (
        select(Booking)
        .options(
            selectinload(Booking.room).selectinload(Room.amenities),
            selectinload(Booking.review),
            selectinload(Booking.payments)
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
    now_utc = datetime.utcnow()
    tx_code = f"TX-{uuid.uuid4().hex[:10].upper()}"
    payment = booking.payments[0] if booking.payments else None

    chosen_method = None
    if payment_method:
        chosen_method = method_map.get(payment_method.strip().lower())
        if not chosen_method:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Недопустимый способ оплаты")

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
    res = await db.execute(query)
    return res.scalar_one()


# --- 9.1. Admin CRUD: Площадки (Rooms) ---

async def _ensure_studio_exists(db: AsyncSession, studio_id: Optional[int]) -> None:
    if studio_id is None:
        return
    exists = (await db.execute(select(Studio.id).where(Studio.id == studio_id))).scalar_one_or_none()
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Студия с ID {studio_id} не найдена"
        )


@app.get("/api/admin/studios", tags=["Admin"])
async def admin_list_studios(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(Studio).order_by(Studio.id.asc()))
    studios = res.scalars().all()
    return [
        {"id": s.id, "name": s.name, "city": s.city, "address": s.address, "metro": s.metro}
        for s in studios
    ]


@app.get("/api/admin/rooms", response_model=List[RoomResponse], tags=["Admin"])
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
    db: AsyncSession = Depends(get_db)
):
    query = select(Room).options(selectinload(Room.amenities))
    if is_active is not None:
        query = query.where(Room.is_active == is_active)
    query = _apply_room_filters(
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
    res = await db.execute(query)
    return res.scalars().all()


@app.post("/api/admin/rooms", response_model=RoomResponse, status_code=status.HTTP_201_CREATED, tags=["Admin"])
async def admin_create_room(
    room_data: RoomCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    await _ensure_studio_exists(db, room_data.studio_id)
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

    # Расписание по умолчанию на всю неделю (09:00 - 22:00), чтобы зал сразу был доступен для брони
    for dow in range(7):
        db.add(Schedule(
            room_id=new_room.id,
            day_of_week=dow,
            open_time=time(9, 0),
            close_time=time(22, 0),
        ))

    await db.commit()
    res = await db.execute(
        select(Room).options(selectinload(Room.amenities)).where(Room.id == new_room.id)
    )
    return res.scalar_one()


async def _ensure_no_future_active_bookings_for_room(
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


@app.patch("/api/admin/rooms/{room_id}", response_model=RoomResponse, tags=["Admin"])
async def admin_update_room(
    room_id: int,
    room_data: RoomUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(
        select(Room).options(selectinload(Room.amenities)).where(Room.id == room_id)
    )
    room = res.scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    updates = room_data.model_dump(exclude_unset=True)
    amenities_list = updates.pop("amenities", None)

    if updates.get("is_active") is False and room.is_active:
        await _ensure_no_future_active_bookings_for_room(db, room_id, "отключить")

    if "studio_id" in updates:
        await _ensure_studio_exists(db, updates["studio_id"])

    for field, value in updates.items():
        setattr(room, field, value)

    if amenities_list is not None:
        room.amenities.clear()
        for am in amenities_list:
            am_name = am.strip()
            if am_name:
                room.amenities.append(RoomAmenity(room_id=room.id, name=am_name))

    await db.commit()
    res = await db.execute(
        select(Room).options(selectinload(Room.amenities)).where(Room.id == room.id)
    )
    return res.scalar_one()


@app.delete("/api/admin/rooms/{room_id}", tags=["Admin"])
async def admin_delete_room(
    room_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(Room).where(Room.id == room_id))
    room = res.scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    await _ensure_no_future_active_bookings_for_room(db, room_id, "удалить или отключить")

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


# --- 9.2. Admin CRUD: Услуги (Services) ---

@app.get("/api/admin/services", response_model=List[ServiceResponse], tags=["Admin"])
async def admin_list_services(
    category: Optional[ServiceCategory] = Query(None, description="Фильтр по категории услуги"),
    search: Optional[str] = Query(None, description="Поиск по названию или описанию"),
    is_active: Optional[bool] = Query(None, description="Фильтр активности"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    query = select(Service)
    if category is not None:
        query = query.where(Service.category == category)
    if is_active is not None:
        query = query.where(Service.is_active == is_active)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(Service.name.ilike(term), Service.description.ilike(term)))
    query = query.order_by(Service.id.asc())
    res = await db.execute(query)
    return res.scalars().all()


@app.post("/api/admin/services", response_model=ServiceResponse, status_code=status.HTTP_201_CREATED, tags=["Admin"])
async def admin_create_service(
    service_data: ServiceCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    new_service = Service(**service_data.model_dump())
    db.add(new_service)
    await db.commit()
    await db.refresh(new_service)
    return new_service


@app.patch("/api/admin/services/{service_id}", response_model=ServiceResponse, tags=["Admin"])
async def admin_update_service(
    service_id: int,
    service_data: ServiceUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(Service).where(Service.id == service_id))
    svc = res.scalar_one_or_none()
    if not svc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Услуга не найдена")

    for field, value in service_data.model_dump(exclude_unset=True).items():
        setattr(svc, field, value)

    await db.commit()
    await db.refresh(svc)
    return svc


@app.delete("/api/admin/services/{service_id}", tags=["Admin"])
async def admin_delete_service(
    service_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(Service).where(Service.id == service_id))
    svc = res.scalar_one_or_none()
    if not svc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Услуга не найдена")

    used = (
        await db.execute(select(BookingService.id).where(BookingService.service_id == service_id).limit(1))
    ).scalar_one_or_none()

    if used is not None:
        svc.is_active = False
        await db.commit()
        return {"status": "deactivated", "id": service_id}

    await db.delete(svc)
    await db.commit()
    return {"status": "deleted", "id": service_id}


# --- 9.3. Admin CRUD: Промокоды (PromoCodes) ---

@app.get("/api/admin/promo-codes", response_model=List[PromoCodeResponse], tags=["Admin"])
async def admin_list_promo_codes(
    search: Optional[str] = Query(None, description="Поиск по коду промокода"),
    is_active: Optional[bool] = Query(None, description="Фильтр активности"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    query = select(PromoCode)
    if is_active is not None:
        query = query.where(PromoCode.is_active == is_active)
    if search and search.strip():
        query = query.where(PromoCode.code.ilike(f"%{search.strip()}%"))
    query = query.order_by(PromoCode.id.desc())
    res = await db.execute(query)
    return res.scalars().all()


@app.post("/api/admin/promo-codes", response_model=PromoCodeResponse, status_code=status.HTTP_201_CREATED, tags=["Admin"])
async def admin_create_promo_code(
    promo_data: PromoCodeCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    normalized_code = promo_data.code.strip().upper()
    existing = await db.execute(select(PromoCode).where(PromoCode.code == normalized_code))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Промокод с таким кодом уже существует")

    new_promo = PromoCode(
        code=normalized_code,
        discount_percent=promo_data.discount_percent,
        max_discount=promo_data.max_discount,
        max_uses=promo_data.max_uses,
        is_active=promo_data.is_active,
    )
    db.add(new_promo)
    await db.commit()
    await db.refresh(new_promo)
    return new_promo


@app.patch("/api/admin/promo-codes/{promo_id}", response_model=PromoCodeResponse, tags=["Admin"])
async def admin_update_promo_code(
    promo_id: int,
    promo_data: PromoCodeUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(PromoCode).where(PromoCode.id == promo_id))
    promo = res.scalar_one_or_none()
    if not promo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Промокод не найден")

    updates = promo_data.model_dump(exclude_unset=True)
    if "code" in updates and updates["code"] is not None:
        normalized_code = updates["code"].strip().upper()
        dup = await db.execute(
            select(PromoCode).where(PromoCode.code == normalized_code, PromoCode.id != promo_id)
        )
        if dup.scalar_one_or_none():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Промокод с таким кодом уже существует")
        updates["code"] = normalized_code

    for field, value in updates.items():
        setattr(promo, field, value)

    await db.commit()
    await db.refresh(promo)
    return promo


@app.delete("/api/admin/promo-codes/{promo_id}", tags=["Admin"])
async def admin_delete_promo_code(
    promo_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(PromoCode).where(PromoCode.id == promo_id))
    promo = res.scalar_one_or_none()
    if not promo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Промокод не найден")

    used = (
        await db.execute(select(Booking.id).where(Booking.promo_code_id == promo_id).limit(1))
    ).scalar_one_or_none()

    if used is not None:
        promo.is_active = False
        await db.commit()
        return {"status": "deactivated", "id": promo_id}

    await db.delete(promo)
    await db.commit()
    return {"status": "deleted", "id": promo_id}


# --- 9.4. Admin CRUD: Блог (BlogPosts) ---

@app.get("/api/admin/blog/posts", response_model=List[BlogPostResponse], tags=["Admin"])
async def admin_list_blog_posts(
    category: Optional[str] = Query(None, description="Фильтр по категории"),
    search: Optional[str] = Query(None, description="Поиск по заголовку или описанию"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    query = select(BlogPost)
    if category and category != "Все":
        query = query.where(BlogPost.category.ilike(f"%{category}%"))
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(BlogPost.title.ilike(term), BlogPost.description.ilike(term)))
    query = query.order_by(BlogPost.created_at.desc())
    res = await db.execute(query)
    return res.scalars().all()


@app.post("/api/admin/blog/posts", response_model=BlogPostResponse, status_code=status.HTTP_201_CREATED, tags=["Admin"])
async def admin_create_blog_post(
    post_data: BlogPostCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    post = BlogPost(**post_data.model_dump())
    db.add(post)
    await db.commit()
    await db.refresh(post)
    return post


@app.patch("/api/admin/blog/posts/{post_id}", response_model=BlogPostResponse, tags=["Admin"])
async def admin_update_blog_post(
    post_id: int,
    post_data: BlogPostUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(BlogPost).where(BlogPost.id == post_id))
    post = res.scalar_one_or_none()
    if not post:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    for field, value in post_data.model_dump(exclude_unset=True).items():
        setattr(post, field, value)

    await db.commit()
    await db.refresh(post)
    return post


@app.delete("/api/admin/blog/posts/{post_id}", tags=["Admin"])
async def admin_delete_blog_post(
    post_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(BlogPost).where(BlogPost.id == post_id))
    post = res.scalar_one_or_none()
    if not post:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    await db.delete(post)
    await db.commit()
    return {"status": "deleted", "id": post_id}


# --- 9.5. Admin CRUD: Пользователи (Users) ---

@app.get("/api/admin/users", response_model=List[UserResponse], tags=["Admin"])
async def admin_list_users(
    search: Optional[str] = Query(None, description="Поиск по имени, email или телефону"),
    role: Optional[UserRole] = Query(None, description="Фильтр по роли: client, admin"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    query = select(User)
    if role is not None:
        query = query.where(User.role == role)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                User.full_name.ilike(term),
                User.email.ilike(term),
                User.phone.ilike(term),
            )
        )
    query = query.order_by(User.id.asc())
    res = await db.execute(query)
    return res.scalars().all()


@app.get("/api/admin/users/{user_id}", response_model=UserResponse, tags=["Admin"])
async def admin_get_user(
    user_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
    return user


@app.post("/api/admin/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED, tags=["Admin"])
async def admin_create_user(
    user_data: AdminUserCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    normalized_email = await _ensure_unique_user_email(db, user_data.email)
    new_user = User(
        email=normalized_email,
        hashed_password=hash_password(user_data.password),
        full_name=user_data.full_name.strip(),
        phone=user_data.phone,
        role=user_data.role,
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)
    return new_user


@app.patch("/api/admin/users/{user_id}", response_model=UserResponse, tags=["Admin"])
async def admin_update_user(
    user_id: int,
    user_data: AdminUserUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")

    updates = user_data.model_dump(exclude_unset=True)
    new_password = updates.pop("password", None)

    if "email" in updates and updates["email"] is not None:
        updates["email"] = await _ensure_unique_user_email(db, updates["email"], exclude_user_id=user.id)

    if "role" in updates and updates["role"] is not None:
        if user.id == admin.id and updates["role"] != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя снять роль администратора с самого себя"
            )

    if new_password is not None:
        user.hashed_password = hash_password(new_password)

    for field, value in updates.items():
        setattr(user, field, value)

    await db.commit()
    await db.refresh(user)
    return user


@app.delete("/api/admin/users/{user_id}", tags=["Admin"])
async def admin_delete_user(
    user_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    if user_id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя удалить свой аккаунт из панели администратора"
        )

    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")

    deleted_id = await _delete_user_and_recalc_reviews(db, user)
    return {"status": "deleted", "id": deleted_id}


# --- 9.6. Дополнительные сценарии: предпросмотр возврата, аудит, расписания, обращения и модерация отзывов ---

@app.get("/api/bookings/{booking_id}/refund-preview", response_model=RefundPreviewResponse, tags=["Bookings"])
async def preview_booking_refund(
    booking_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Предпросмотр условий и суммы возврата перед отменой бронирования"""
    await refresh_bookings_lifecycle(db)
    res = await db.execute(
        select(Booking).options(selectinload(Booking.payments)).where(Booking.id == booking_id)
    )
    booking = res.scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    if booking.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на просмотр возврата")

    is_paid = any(p.status == PaymentStatus.PAID for p in booking.payments)

    if booking.status == BookingStatus.CANCELLED:
        return RefundPreviewResponse(
            booking_id=booking.id,
            status=booking.status,
            can_cancel=False,
            reason_if_blocked="Бронирование уже отменено",
            is_paid=is_paid,
            refund_percent=0,
            refund_amount=0,
            description="Бронирование уже отменено",
        )
    if booking.status == BookingStatus.COMPLETED or booking.end_time <= datetime.now():
        return RefundPreviewResponse(
            booking_id=booking.id,
            status=booking.status,
            can_cancel=False,
            reason_if_blocked="Нельзя отменить уже прошедшую или завершенную запись",
            is_paid=is_paid,
            refund_percent=0,
            refund_amount=0,
            description="Отмена прошедших записей недоступна",
        )
    if current_user.role != UserRole.ADMIN and booking.start_time <= datetime.now():
        return RefundPreviewResponse(
            booking_id=booking.id,
            status=booking.status,
            can_cancel=False,
            reason_if_blocked="Нельзя отменить уже начавшуюся запись",
            is_paid=is_paid,
            refund_percent=0,
            refund_amount=0,
            description="Отмена после начала аренды недоступна клиенту",
        )

    if not is_paid:
        return RefundPreviewResponse(
            booking_id=booking.id,
            status=booking.status,
            can_cancel=True,
            is_paid=False,
            refund_percent=0,
            refund_amount=0,
            description="Бронирование еще не оплачено, удержания отсутствуют",
        )

    pct, amt, desc = calculate_cancellation_refund(booking.start_time, booking.total_price)
    return RefundPreviewResponse(
        booking_id=booking.id,
        status=booking.status,
        can_cancel=True,
        is_paid=True,
        refund_percent=pct,
        refund_amount=amt,
        description=desc,
    )


@app.get("/api/admin/bookings/{booking_id}/logs", response_model=List[BookingStatusLogResponse], tags=["Admin"])
async def admin_get_booking_logs(
    booking_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """Журнал аудита переходов статусов конкретного бронирования"""
    b_res = await db.execute(select(Booking.id).where(Booking.id == booking_id))
    if not b_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Бронирование не найдено")

    res = await db.execute(
        select(BookingStatusLog)
        .where(BookingStatusLog.booking_id == booking_id)
        .order_by(BookingStatusLog.created_at.asc(), BookingStatusLog.id.asc())
    )
    return res.scalars().all()


@app.get("/api/admin/rooms/{room_id}/schedules", response_model=List[ScheduleResponse], tags=["Admin"])
async def admin_get_room_schedules(
    room_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    room = (await db.execute(select(Room).where(Room.id == room_id))).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Площадка не найдена")

    res = await db.execute(
        select(Schedule).where(Schedule.room_id == room_id).order_by(Schedule.day_of_week.asc())
    )
    return res.scalars().all()


@app.put("/api/admin/rooms/{room_id}/schedules", response_model=List[ScheduleResponse], tags=["Admin"])
async def admin_replace_room_schedules(
    room_id: int,
    items: List[ScheduleItemUpdate],
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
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

    # Проверяем, не ломает ли новое расписание уже существующие активные будущие брони
    active_bookings_res = await db.execute(
        select(Booking).where(
            Booking.room_id == room_id,
            Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
            Booking.end_time > datetime.now(),
        )
    )
    for booking in active_bookings_res.scalars().all():
        b_day = booking.start_time.date()
        sched_times = new_schedule_by_day.get(b_day.weekday())
        if not sched_times:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Нельзя сделать {b_day.strftime('%d.%m.%Y')} выходным: есть активная бронь #{booking.booking_number}",
            )
        open_dt, close_dt = _schedule_bounds(b_day, sched_times[0], sched_times[1])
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
    res = await db.execute(
        select(Schedule).where(Schedule.room_id == room_id).order_by(Schedule.day_of_week.asc())
    )
    return res.scalars().all()


@app.get("/api/admin/contact-messages", response_model=List[ContactMessageResponse], tags=["Admin"])
async def admin_list_contact_messages(
    search: Optional[str] = Query(None, description="Поиск по имени, email, теме или тексту"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    query = select(ContactMessage)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                ContactMessage.name.ilike(term),
                ContactMessage.email.ilike(term),
                ContactMessage.topic.ilike(term),
                ContactMessage.message.ilike(term),
            )
        )
    query = query.order_by(ContactMessage.created_at.desc(), ContactMessage.id.desc())
    res = await db.execute(query)
    return res.scalars().all()


@app.delete("/api/admin/contact-messages/{msg_id}", tags=["Admin"])
async def admin_delete_contact_message(
    msg_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    msg = (await db.execute(select(ContactMessage).where(ContactMessage.id == msg_id))).scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Обращение не найдено")

    await db.delete(msg)
    await db.commit()
    return {"status": "deleted", "id": msg_id}


async def _delete_review_and_recalc(db: AsyncSession, review: Review) -> dict:
    room_id = review.room_id
    review_id = review.id
    await db.delete(review)
    await db.commit()
    await recalc_room_rating(db, room_id)
    return {"status": "deleted", "id": review_id}


@app.delete("/api/reviews/{review_id}", tags=["Reviews"])
async def delete_my_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    review = (await db.execute(select(Review).where(Review.id == review_id))).scalar_one_or_none()
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Отзыв не найден")

    if review.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на удаление этого отзыва")

    return await _delete_review_and_recalc(db, review)


@app.delete("/api/admin/reviews/{review_id}", tags=["Admin"])
async def admin_delete_review(
    review_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    review = (await db.execute(select(Review).where(Review.id == review_id))).scalar_one_or_none()
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Отзыв не найден")

    return await _delete_review_and_recalc(db, review)
