"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized, validated runtime configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Tomato Food Delivery API"
    APP_ENV: str = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    DB_POOL_SIZE: int = Field(default=20, ge=1, le=200)
    DB_MAX_OVERFLOW: int = Field(default=20, ge=0, le=200)
    DB_POOL_TIMEOUT: int = Field(default=30, ge=1)
    DB_ECHO: bool = False

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_MAX_CONNECTIONS: int = Field(default=50, ge=5, le=500)

    # Security & JWT
    JWT_SECRET_KEY: str = "change-me-in-production-super-secret-tomato-key-2026"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=1440, ge=5)

    # Payment Webhook
    WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    WEBHOOK_TOLERANCE_SECONDS: int = Field(default=300, ge=10)

    # Evaluation Hooks
    EVAL_MODE: bool = False

    # Rider Tracking & Dispatch Engine
    RIDER_OFFLINE_SECONDS: int = Field(default=60, ge=5)
    OFFER_EXPIRY_SECONDS: int = Field(default=30, ge=1)
    DISPATCH_SEARCH_RADIUS_KM: float = Field(default=10.0, gt=0)
    DISPATCH_MAX_SEARCH_RADIUS_KM: float = Field(default=25.0, gt=0)
    DISPATCH_STREAM_NAME: str = "tomato:dispatch:stream"
    DISPATCH_CONSUMER_GROUP: str = "dispatch-workers"
    DISPATCH_WORKER_CONCURRENCY: int = Field(default=4, ge=1, le=32)
    DISPATCH_CLAIM_IDLE_MS: int = Field(default=15000, ge=1000)
    DISPATCH_BASE_BACKOFF_SECONDS: float = Field(default=2.0, gt=0)
    DISPATCH_MAX_BACKOFF_SECONDS: float = Field(default=30.0, gt=0)
    DISPATCH_MAX_ROUNDS: int = Field(default=5, ge=1)
    OFFER_EXPIRY_POLL_SECONDS: float = Field(default=1.0, gt=0)
    OFFLINE_RIDER_POLL_SECONDS: float = Field(default=5.0, gt=0)

    # ETA & Delay Classification
    AVERAGE_RIDER_SPEED_KMPH: float = Field(default=25.0, gt=0)
    DEFAULT_PREP_MINUTES: float = Field(default=12.0, gt=0)
    RESTAURANT_DELAY_THRESHOLD_SECONDS: int = Field(default=900, ge=60)
    DISPATCH_TIMEOUT_THRESHOLD_SECONDS: int = Field(default=180, ge=10)

    # AI Support
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"

    # SSE Tracking
    SSE_HEARTBEAT_SECONDS: float = Field(default=10.0, gt=0)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
