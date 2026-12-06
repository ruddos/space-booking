from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_current_admin, hash_password
from database import get_db
from models import BlogPost, ContactMessage, Review, User, UserRole
from routers.auth import delete_user_and_recalc_reviews, ensure_unique_user_email
from routers.reviews import delete_review_and_recalc
from schemas import (
    AdminUserCreate,
    AdminUserUpdate,
    BlogPostCreate,
    BlogPostResponse,
    BlogPostUpdate,
    ContactMessageResponse,
    UserResponse,
)

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/blog/posts", response_model=List[BlogPostResponse])
async def admin_list_blog_posts(
    category: Optional[str] = Query(None, description="Фильтр по категории"),
    search: Optional[str] = Query(None, description="Поиск по заголовку или описанию"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(BlogPost)
    if category and category != "Все":
        query = query.where(BlogPost.category.ilike(f"%{category}%"))
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(BlogPost.title.ilike(term), BlogPost.description.ilike(term)))
    return (await db.execute(query.order_by(BlogPost.created_at.desc()))).scalars().all()


@router.post("/blog/posts", response_model=BlogPostResponse, status_code=status.HTTP_201_CREATED)
async def admin_create_blog_post(
    post_data: BlogPostCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    post = BlogPost(**post_data.model_dump())
    db.add(post)
    await db.commit()
    await db.refresh(post)
    return post


@router.patch("/blog/posts/{post_id}", response_model=BlogPostResponse)
async def admin_update_blog_post(
    post_id: int,
    post_data: BlogPostUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(BlogPost).where(BlogPost.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    for field, value in post_data.model_dump(exclude_unset=True).items():
        setattr(post, field, value)

    await db.commit()
    await db.refresh(post)
    return post


@router.delete("/blog/posts/{post_id}")
async def admin_delete_blog_post(
    post_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(BlogPost).where(BlogPost.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    await db.delete(post)
    await db.commit()
    return {"status": "deleted", "id": post_id}


@router.get("/users", response_model=List[UserResponse])
async def admin_list_users(
    search: Optional[str] = Query(None, description="Поиск по имени, email или телефону"),
    role: Optional[UserRole] = Query(None, description="Фильтр по роли: client, admin"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(User)
    if role is not None:
        query = query.where(User.role == role)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(User.full_name.ilike(term), User.email.ilike(term), User.phone.ilike(term))
        )
    return (await db.execute(query.order_by(User.id.asc()))).scalars().all()


@router.get("/users/{user_id}", response_model=UserResponse)
async def admin_get_user(
    user_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
    return user


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def admin_create_user(
    user_data: AdminUserCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    normalized_email = await ensure_unique_user_email(db, user_data.email)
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


@router.patch("/users/{user_id}", response_model=UserResponse)
async def admin_update_user(
    user_id: int,
    user_data: AdminUserUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")

    updates = user_data.model_dump(exclude_unset=True)
    new_password = updates.pop("password", None)

    if "email" in updates and updates["email"] is not None:
        updates["email"] = await ensure_unique_user_email(db, updates["email"], exclude_user_id=user.id)

    if "role" in updates and updates["role"] is not None:
        if user.id == admin.id and updates["role"] != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя снять роль администратора с самого себя",
            )

    if new_password is not None:
        user.hashed_password = hash_password(new_password)

    for field, value in updates.items():
        setattr(user, field, value)

    await db.commit()
    await db.refresh(user)
    return user


@router.delete("/users/{user_id}")
async def admin_delete_user(
    user_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    if user_id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Нельзя удалить свой аккаунт из панели администратора",
        )

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")

    deleted_id = await delete_user_and_recalc_reviews(db, user)
    return {"status": "deleted", "id": deleted_id}


@router.get("/contact-messages", response_model=List[ContactMessageResponse])
async def admin_list_contact_messages(
    search: Optional[str] = Query(None, description="Поиск по имени, email, теме или тексту"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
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
    return (await db.execute(query.order_by(ContactMessage.created_at.desc(), ContactMessage.id.desc()))).scalars().all()


@router.delete("/contact-messages/{msg_id}")
async def admin_delete_contact_message(
    msg_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    msg = (await db.execute(select(ContactMessage).where(ContactMessage.id == msg_id))).scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Обращение не найдено")

    await db.delete(msg)
    await db.commit()
    return {"status": "deleted", "id": msg_id}


@router.delete("/reviews/{review_id}")
async def admin_delete_review(
    review_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    review = (await db.execute(select(Review).where(Review.id == review_id))).scalar_one_or_none()
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Отзыв не найден")

    return await delete_review_and_recalc(db, review)
