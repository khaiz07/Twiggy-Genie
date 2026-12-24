"""Unit tests for sync PostgreSQL connection-pool selection (Vercel vs local)."""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy.pool import NullPool, QueuePool

from backend.app import db

DUMMY_PG_URL = "postgresql+psycopg://user:pass@example-pooler.neon.tech/dbname?sslmode=require"


def test_vercel_serverless_uses_null_pool_and_disables_prepared_statements() -> None:
    captured: dict = {}

    def _fake_create_engine(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    with (
        patch.dict("os.environ", {"VERCEL": "1"}, clear=False),
        patch.object(db, "create_engine", side_effect=_fake_create_engine),
    ):
        db._build_engine(DUMMY_PG_URL, pooled_serverless=True)

    kw = captured["kwargs"]
    assert kw["poolclass"] is NullPool
    assert kw["pool_pre_ping"] is True
    assert kw["connect_args"]["prepare_threshold"] is None
    assert kw["connect_args"]["connect_timeout"] == 10
    assert "pool_size" not in kw
    assert "max_overflow" not in kw


def test_local_dev_uses_bounded_queue_pool_and_disables_prepared_statements() -> None:
    captured: dict = {}

    def _fake_create_engine(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    with (
        patch.dict("os.environ", {"VERCEL": ""}, clear=False),
        patch.object(db, "create_engine", side_effect=_fake_create_engine),
    ):
        db._build_engine(DUMMY_PG_URL, pooled_serverless=True)

    kw = captured["kwargs"]
    assert kw["poolclass"] is QueuePool
    assert kw["pool_size"] == 5
    assert kw["max_overflow"] == 5
    assert kw["pool_recycle"] == 300
    assert kw["pool_pre_ping"] is True
    assert kw["connect_args"]["prepare_threshold"] is None
    assert kw["connect_args"]["connect_timeout"] == 10


def test_direct_engine_preserves_non_serverless_connect_args() -> None:
    captured: dict = {}

    def _fake_create_engine(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    with patch.object(db, "create_engine", side_effect=_fake_create_engine):
        db._build_engine(DUMMY_PG_URL, pooled_serverless=False)

    kw = captured["kwargs"]
    assert kw["pool_pre_ping"] is True
    assert "prepare_threshold" not in kw["connect_args"]
    assert kw["connect_args"]["connect_timeout"] == 10
    assert "poolclass" not in kw
