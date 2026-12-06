from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_current_user
from database import get_db
from models import BlogPost, ContactMessage, Notification, User
from schemas import (
    BlogPostResponse,
    ContactMessageCreate,
    NewsletterSubscribe,
    NotificationResponse,
)

router = APIRouter(prefix="/api")


@router.get("/blog/posts", response_model=List[BlogPostResponse], tags=["Blog"])
async def get_blog_posts(
    category: Optional[str] = Query(None, description="Категория: Гайды, Свет, Мероприятия, Владельцам"),
    search: Optional[str] = Query(None, description="Поиск по заголовку или описанию"),
    db: AsyncSession = Depends(get_db),
):
    query = select(BlogPost).order_by(BlogPost.is_featured.desc(), BlogPost.created_at.desc())
    if category and category != "Все":
        query = query.where(BlogPost.category.ilike(f"%{category}%"))
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(BlogPost.title.ilike(term), BlogPost.description.ilike(term)))
    return (await db.execute(query)).scalars().all()


@router.post("/contact", status_code=status.HTTP_201_CREATED, tags=["Feedback"])
async def submit_contact_form(contact_data: ContactMessageCreate, db: AsyncSession = Depends(get_db)):
    db.add(ContactMessage(
        name=contact_data.name,
        email=contact_data.email,
        topic=contact_data.topic,
        message=contact_data.message,
    ))
    await db.commit()
    return {"status": "sent", "message": "Спасибо за ваше сообщение! Мы ответим в ближайшее время."}


@router.post("/newsletter/subscribe", status_code=status.HTTP_200_OK, tags=["Feedback"])
async def subscribe_newsletter(data: NewsletterSubscribe):
    return {"status": "subscribed", "message": f"Email {data.email} успешно подписан на рассылку новых площадок!"}


@router.get("/notifications", response_model=List[NotificationResponse], tags=["Notifications"])
async def get_my_notifications(
    is_read: Optional[bool] = Query(None, description="Фильтр по прочитанности"),
    notif_type: Optional[str] = Query(None, alias="type", description="Тип уведомления"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Получение списка персональных уведомлений пользователя"""
    query = select(Notification).where(Notification.user_id == current_user.id)
    if is_read is not None:
        query = query.where(Notification.is_read == is_read)
    if notif_type and notif_type.strip():
        query = query.where(Notification.type == notif_type.strip())
    query = query.order_by(Notification.created_at.desc())
    return (await db.execute(query)).scalars().all()


@router.patch("/notifications/{notification_id}/read", tags=["Notifications"])
async def mark_notification_read(
    notification_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Пометить уведомление как прочитанное"""
    notif = (
        await db.execute(
            select(Notification).where(
                Notification.id == notification_id,
                Notification.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if not notif:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Уведомление не найдено")

    notif.is_read = True
    await db.commit()
    return {"success": True, "notification_id": notification_id}


@router.post("/notifications/read-all", tags=["Notifications"])
async def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Пометить все уведомления как прочитанные"""
    notifs = (
        await db.execute(
            select(Notification).where(
                Notification.user_id == current_user.id,
                Notification.is_read == False,
            )
        )
    ).scalars().all()
    for n in notifs:
        n.is_read = True
    await db.commit()
    return {"success": True, "count": len(notifs)}
