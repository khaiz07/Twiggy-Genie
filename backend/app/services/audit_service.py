"""Reusable AuditLog writer with recursive sensitive-data redaction.

Uses the existing `AuditLog` ORM model without modifying its schema. This helper
is prepared for integration into later phases (cart/order/MCP/agent routes); not
every operation currently emits audit records yet.
"""

from __future__ import annotations

import logging
import math
import re
import uuid
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.errors import ValidationDomainError
from backend.app.db import get_session_factory
from backend.app.models.audit import AuditLog

_default_logger = logging.getLogger(__name__)
AuditSessionFactory = Callable[[], sessionmaker[Session]]

ALLOWED_AUDIT_CHANNELS: frozenset[str] = frozenset({"rest", "mcp", "agent", "eval"})
REDACTED_VALUE = "[REDACTED]"

# Normalized key substrings/names that must never be stored in audit metadata.
_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "authorization",
    "auth_header",
    "bearer",
    "token",
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "confirmation_id",
    "cookie",
    "database_url",
    "direct_database_url",
    "dsn",
    "credential",
    "private_key",
)

# Value-level scrubbing patterns catching leaked secrets even under benign key names.
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"\btwg_[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bcfm_[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S+"),
)

# Assignment-style credential scrubbing preserving the key name and surrounding text.
_SECRET_ASSIGNMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(token|api_key|apikey|password|passwd)(\s*=\s*)([^\s&,;'\"]+)"),
)


def _is_sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
    return any(tok in normalized for tok in _SENSITIVE_KEY_TOKENS)


def _scrub_string(value: str) -> str:
    scrubbed = value
    for pattern in _SECRET_VALUE_PATTERNS:
        scrubbed = pattern.sub(REDACTED_VALUE, scrubbed)
    for pattern in _SECRET_ASSIGNMENT_PATTERNS:
        scrubbed = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED_VALUE}", scrubbed)
    return scrubbed


def redact_sensitive_data(value: Any) -> Any:
    """Return a JSON-compatible deep copy with sensitive keys and secret strings redacted.

    Never mutates the caller's original dictionary or list objects.
    """
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED_VALUE
            else:
                sanitized[key_str] = redact_sensitive_data(v)
        return sanitized
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, str):
        return _scrub_string(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return str(value)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return _scrub_string(str(value))


def build_audit_log(
    *,
    request_id: str,
    user_id: uuid.UUID | None,
    channel: str,
    event_type: str,
    metadata: dict[str, Any] | None = None,
) -> AuditLog:
    """Construct a redacted `AuditLog` ORM instance without persisting it."""
    if not isinstance(channel, str) or channel not in ALLOWED_AUDIT_CHANNELS:
        raise ValidationDomainError(
            "Invalid audit channel.",
            details={"field": "channel", "allowed_channels": sorted(ALLOWED_AUDIT_CHANNELS)},
        )
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValidationDomainError("request_id must be a non-empty string.")
    if not isinstance(event_type, str) or not event_type.strip():
        raise ValidationDomainError("event_type must be a non-empty string.")

    safe_metadata = redact_sensitive_data(metadata) if metadata is not None else {}
    if not isinstance(safe_metadata, dict):
        safe_metadata = {"value": safe_metadata}

    return AuditLog(
        request_id=request_id.strip(),
        user_id=user_id,
        channel=channel,
        event_type=event_type.strip(),
        event_metadata=safe_metadata,
    )


def record_audit_event(
    session: Session,
    *,
    request_id: str,
    user_id: uuid.UUID | None,
    channel: str,
    event_type: str,
    metadata: dict[str, Any] | None = None,
    commit: bool = False,
) -> AuditLog:
    """Add a redacted `AuditLog` record to the SQLAlchemy session.

    By default does NOT commit so callers can record events atomically inside
    their existing transaction.
    """
    entry = build_audit_log(
        request_id=request_id,
        user_id=user_id,
        channel=channel,
        event_type=event_type,
        metadata=metadata,
    )
    session.add(entry)
    if commit:
        session.commit()
    return entry


def persist_isolated_audit_event(
    *,
    request_id: str,
    user_id: uuid.UUID | None,
    channel: str,
    event_type: str,
    metadata: dict[str, Any] | None = None,
    session_factory_provider: AuditSessionFactory | None = None,
    logger: logging.Logger | None = None,
) -> None:
    """Persist an audit log in a completely separate short-lived transaction/session.

    Must ONLY be called after rolling back a rejected business session so a
    failed operation never commits unrelated changes. If audit persistence fails,
    logs a sanitized warning (no raw exception text, DSNs, tokens, or metadata)
    so the caller's original business error is always preserved.
    """
    log = logger or _default_logger
    try:
        factory = (session_factory_provider or get_session_factory)()
        with factory() as audit_session:
            with audit_session.begin():
                record_audit_event(
                    audit_session,
                    request_id=request_id,
                    user_id=user_id,
                    channel=channel,
                    event_type=event_type,
                    metadata=metadata,
                    commit=False,
                )
    except Exception as audit_exc:
        log.warning(
            "audit_persistence_failed request_id=%s channel=%s event_type=%s error_type=%s",
            request_id,
            channel,
            event_type,
            type(audit_exc).__name__,
        )
