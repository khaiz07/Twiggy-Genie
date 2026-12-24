"""User-isolated persistent chat session & message storage reusing existing ORM tables."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.errors import ResourceNotFoundError
from backend.app.core.principal import Principal
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.models.cart import Cart, CartItem
from backend.app.models.chat import ChatMessage, ChatSession
from backend.app.models.order import OrderConfirmation
from backend.app.models.user import User
from backend.app.schemas.chat import ChatMessageResponse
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


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _evaluate_confirmation_staleness(
    *,
    payload_type: str,
    data: dict[str, Any],
    conf: OrderConfirmation | None,
    cart_version: int | None,
    cart_item_count: int,
    profile_version: int | None,
    now: datetime,
) -> tuple[bool, str | None]:
    """Return `(is_stale, reason)` for a historical `order_preview` or `reconfirm_required` payload."""
    if conf is None:
        return True, "NOT_FOUND"
    if conf.consumed_at is not None:
        return True, "CONSUMED"
    if conf.invalidated_at is not None:
        return True, "INVALIDATED"
    if _ensure_utc(conf.expires_at) <= now:
        return True, "EXPIRED"
    if cart_version is None or cart_item_count <= 0:
        return True, "CART_EMPTY"
    if conf.cart_version != cart_version:
        return True, "CART_VERSION_MISMATCH"
    if profile_version is None or conf.profile_version != profile_version:
        return True, "PROFILE_VERSION_MISMATCH"
    if payload_type == "order_preview":
        p_cart_v = data.get("cart_version")
        p_prof_v = data.get("profile_version")
        if p_cart_v is not None and p_cart_v != conf.cart_version:
            return True, "CART_VERSION_MISMATCH"
        if p_prof_v is not None and p_prof_v != conf.profile_version:
            return True, "PROFILE_VERSION_MISMATCH"
    return False, None


def build_session_message_responses(
    session: Session,
    principal: Principal,
    messages: list[ChatMessage],
    *,
    now: datetime | None = None,
) -> list[ChatMessageResponse]:
    """Return response DTOs without mutating persisted `ChatMessage` rows.

    Defense in depth: checks `OrderConfirmation` rows, live cart emptiness/version,
    and live profile version in a batched read. For any stale, expired, consumed,
    invalidated, or orphaned `order_preview`/`reconfirm_required` payload, strips
    `confirmation_id` and marks `stale=True` so historical chat stays intact while
    stale confirmation IDs can never be restored as actionable checkout cards.
    """
    ts = _ensure_utc(now) if now is not None else _utcnow()

    hashes: set[str] = set()
    for msg in messages:
        payload = msg.ui_payload
        if not isinstance(payload, dict):
            continue
        ptype = payload.get("type")
        if ptype not in ("order_preview", "reconfirm_required"):
            continue
        data = payload.get("data")
        if not isinstance(data, dict):
            continue
        cid = data.get("confirmation_id")
        if isinstance(cid, str) and cid.strip():
            hashes.add(hash_token(cid.strip()))

    conf_by_hash: dict[str, OrderConfirmation] = {}
    cart_version: int | None = None
    cart_item_count = 0
    profile_version: int | None = None

    if hashes:
        conf_rows = (
            session.execute(
                select(OrderConfirmation).where(
                    OrderConfirmation.user_id == principal.user_id,
                    OrderConfirmation.confirmation_hash.in_(sorted(hashes)),
                )
            )
            .scalars()
            .all()
        )
        conf_by_hash = {row.confirmation_hash: row for row in conf_rows}

        user_pv = session.execute(
            select(User.profile_version).where(User.id == principal.user_id)
        ).scalar_one_or_none()
        profile_version = int(user_pv) if user_pv is not None else None

        cart = session.execute(
            select(Cart).where(Cart.user_id == principal.user_id)
        ).scalar_one_or_none()
        if cart is not None:
            cart_version = int(cart.version)
            cart_item_count = int(
                session.execute(
                    select(func.count(CartItem.id)).where(CartItem.cart_id == cart.id)
                ).scalar_one()
                or 0
            )

    responses: list[ChatMessageResponse] = []
    for msg in messages:
        raw_payload = msg.ui_payload
        sanitized_payload: dict[str, Any] | None = raw_payload if isinstance(raw_payload, dict) else None

        if isinstance(raw_payload, dict) and raw_payload.get("type") in ("order_preview", "reconfirm_required"):
            ptype = str(raw_payload["type"])
            raw_data = raw_payload.get("data")
            if isinstance(raw_data, dict):
                data_copy = dict(raw_data)
                cid = data_copy.get("confirmation_id")
                conf: OrderConfirmation | None = None
                if isinstance(cid, str) and cid.strip():
                    conf = conf_by_hash.get(hash_token(cid.strip()))

                is_stale, stale_reason = _evaluate_confirmation_staleness(
                    payload_type=ptype,
                    data=data_copy,
                    conf=conf,
                    cart_version=cart_version,
                    cart_item_count=cart_item_count,
                    profile_version=profile_version,
                    now=ts,
                )
                if is_stale:
                    data_copy.pop("confirmation_id", None)
                    data_copy["stale"] = True
                    data_copy["stale_reason"] = stale_reason
                else:
                    assert conf is not None
                    data_copy["stale"] = False
                    # Enrich legacy reconfirm_required payloads with authoritative DB metadata.
                    data_copy.setdefault("cart_version", int(conf.cart_version))
                    data_copy.setdefault("profile_version", int(conf.profile_version))
                    data_copy.setdefault("expires_at", _ensure_utc(conf.expires_at).isoformat())
                sanitized_payload = {**raw_payload, "data": data_copy}
            else:
                sanitized_payload = {**raw_payload, "data": {"stale": True, "stale_reason": "MALFORMED"}}

        responses.append(
            ChatMessageResponse(
                id=msg.id,
                role=msg.role,
                content=msg.content,
                tool_calls=msg.tool_calls,
                ui_payload=sanitized_payload,
                latency_ms=msg.latency_ms,
                token_usage=msg.token_usage,
                created_at=msg.created_at,
            )
        )
    return responses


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
