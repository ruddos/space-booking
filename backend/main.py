from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from database import engine, init_db
from routers.admin_bookings import router as admin_bookings_router
from routers.admin_catalog import router as admin_catalog_router
from routers.admin_content import router as admin_content_router
from routers.admin_rooms import router as admin_rooms_router
from routers.auth import router as auth_router
from routers.bookings import router as bookings_router
from routers.content import router as content_router
from routers.payments import router as payments_router
from routers.pricing import router as pricing_router
from routers.reviews import router as reviews_router
from routers.rooms import router as rooms_router
# Re-exported for seed.py and existing tests
from services.room_service import calculate_slots, recalc_room_rating  # noqa: F401


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="SPACE Booking API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/check-db", tags=["System"])
async def check_db():
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
        )
        tables = [row[0] for row in result.fetchall()]
        return {"status": "connected", "tables": tables}


app.include_router(auth_router)
app.include_router(rooms_router)
app.include_router(reviews_router)
app.include_router(pricing_router)
app.include_router(bookings_router)
app.include_router(payments_router)
app.include_router(content_router)
app.include_router(admin_bookings_router)
app.include_router(admin_rooms_router)
app.include_router(admin_catalog_router)
app.include_router(admin_content_router)
