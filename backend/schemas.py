import re
from datetime import datetime, time
from typing import Optional, List
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from models import UserRole, BookingStatus, ServiceCategory


def _strip_text(v: Optional[str]) -> Optional[str]:
    return v.strip() if isinstance(v, str) else v


def _validate_optional_phone(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    cleaned = v.strip()
    if not cleaned:
        return None
    digits = re.sub(r"\D", "", cleaned)
    if not re.fullmatch(r"\+?[\d\s\-\(\)]{7,20}", cleaned) or not (7 <= len(digits) <= 15):
        raise ValueError("Некорректный формат номера телефона (ожидается от 7 до 15 цифр)")
    return cleaned

# --- Amenity Schemas ---
class AmenityBase(BaseModel):
    name: str

class AmenityCreate(AmenityBase):
    pass

class AmenityResponse(AmenityBase):
    id: int
    model_config = ConfigDict(from_attributes=True)

# --- Schedule Schemas ---
class ScheduleBase(BaseModel):
    day_of_week: int
    open_time: time
    close_time: time

class ScheduleResponse(ScheduleBase):
    id: int
    room_id: int
    model_config = ConfigDict(from_attributes=True)

# --- Review Schemas ---
class ReviewCreate(BaseModel):
    booking_id: int
    rating: int = Field(..., ge=1, le=5, description="Оценка от 1 до 5")
    text: str = Field(..., min_length=10, max_length=2000, description="Текст отзыва от 10 до 2000 символов")

    @field_validator("text", mode="before")
    @classmethod
    def strip_text(cls, v: Optional[str]) -> Optional[str]:
        return _strip_text(v)

class ReviewResponse(BaseModel):
    id: int
    room_id: int
    user_id: Optional[int] = None
    booking_id: Optional[int] = None
    author_name: str
    rating: int
    text: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

class LatestReviewResponse(BaseModel):
    id: int
    author_name: str
    rating: int
    text: str
    created_at: datetime
    room_id: int
    room_name: str
    model_config = ConfigDict(from_attributes=True)

# --- Slot Schemas ---
class SlotResponse(BaseModel):
    time: str
    is_available: bool

class AvailableSlotsResponse(BaseModel):
    room_id: int
    date: str
    open_time: str
    close_time: str
    slots: List[SlotResponse]

# --- Room Schemas ---
class RoomBase(BaseModel):
    name: str
    category: Optional[str] = "Фотостудия"
    description: Optional[str] = None
    price_per_hour: int
    capacity: int
    area: Optional[int] = 80
    metro: Optional[str] = "Ленинский р-н"
    address: Optional[str] = "Ростов-на-Дону, ул. Большая Садовая, 47"
    rating: Optional[float] = 0.0
    reviews_count: Optional[int] = 0
    image_url: Optional[str] = None

class RoomCreate(RoomBase):
    amenities: List[str] = []
    studio_id: Optional[int] = None
    is_active: bool = True

class RoomUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    category: Optional[str] = None
    description: Optional[str] = None
    price_per_hour: Optional[int] = Field(None, gt=0)
    capacity: Optional[int] = Field(None, gt=0)
    area: Optional[int] = Field(None, gt=0)
    metro: Optional[str] = None
    address: Optional[str] = None
    image_url: Optional[str] = None
    studio_id: Optional[int] = None
    is_active: Optional[bool] = None
    amenities: Optional[List[str]] = None

class RoomResponse(RoomBase):
    id: int
    is_active: bool
    amenities: List[AmenityResponse] = []
    today_available_slots: List[str] = []
    
    model_config = ConfigDict(from_attributes=True)

class RoomDetailResponse(RoomResponse):
    schedules: List[ScheduleResponse] = []
    reviews: List[ReviewResponse] = []

# --- Booking Schemas ---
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

# --- Service & Promo & Payment Schemas ---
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

class NotificationResponse(BaseModel):
    id: int
    title: str
    message: str
    type: str
    is_read: bool
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

# --- Favorite Schemas ---
class FavoriteResponse(BaseModel):
    id: int
    room_id: int
    room: Optional[RoomResponse] = None
    model_config = ConfigDict(from_attributes=True)

# --- Blog Schemas (Экран 08) ---
class BlogPostResponse(BaseModel):
    id: int
    title: str
    category: str
    read_time: str
    description: str
    image_url: Optional[str] = None
    is_featured: bool
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

class BlogPostCreate(BaseModel):
    title: str = Field(..., min_length=3, max_length=255)
    category: str = Field(..., min_length=2, max_length=50)
    read_time: str = "5 мин"
    description: str = Field(..., min_length=5)
    image_url: Optional[str] = None
    is_featured: bool = False

class BlogPostUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=3, max_length=255)
    category: Optional[str] = Field(None, min_length=2, max_length=50)
    read_time: Optional[str] = None
    description: Optional[str] = Field(None, min_length=5)
    image_url: Optional[str] = None
    is_featured: Optional[bool] = None

