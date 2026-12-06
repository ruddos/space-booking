from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, ConfigDict, Field, field_validator
from models import BookingStatus, ServiceCategory
from schemas.common import _strip_text, _validate_optional_phone
from schemas.rooms import RoomResponse


class PaymentResponse(BaseModel):
    id: int
    payment_number: str
    booking_id: int
    amount: int
    status: str
    payment_method: str
    transaction_id: Optional[str] = None
    paid_at: Optional[datetime] = None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class BookingCreate(BaseModel):
    room_id: int
    start_time: datetime
    end_time: datetime
    additional_services: List[str] = []
    service_ids: List[int] = []
    promo_code: Optional[str] = Field(None, max_length=50)
    comment: Optional[str] = Field(None, max_length=1000)
    contact_name: Optional[str] = Field(None, min_length=2, max_length=100)
    contact_phone: Optional[str] = Field(None, max_length=20)

    @field_validator("contact_name", "comment", mode="before")
    @classmethod
    def strip_text_fields(cls, v: Optional[str]) -> Optional[str]:
        cleaned = _strip_text(v)
        return None if cleaned == "" else cleaned

    @field_validator("contact_phone")
    @classmethod
    def check_contact_phone(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_phone(v)


class BookingResponse(BaseModel):
    id: int
    booking_number: Optional[str] = None
    user_id: int
    room_id: int
    promo_code_id: Optional[int] = None
    start_time: datetime
    end_time: datetime
    status: BookingStatus
    total_price: int
    discount_amount: int = 0
    additional_services: Optional[str] = None
    comment: Optional[str] = None
    contact_name: Optional[str] = None
    contact_phone: Optional[str] = None
    cancellation_reason: Optional[str] = None
    cancelled_at: Optional[datetime] = None
    created_at: datetime
    room: Optional[RoomResponse] = None
    has_review: bool = False
    is_paid: bool = False
    payment: Optional[PaymentResponse] = None

    model_config = ConfigDict(from_attributes=True)


class BookingCancelRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500, description="Причина отмены бронирования")


class BookingStatusUpdate(BaseModel):
    status: BookingStatus
    cancellation_reason: Optional[str] = Field(None, max_length=500, description="Причина отмены (обязательна при status=cancelled)")


class ServiceResponse(BaseModel):
    id: int
    name: str
    category: str
    price: int
    is_per_hour: bool
    description: Optional[str] = None
    is_active: bool
    model_config = ConfigDict(from_attributes=True)


class ServiceCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    category: ServiceCategory = ServiceCategory.EQUIPMENT
    price: int = Field(..., ge=0)
    is_per_hour: bool = False
    description: Optional[str] = Field(None, max_length=255)
    is_active: bool = True


class ServiceUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=100)
    category: Optional[ServiceCategory] = None
    price: Optional[int] = Field(None, ge=0)
    is_per_hour: Optional[bool] = None
    description: Optional[str] = Field(None, max_length=255)
    is_active: Optional[bool] = None


class PromoCodeCreate(BaseModel):
    code: str = Field(..., min_length=2, max_length=50)
    discount_percent: int = Field(..., ge=1, le=100)
    max_discount: Optional[int] = Field(None, ge=0)
    max_uses: int = Field(100, ge=1)
    is_active: bool = True


class PromoCodeUpdate(BaseModel):
    code: Optional[str] = Field(None, min_length=2, max_length=50)
    discount_percent: Optional[int] = Field(None, ge=1, le=100)
    max_discount: Optional[int] = Field(None, ge=0)
    max_uses: Optional[int] = Field(None, ge=1)
    is_active: Optional[bool] = None


class PromoCodeResponse(BaseModel):
    id: int
    code: str
    discount_percent: int
    max_discount: Optional[int] = None
    max_uses: int
    current_uses: int
    is_active: bool
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class PromoValidateRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=50)
    total_amount: int = Field(..., ge=0)


class PromoValidateResponse(BaseModel):
    valid: bool
    code: str
    discount_percent: int
    discount_amount: int
    final_total: int
    message: str


class PriceCalculationRequest(BaseModel):
    room_id: int
    start_time: datetime
    end_time: datetime
    service_ids: List[int] = []
    promo_code: Optional[str] = None


class PriceCalculationResponse(BaseModel):
    duration_hours: int
    base_price_per_hour: int
    effective_hourly_rate: int
    is_weekend: bool
    duration_discount_percent: int
    duration_discount_amount: int
    hall_subtotal: int
    services_subtotal: int
    promo_discount_amount: int
    final_total: int


class BookingStatusLogResponse(BaseModel):
    id: int
    booking_id: int
    old_status: Optional[str] = None
    new_status: str
    comment: Optional[str] = None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class RefundPreviewResponse(BaseModel):
    booking_id: int
    status: BookingStatus
    can_cancel: bool
    reason_if_blocked: Optional[str] = None
    is_paid: bool
    refund_percent: int
    refund_amount: int
    description: str


class AdminStatsResponse(BaseModel):
    total_bookings: int
    active_bookings: int
    pending_bookings: int
    confirmed_bookings: int
    completed_bookings: int
    cancelled_bookings: int
    today_bookings: int
    revenue: int
    revenue_rule: str = "Выручка рассчитывается только по завершённым записям (status=completed)"
