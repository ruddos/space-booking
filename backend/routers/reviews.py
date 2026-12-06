from datetime import datetime
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth import get_current_user
from database import get_db
from models import Booking, BookingStatus, Favorite, Review, Room, User, UserRole
from schemas import LatestReviewResponse, ReviewCreate, ReviewResponse, RoomResponse
from services.booking_service import refresh_bookings_lifecycle
from services.room_service import recalc_room_rating

router = APIRouter(prefix="/api")


async def delete_review_and_recalc(db: AsyncSession, review: Review) -> dict:
    room_id = review.room_id
    review_id = review.id
    await db.delete(review)
    await db.commit()
    await recalc_room_rating(db, room_id)
    return {"status": "deleted", "id": review_id}


@router.post(
    "/rooms/{room_id}/reviews",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Reviews"],
)
async def create_room_review(
    room_id: int,
    review_data: ReviewCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Оставить отзыв о зале по завершенной брони"""
    await refresh_bookings_lifecycle(db)
    room = (
        await db.execute(select(Room).where(Room.id == room_id, Room.is_active == True))
    ).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    booking = (
        await db.execute(
            select(Booking).options(selectinload(Booking.payments)).where(Booking.id == review_data.booking_id)
        )
    ).scalar_one_or_none()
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

    existing_review = (
        await db.execute(select(Review).where(Review.booking_id == booking.id))
    ).scalar_one_or_none()
    if existing_review:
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
        created_at=datetime.utcnow(),
    )
    db.add(new_review)
    await db.commit()
    await db.refresh(new_review)
    await recalc_room_rating(db, room_id)
    return new_review


@router.get("/reviews/latest", response_model=List[LatestReviewResponse], tags=["Reviews"])
async def get_latest_reviews(
    limit: int = Query(3, ge=1, le=20, description="Количество последних отзывов"),
    db: AsyncSession = Depends(get_db),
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
    reviews = (await db.execute(query)).scalars().all()
    return [
        LatestReviewResponse(
            id=r.id,
            author_name=r.author_name,
            rating=r.rating,
            text=r.text,
            created_at=r.created_at,
            room_id=r.room_id,
            room_name=r.room.name if r.room else "",
        )
        for r in reviews
    ]


@router.get("/rooms/{room_id}/reviews", response_model=List[ReviewResponse], tags=["Reviews"])
async def get_room_reviews(room_id: int, db: AsyncSession = Depends(get_db)):
    """Список отзывов по залу"""
    query = select(Review).where(Review.room_id == room_id).order_by(Review.created_at.desc())
    return (await db.execute(query)).scalars().all()


@router.delete("/reviews/{review_id}", tags=["Reviews"])
async def delete_my_review(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    review = (await db.execute(select(Review).where(Review.id == review_id))).scalar_one_or_none()
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Отзыв не найден")

    if review.user_id != current_user.id and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав на удаление этого отзыва")

    return await delete_review_and_recalc(db, review)


@router.get("/favorites", response_model=List[RoomResponse], tags=["Favorites"])
async def get_favorites(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = (
        select(Room)
        .join(Favorite, Favorite.room_id == Room.id)
        .options(selectinload(Room.amenities))
        .where(Favorite.user_id == current_user.id, Room.is_active == True)
    )
    return (await db.execute(query)).scalars().all()


@router.post("/favorites/{room_id}", status_code=status.HTTP_201_CREATED, tags=["Favorites"])
async def add_to_favorites(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    room = (
        await db.execute(select(Room).where(Room.id == room_id, Room.is_active == True))
    ).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    fav_check = (
        await db.execute(select(Favorite).where(Favorite.user_id == current_user.id, Favorite.room_id == room_id))
    ).scalar_one_or_none()
    if fav_check:
        return {"status": "already_in_favorites"}

    db.add(Favorite(user_id=current_user.id, room_id=room_id))
    await db.commit()
    return {"status": "added"}


@router.delete("/favorites/{room_id}", tags=["Favorites"])
async def remove_from_favorites(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    fav = (
        await db.execute(select(Favorite).where(Favorite.user_id == current_user.id, Favorite.room_id == room_id))
    ).scalar_one_or_none()
    if fav:
        await db.delete(fav)
        await db.commit()
    return {"status": "removed"}
