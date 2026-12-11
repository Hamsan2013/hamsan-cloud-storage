import os
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Provide deterministic environment variables before importing config
os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")
os.environ.setdefault("BOT_USERNAME", "HamsanCloudTestBot")
os.environ.setdefault("ADMIN_IDS", "1001,1002")
os.environ.setdefault("STORAGE_CHANNEL_ID", "-1001234567890")
os.environ.setdefault("SUBSCRIPTION_CHANNEL_ID", "-1001987654321")
os.environ.setdefault("SUBSCRIPTION_INVITE_LINK", "https://t.me/+TestInviteHash")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from database import Base  # noqa: E402
from services.access_service import AccessService  # noqa: E402
from services.file_service import FileService  # noqa: E402


@pytest_asyncio.fixture
async def db_session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        await AccessService().seed_root_admins(session)
        await FileService().seed_categories(session)
        await session.commit()
        yield session

    await engine.dispose()
  
