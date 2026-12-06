from datetime import timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from auth import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from database import get_db
from models import Booking, Review, User, UserRole
from schemas import TokenResponse, UserCreate, UserLogin, UserProfileUpdate, UserResponse
from services.room_service import recalc_room_rating

router = APIRouter(prefix="/api/auth", tags=["Auth"])


async def ensure_unique_user_email(db: AsyncSession, email: str, exclude_user_id: Optional[int] = None) -> str:
    normalized = email.strip().lower()
    query = select(User).where(func.lower(User.email) == normalized)
    if exclude_user_id is not None:
        query = query.where(User.id != exclude_user_id)
    if (await db.execute(query)).scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Пользователь с таким email уже зарегистрирован",
        )
    return normalized


async def delete_user_and_recalc_reviews(db: AsyncSession, user: User) -> int:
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


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(user_data: UserCreate, db: AsyncSession = Depends(get_db)):
    normalized_email = user_data.email.strip().lower()
    existing_user = (
        await db.execute(select(User).where(func.lower(User.email) == normalized_email))
    ).scalar_one_or_none()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Пользователь с таким email уже зарегистрирован",
        )

    new_user = User(
        email=normalized_email,
        hashed_password=hash_password(user_data.password),
        full_name=user_data.full_name.strip(),
        phone=user_data.phone,
        role=UserRole.CLIENT,
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    token = create_access_token(
        data={"sub": str(new_user.id), "email": new_user.email, "role": new_user.role.value}
    )
    return TokenResponse(access_token=token, token_type="bearer", user=new_user)


@router.post("/login", response_model=TokenResponse)
async def login(login_data: UserLogin, db: AsyncSession = Depends(get_db)):
    normalized_email = login_data.email.strip().lower()
    user = (
        await db.execute(select(User).where(func.lower(User.email) == normalized_email))
    ).scalar_one_or_none()

    if not user or not verify_password(login_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Неверный email или пароль",
            headers={"WWW-Authenticate": "Bearer"},
        )

    expires_delta = timedelta(days=30) if login_data.remember else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(
        data={"sub": str(user.id), "email": user.email, "role": user.role.value},
        expires_delta=expires_delta,
    )
    return TokenResponse(access_token=token, token_type="bearer", user=user)


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@router.patch("/me", response_model=UserResponse)
async def update_me(
    profile_data: UserProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Самостоятельное редактирование профиля пользователем без обращения в поддержку"""
    updates = profile_data.model_dump(exclude_unset=True)
    new_password = updates.pop("password", None)
    current_password = updates.pop("current_password", None)

    if "email" in updates and updates["email"] is not None:
        updates["email"] = await ensure_unique_user_email(db, updates["email"], exclude_user_id=current_user.id)

    if new_password is not None:
        if current_password is not None and not verify_password(current_password, current_user.hashed_password):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неверный текущий пароль")
        current_user.hashed_password = hash_password(new_password)

    for field, value in updates.items():
        setattr(current_user, field, value)

    await db.commit()
    await db.refresh(current_user)
    return current_user


@router.delete("/me")
async def delete_me(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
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
                detail="Нельзя удалить единственного администратора",
            )

    deleted_id = await delete_user_and_recalc_reviews(db, current_user)
    return {"status": "deleted", "id": deleted_id}
