import sys
from pathlib import Path
import pytest
import pytest_asyncio

# Добавляем backend в sys.path для импорта модулей
backend_dir = Path(__file__).resolve().parent.parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from database import engine, init_db

_db_initialized = False

@pytest_asyncio.fixture(autouse=True)
async def dispose_engine():
    global _db_initialized
    if not _db_initialized:
        await init_db()
        _db_initialized = True
    yield
    await engine.dispose()
