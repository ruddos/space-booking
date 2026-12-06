from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from schemas.common import _strip_text


class NotificationResponse(BaseModel):
    id: int
    title: str
    message: str
    type: str
    is_read: bool
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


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


class ContactMessageCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: EmailStr
    topic: str = Field("Вопрос по бронированию", min_length=2, max_length=100)
    message: str = Field(..., min_length=5, max_length=2000)

    @field_validator("name", "topic", "message", mode="before")
    @classmethod
    def strip_contact_fields(cls, v: Optional[str]) -> Optional[str]:
        return _strip_text(v)


class ContactMessageResponse(BaseModel):
    id: int
    name: str
    email: str
    topic: str
    message: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class NewsletterSubscribe(BaseModel):
    email: EmailStr
