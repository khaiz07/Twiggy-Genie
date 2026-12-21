from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from backend.app.config import get_settings

_runtime_engine: Engine | None = None
_runtime_engine_url: str | None = None
_session_factory: sessionmaker[Session] | None = None


def _build_engine(url: str, *, pooled_serverless: bool) -> Engine:
    """Create a SQLAlchemy 2.x engine configured for Neon PostgreSQL.

    When running on Vercel serverless against Neon's PgBouncer pooler:
    - NullPool avoids holding idle client connections across ephemeral invocations.
    - prepare_threshold=None disables psycopg3 server-side prepared statements,
      which is required for PgBouncer transaction pooling compatibility.
    """
    connect_args: dict[str, Any] = {}
    if url.startswith("postgresql+psycopg"):
        connect_args["connect_timeout"] = 10
        if pooled_serverless:
            connect_args["prepare_threshold"] = None

    kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "connect_args": connect_args,
        "future": True,
    }
    if pooled_serverless:
        kwargs["poolclass"] = NullPool

    return create_engine(url, **kwargs)


def get_engine() -> Engine:
    """Return the lazily initialized runtime PostgreSQL engine."""
    global _runtime_engine, _runtime_engine_url, _session_factory

    settings = get_settings()
    url = settings.normalized_database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not configured.")

    if _runtime_engine is None or _runtime_engine_url != url:
        if _runtime_engine is not None:
            _runtime_engine.dispose()
        _runtime_engine = _build_engine(url, pooled_serverless=True)
        _runtime_engine_url = url
        _session_factory = sessionmaker(
            bind=_runtime_engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

    return _runtime_engine


def get_direct_engine() -> Engine:
    """Return a non-pooled engine preferring DIRECT_DATABASE_URL for migrations/seeding."""
    settings = get_settings()
    url = settings.normalized_direct_database_url
    if not url:
        raise RuntimeError("DIRECT_DATABASE_URL or DATABASE_URL must be configured.")
    return _build_engine(url, pooled_serverless=False)


def get_session_factory() -> sessionmaker[Session]:
    """Return the SQLAlchemy sessionmaker bound to the runtime engine."""
    get_engine()
    assert _session_factory is not None
    return _session_factory


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped DB session per request."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def check_database_connectivity() -> tuple[bool, str | None]:
    """Run a lightweight SELECT 1 probe without leaking credentials or DSN details."""
    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, None
    except RuntimeError:
        return False, "DATABASE_URL_MISSING"
    except SQLAlchemyError:
        return False, "DATABASE_CONNECTION_FAILED"


def dispose_engine() -> None:
    """Dispose the cached runtime engine (useful for tests/clean shutdown)."""
    global _runtime_engine, _runtime_engine_url, _session_factory
    if _runtime_engine is not None:
        _runtime_engine.dispose()
    _runtime_engine = None
    _runtime_engine_url = None
    _session_factory = None