# --- Contact & Newsletter Schemas (Экран 08 & 09) ---
class ContactMessageCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: EmailStr
    topic: str = Field("Вопрос по бронированию", min_length=2, max_length=100)
    message: str = Field(..., min_length=5, max_length=2000)

    @field_validator("name", "topic", "message", mode="before")
    @classmethod
    def strip_contact_fields(cls, v: Optional[str]) -> Optional[str]:
        return _strip_text(v)

class NewsletterSubscribe(BaseModel):
    email: EmailStr

# --- User & Auth Schemas ---
class UserBase(BaseModel):
    email: EmailStr
    full_name: str = Field(..., min_length=2, max_length=100)
    phone: Optional[str] = Field(None, max_length=20)

    @field_validator("full_name", mode="before")
    @classmethod
    def strip_full_name(cls, v: Optional[str]) -> Optional[str]:
        return _strip_text(v)

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_phone(v)

class UserCreate(UserBase):
    password: str = Field(..., min_length=6, max_length=128)

class UserLogin(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)
    remember: bool = False

class UserResponse(BaseModel):
    id: int
    email: EmailStr
    full_name: str
    phone: Optional[str] = None
    role: UserRole
    created_at: datetime
    
    model_config = ConfigDict(from_attributes=True)

class UserProfileUpdate(BaseModel):
    full_name: Optional[str] = Field(None, min_length=2, max_length=100)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=20)
    password: Optional[str] = Field(None, min_length=6, max_length=128)
    current_password: Optional[str] = None

    @field_validator("full_name", mode="before")
    @classmethod
    def strip_full_name(cls, v: Optional[str]) -> Optional[str]:
        return _strip_text(v)

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_phone(v)

class AdminUserCreate(UserBase):
    password: str = Field(..., min_length=6, max_length=128)
    role: UserRole = UserRole.CLIENT

class AdminUserUpdate(BaseModel):
    full_name: Optional[str] = Field(None, min_length=2, max_length=100)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=20)
    role: Optional[UserRole] = None
    password: Optional[str] = Field(None, min_length=6, max_length=128)

    @field_validator("full_name", mode="before")
    @classmethod
    def strip_full_name(cls, v: Optional[str]) -> Optional[str]:
        return _strip_text(v)

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_phone(v)

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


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


class RefundPreviewResponse(BaseModel):
    booking_id: int
    status: BookingStatus
    can_cancel: bool
    reason_if_blocked: Optional[str] = None
    is_paid: bool
    refund_percent: int
    refund_amount: int
    description: str


class ScheduleItemUpdate(BaseModel):
    day_of_week: int = Field(..., ge=0, le=6)
    open_time: time
    close_time: time


class ContactMessageResponse(BaseModel):
    id: int
    name: str
    email: str
    topic: str
    message: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)
