from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import PromoCode, Room, Service, ServiceCategory
from schemas import (
    PriceCalculationRequest,
    PriceCalculationResponse,
    PromoValidateRequest,
    PromoValidateResponse,
    ServiceResponse,
)
from services.booking_helpers import (
    normalize_and_validate_interval,
    resolve_active_services,
    resolve_valid_promo,
)
from services.pricing_service import calculate_pricing_breakdown

router = APIRouter(prefix="/api")


@router.get("/services", response_model=List[ServiceResponse], tags=["Services"])
async def get_services(
    category: Optional[ServiceCategory] = Query(None, description="Фильтр по категории услуги"),
    search: Optional[str] = Query(None, description="Поиск по названию или описанию услуги"),
    is_per_hour: Optional[bool] = Query(None, description="Почасовая оплата"),
    db: AsyncSession = Depends(get_db),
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
    return (await db.execute(query)).scalars().all()


@router.post("/promo/validate", response_model=PromoValidateResponse, tags=["Promo"])
async def validate_promo_code(promo_req: PromoValidateRequest, db: AsyncSession = Depends(get_db)):
    """Проверка промокода и расчет скидки"""
    promo = (
        await db.execute(
            select(PromoCode).where(
                PromoCode.code == promo_req.code.strip().upper(),
                PromoCode.is_active == True,
            )
        )
    ).scalar_one_or_none()
    if not promo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Промокод не найден или срок его действия истек",
        )
    if promo.current_uses >= promo.max_uses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Лимит использований данного промокода исчерпан",
        )

    calculated_discount = int(promo_req.total_amount * (promo.discount_percent / 100.0))
    discount_amount = (
        promo.max_discount if (promo.max_discount and calculated_discount > promo.max_discount) else calculated_discount
    )
    final_total = max(0, promo_req.total_amount - discount_amount)
    return PromoValidateResponse(
        valid=True,
        code=promo.code,
        discount_percent=promo.discount_percent,
        discount_amount=discount_amount,
        final_total=final_total,
        message=f"Промокод применен! Скидка {promo.discount_percent}% (-{discount_amount} ₽)",
    )


@router.post("/pricing/calculate", response_model=PriceCalculationResponse, tags=["Bookings"])
async def calculate_price(req: PriceCalculationRequest, db: AsyncSession = Depends(get_db)):
    """Калькулятор стоимости бронирования: выходные, скидка от 4 часов, услуги и промокод"""
    start_time, end_time = normalize_and_validate_interval(req.start_time, req.end_time)

    room = (
        await db.execute(select(Room).where(Room.id == req.room_id, Room.is_active == True))
    ).scalar_one_or_none()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Зал не найден")

    services_with_qty = await resolve_active_services(db, req.service_ids)
    promo = await resolve_valid_promo(db, req.promo_code)

    breakdown = calculate_pricing_breakdown(
        price_per_hour=room.price_per_hour,
        start_time=start_time,
        end_time=end_time,
        services=services_with_qty,
        promo_code=promo,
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
        final_total=breakdown["final_total"],
    )
