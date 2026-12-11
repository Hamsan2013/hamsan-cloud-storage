from functools import lru_cache
from typing import Literal
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str = Field(..., alias="BOT_TOKEN")
    bot_username: str = Field(..., alias="BOT_USERNAME")
    admin_ids_raw: str = Field(..., alias="ADMIN_IDS")
    storage_channel_id: int = Field(..., alias="STORAGE_CHANNEL_ID")
    subscription_channel_id: int = Field(..., alias="SUBSCRIPTION_CHANNEL_ID")
    subscription_invite_link: str = Field(..., alias="SUBSCRIPTION_INVITE_LINK")
    database_url: str = Field(
        default="sqlite+aiosqlite:///./hamsan_cloud.db",
        alias="DATABASE_URL",
    )

    default_access_policy: Literal["subscription_only", "subscription_and_approval"] = Field(
        default="subscription_only",
        alias="DEFAULT_ACCESS_POLICY",
    )
    items_per_page: int = Field(default=10, ge=3, le=25, alias="ITEMS_PER_PAGE")
    rate_limit_requests: int = Field(default=25, ge=5, le=200, alias="RATE_LIMIT_REQUESTS")
    rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600, alias="RATE_LIMIT_WINDOW_SECONDS")
    protect_content: bool = Field(default=True, alias="PROTECT_CONTENT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @field_validator("bot_username")
    @classmethod
    def clean_bot_username(cls, v: str) -> str:
        return v.strip().lstrip("@")

    @property
    def admin_ids(self) -> list[int]:
        ids: list[int] = []
        for part in self.admin_ids_raw.split(","):
            cleaned = part.strip()
            if cleaned:
                ids.append(int(cleaned))
        return ids

    @property
    def async_database_url(self) -> str:
        """Normalize Render postgres:// or postgresql:// URLs to SQLAlchemy asyncpg."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+asyncpg://", 1)
        if url.startswith("postgresql://") and "+asyncpg" not in url:
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return url

    @property
    def sync_database_url(self) -> str:
        """Provide synchronous URL for Alembic offline/online migrations."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+psycopg2://", 1)
        if url.startswith("postgresql+asyncpg://"):
            return url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+psycopg2://", 1)
        if url.startswith("sqlite+aiosqlite://"):
            return url.replace("sqlite+aiosqlite://", "sqlite://", 1)
        return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
      
