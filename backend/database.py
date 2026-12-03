import os
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import text
from models import Base

# порт 5433, чтобы не конфликтовать с другими postgres на 5432
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgrespassword@127.0.0.1:5433/space_db",
)

engine = create_async_engine(DATABASE_URL, echo=True)
async_session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

async def init_db():
    async with engine.connect() as conn:
        autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        type_exists = await autocommit_conn.execute(
            text("SELECT 1 FROM pg_type WHERE typname = 'bookingstatus'")
        )
        if type_exists.scalar():
            await autocommit_conn.execute(
                text("ALTER TYPE bookingstatus ADD VALUE IF NOT EXISTS 'COMPLETED'")
            )

    async with engine.begin() as conn:
        # Создаем все новые таблицы (включая favorites и reviews)
        await conn.run_sync(Base.metadata.create_all)

        # Безопасная миграция колонок для существующих таблиц
        migrations = [
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS category VARCHAR(50) DEFAULT 'Фотостудия';",
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS metro VARCHAR(100) DEFAULT 'Ленинский р-н';",
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS address VARCHAR(200) DEFAULT 'Ростов-на-Дону, ул. Большая Садовая, 47';",
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS area INTEGER DEFAULT 80;",
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS rating FLOAT DEFAULT 0.0;",
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS reviews_count INTEGER DEFAULT 0;",
            "ALTER TABLE rooms ADD COLUMN IF NOT EXISTS studio_id INTEGER;",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS promo_code_id INTEGER;",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS discount_amount INTEGER DEFAULT 0;",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS booking_number VARCHAR(20);",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS additional_services TEXT;",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS comment TEXT;",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS contact_name VARCHAR(100);",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS contact_phone VARCHAR(20);",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancellation_reason VARCHAR(500);",
            "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMP;",
            "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id) ON DELETE SET NULL;",
            "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS booking_id INTEGER REFERENCES bookings(id) ON DELETE CASCADE;",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_reviews_booking_id ON reviews (booking_id) WHERE booking_id IS NOT NULL;"
        ]
        for mig in migrations:
            await conn.execute(text(mig))

async def get_db():
    async with async_session_maker() as session:
        yield session
