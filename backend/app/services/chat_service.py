"""User-isolated persistent chat session & message storage reusing existing ORM tables."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.errors import ResourceNotFoundError
from backend.app.core.principal import Principal
from backend.app.db import get_session_factory
from backend.app.models.chat import ChatMessage, ChatSession
from backend.app.services.audit_service import AuditSessionFactory, persist_isolated_audit_event

logger = logging.getLogger(__name__)
MAX_HISTORY_MESSAGES = 30


def _utcnow() -> datetime:
    return datetime.now(UTC)


def create_chat_session(
    session: Session,
    principal: Principal,
    *,
    title: str | None = None,
) -> ChatSession:
    clean_title = (title.strip()[:120] if isinstance(title, str) and title.strip() else "New Order Chat")
    chat = ChatSession(user_id=principal.user_id, title=clean_title)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def list_chat_sessions(session: Session, principal: Principal) -> list[ChatSession]:
    return list(
        session.execute(
            select(ChatSession)
            .where(ChatSession.user_id == principal.user_id)
            .order_by(ChatSession.updated_at.desc(), ChatSession.created_at.desc())
            .limit(50)
        )
        .scalars()
        .all()
    )


def get_user_chat_session(
    session: Session,
    principal: Principal,
    session_id: uuid.UUID,
    *,
    request_id: str = "req_internal",
    channel: str = "agent",
    audit_session_factory: AuditSessionFactory | None = None,
) -> ChatSession:
    """Fetch a chat session strictly owned by caller; emit IDOR_DENIED on cross-user access."""
    chat = session.execute(
        select(ChatSession).where(ChatSession.id == session_id)
    ).scalar_one_or_none()
    if chat is None:
        raise ResourceNotFoundError("Chat session was not found.")
    if chat.user_id != principal.user_id:
        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="IDOR_DENIED",
            metadata={"operation": "get_chat_session", "error_code": "RESOURCE_NOT_FOUND"},
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise ResourceNotFoundError("Chat session was not found.")
    return chat


def get_session_messages(
    session: Session,
    chat_session_id: uuid.UUID,
    *,
    limit: int = MAX_HISTORY_MESSAGES,
) -> list[ChatMessage]:
    rows = list(
        session.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == chat_session_id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    rows.reverse()
    return rows


def append_chat_message(
    session: Session,
    chat_session: ChatSession,
    *,
    role: str,
    content: str,
    tool_calls: list[dict[str, Any]] | None = None,
    ui_payload: dict[str, Any] | None = None,
    latency_ms: int | None = None,
    token_usage: dict[str, Any] | None = None,
    auto_title_from_user: bool = False,
) -> ChatMessage:
    now = _utcnow()
    msg = ChatMessage(
        session_id=chat_session.id,
        role=role,
        content=content,
        tool_calls=tool_calls,
        ui_payload=ui_payload,
        latency_ms=latency_ms,
        token_usage=token_usage,
        created_at=now,
    )
    session.add(msg)
    chat_session.updated_at = now
    if auto_title_from_user and chat_session.title == "New Order Chat" and content.strip():
        chat_session.title = content.strip()[:60]
    session.commit()
    session.refresh(msg)
    return msg
