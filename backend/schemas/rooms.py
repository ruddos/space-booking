from datetime import datetime, time
from typing import Optional, List
from pydantic import BaseModel, ConfigDict, Field, field_validator
from schemas.common import _strip_text


class AmenityBase(BaseModel):
    name: str


class AmenityCreate(AmenityBase):
    pass


class AmenityResponse(AmenityBase):
    id: int
    model_config = ConfigDict(from_attributes=True)


class ScheduleBase(BaseModel):
    day_of_week: int
    open_time: time
    close_time: time


class ScheduleResponse(ScheduleBase):
    id: int
    room_id: int
    model_config = ConfigDict(from_attributes=True)


class ScheduleItemUpdate(BaseModel):
    day_of_week: int = Field(..., ge=0, le=6)
    open_time: time
    close_time: time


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


class SlotResponse(BaseModel):
    time: str
    is_available: bool


class AvailableSlotsResponse(BaseModel):
    room_id: int
    date: str
    open_time: str
    close_time: str
    slots: List[SlotResponse]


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


class FavoriteResponse(BaseModel):
    id: int
    room_id: int
    room: Optional[RoomResponse] = None
    model_config = ConfigDict(from_attributes=True)
