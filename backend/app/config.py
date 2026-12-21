from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"


def normalize_postgres_url(url: str) -> str:
    """Normalize PostgreSQL URLs to SQLAlchemy's psycopg v3 dialect."""
    trimmed = url.strip()
    if trimmed.startswith("postgres://"):
        return "postgresql+psycopg://" + trimmed[len("postgres://") :]
    if trimmed.startswith("postgresql://"):
        return "postgresql+psycopg://" + trimmed[len("postgresql://") :]
    return trimmed


class Settings(BaseSettings):
    """Runtime configuration loaded strictly from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: Literal["development", "staging", "production", "test"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # PostgreSQL (Neon)
    database_url: str = Field(default="", description="Pooled Neon PostgreSQL URL")
    direct_database_url: str = Field(
        default="", description="Direct Neon PostgreSQL URL for migrations/seeding"
    )

    # Gemini API (configurable; do not pin unverified model IDs)
    gemini_api_key: str = Field(default="", repr=False)
    gemini_model: str = Field(default="")

    # Auth & Token TTLs
    token_ttl_days_session: int = Field(default=7, ge=1, le=90)
    token_ttl_hours_eval: int = Field(default=24, ge=1, le=168)

    # Commerce rules (approved Phase 1 decisions)
    confirmation_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    high_value_threshold_inr: int = Field(default=2000, ge=1)
    delivery_fee_inr: int = Field(default=0, ge=0)
    tax_rate_percent: int = Field(default=0, ge=0, le=100)
    order_simulation_mode: Literal["demo", "realistic"] = "demo"

    # Dataset location (read-only original competition dataset)
    dataset_dir: str = "twiggy_genie_v1"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _strip_cors(cls, value: object) -> str:
        return str(value).strip() if value is not None else ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def normalized_database_url(self) -> str:
        if not self.database_url:
            return ""
        return normalize_postgres_url(self.database_url)

    @property
    def normalized_direct_database_url(self) -> str:
        source = self.direct_database_url or self.database_url
        if not source:
            return ""
        return normalize_postgres_url(source)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings()
