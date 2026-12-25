from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"


_EXACT_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)+$")


def _normalize_exact_platform_host(raw: str | None) -> str | None:
    """Validate an exact deployment hostname from Vercel platform env vars (no wildcards)."""
    if not isinstance(raw, str):
        return None
    candidate = raw.strip().lower()
    if not candidate:
        return None
    if "://" in candidate or "/" in candidate or "*" in candidate or ":" in candidate:
        return None
    if not _EXACT_HOSTNAME_RE.match(candidate):
        return None
    return candidate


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
    gemini_thinking_level: Literal["", "MINIMAL", "LOW", "MEDIUM", "HIGH"] = Field(
        default="LOW",
        description="Optional Gemini ThinkingConfig level (empty string disables)",
    )
    llm_timeout_seconds: float = Field(
        default=30.0,
        gt=0.0,
        le=120.0,
        description="Per-call Gemini API timeout in seconds",
    )
    llm_turn_deadline_seconds: float = Field(
        default=52.0,
        gt=0.0,
        le=180.0,
        description="Overall per-turn deadline in seconds (fits within Vercel maxDuration=60)",
    )

    # Auth & Token TTLs
    token_ttl_days_session: int = Field(default=7, ge=1, le=90)
    token_ttl_hours_eval: int = Field(default=24, ge=1, le=168)
    password_reset_ttl_minutes: int = Field(default=15, ge=1, le=60)

    # Commerce rules (approved Phase 1 decisions)
    confirmation_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    high_value_threshold_inr: int = Field(default=2000, ge=1)
    delivery_fee_inr: int = Field(default=0, ge=0)
    tax_rate_percent: int = Field(default=0, ge=0, le=100)
    order_simulation_mode: Literal["demo", "realistic"] = "demo"
    travel_speed_kmh: float = Field(default=25.0, gt=0, le=200)

    # MCP Transport Security (DNS rebinding allow-list; exact host or host:*)
    mcp_allowed_hosts: str = Field(
        default="127.0.0.1:*,localhost:*,[::1]:*",
        description="Comma-separated allowed Host headers for /mcp DNS rebinding protection",
    )
    # Platform-injected exact deployment hostnames on Vercel (never wildcards)
    vercel_url: str = Field(default="")
    vercel_branch_url: str = Field(default="")
    vercel_project_production_url: str = Field(default="")

    # Dataset location (read-only original competition dataset)
    dataset_dir: str = "twiggy_genie_v1"

    @field_validator("cors_origins", "mcp_allowed_hosts", mode="before")
    @classmethod
    def _strip_cors(cls, value: object) -> str:
        return str(value).strip() if value is not None else ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        hosts = [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]
        seen = {h.lower() for h in hosts}
        for raw in (self.vercel_url, self.vercel_branch_url, self.vercel_project_production_url):
            exact = _normalize_exact_platform_host(raw)
            if exact is not None and exact not in seen:
                hosts.append(exact)
                seen.add(exact)
        return hosts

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
