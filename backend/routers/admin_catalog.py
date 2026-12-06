from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_current_admin
from database import get_db
from models import Booking, BookingService, PromoCode, Service, ServiceCategory, User
from schemas import (
    PromoCodeCreate,
    PromoCodeResponse,
    PromoCodeUpdate,
    ServiceCreate,
    ServiceResponse,
    ServiceUpdate,
)

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/services", response_model=List[ServiceResponse])
async def admin_list_services(
    category: Optional[ServiceCategory] = Query(None, description="Фильтр по категории услуги"),
    search: Optional[str] = Query(None, description="Поиск по названию или описанию"),
    is_active: Optional[bool] = Query(None, description="Фильтр активности"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(Service)
    if category is not None:
        query = query.where(Service.category == category)
    if is_active is not None:
        query = query.where(Service.is_active == is_active)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(Service.name.ilike(term), Service.description.ilike(term)))
    return (await db.execute(query.order_by(Service.id.asc()))).scalars().all()


@router.post("/services", response_model=ServiceResponse, status_code=status.HTTP_201_CREATED)
async def admin_create_service(
    service_data: ServiceCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    new_service = Service(**service_data.model_dump())
    db.add(new_service)
    await db.commit()
    await db.refresh(new_service)
    return new_service


@router.patch("/services/{service_id}", response_model=ServiceResponse)
async def admin_update_service(
    service_id: int,
    service_data: ServiceUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    svc = (await db.execute(select(Service).where(Service.id == service_id))).scalar_one_or_none()
    if not svc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Услуга не найдена")

    for field, value in service_data.model_dump(exclude_unset=True).items():
        setattr(svc, field, value)

    await db.commit()
    await db.refresh(svc)
    return svc


@router.delete("/services/{service_id}")
async def admin_delete_service(
    service_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    svc = (await db.execute(select(Service).where(Service.id == service_id))).scalar_one_or_none()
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


@router.get("/promo-codes", response_model=List[PromoCodeResponse])
async def admin_list_promo_codes(
    search: Optional[str] = Query(None, description="Поиск по коду промокода"),
    is_active: Optional[bool] = Query(None, description="Фильтр активности"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    query = select(PromoCode)
    if is_active is not None:
        query = query.where(PromoCode.is_active == is_active)
    if search and search.strip():
        query = query.where(PromoCode.code.ilike(f"%{search.strip()}%"))
    return (await db.execute(query.order_by(PromoCode.id.desc()))).scalars().all()


@router.post("/promo-codes", response_model=PromoCodeResponse, status_code=status.HTTP_201_CREATED)
async def admin_create_promo_code(
    promo_data: PromoCodeCreate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    normalized_code = promo_data.code.strip().upper()
    if (await db.execute(select(PromoCode).where(PromoCode.code == normalized_code))).scalar_one_or_none():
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


@router.patch("/promo-codes/{promo_id}", response_model=PromoCodeResponse)
async def admin_update_promo_code(
    promo_id: int,
    promo_data: PromoCodeUpdate,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    promo = (await db.execute(select(PromoCode).where(PromoCode.id == promo_id))).scalar_one_or_none()
    if not promo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Промокод не найден")

    updates = promo_data.model_dump(exclude_unset=True)
    if "code" in updates and updates["code"] is not None:
        normalized_code = updates["code"].strip().upper()
        dup = (
            await db.execute(select(PromoCode).where(PromoCode.code == normalized_code, PromoCode.id != promo_id))
        ).scalar_one_or_none()
        if dup:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Промокод с таким кодом уже существует")
        updates["code"] = normalized_code

    for field, value in updates.items():
        setattr(promo, field, value)

    await db.commit()
    await db.refresh(promo)
    return promo


@router.delete("/promo-codes/{promo_id}")
async def admin_delete_promo_code(
    promo_id: int,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    promo = (await db.execute(select(PromoCode).where(PromoCode.id == promo_id))).scalar_one_or_none()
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
