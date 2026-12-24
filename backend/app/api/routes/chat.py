from __future__ import annotations

import uuid

import anyio
from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from backend.app.agent.orchestrator import stream_agent_turn
from backend.app.api.deps import get_current_principal, get_request_id
from backend.app.core.errors import AuthRequiredError, ValidationDomainError
from backend.app.core.principal import Principal
from backend.app.core.security import parse_bearer_header
from backend.app.db import get_db
from backend.app.schemas.chat import (
    ChatMessageResponse,
    ChatSessionDetailResponse,
    ChatSessionResponse,
    CreateChatSessionRequest,
    SendChatMessageRequest,
)
from backend.app.services import chat_service

router = APIRouter(prefix="/api/chat", tags=["Chat & Agent"])


@router.post(
    "/sessions",
    response_model=ChatSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a persistent Genie chat session for the authenticated user",
)
def create_session_endpoint(
    payload: CreateChatSessionRequest,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> ChatSessionResponse:
    chat = chat_service.create_chat_session(db, principal, title=payload.title)
    return ChatSessionResponse.model_validate(chat)


@router.get(
    "/sessions",
    response_model=list[ChatSessionResponse],
    status_code=status.HTTP_200_OK,
    summary="List chat sessions owned by the authenticated user",
)
def list_sessions_endpoint(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> list[ChatSessionResponse]:
    chats = chat_service.list_chat_sessions(db, principal)
    return [ChatSessionResponse.model_validate(c) for c in chats]


@router.get(
    "/sessions/{session_id}",
    response_model=ChatSessionDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Fetch a chat session and its message history (user-isolated)",
)
def get_session_endpoint(
    session_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> ChatSessionDetailResponse:
    chat = chat_service.get_user_chat_session(
        db,
        principal,
        session_id,
        request_id=get_request_id(request),
        channel="agent",
    )
    messages = chat_service.get_session_messages(db, chat.id, limit=100)
    return ChatSessionDetailResponse(
        session=ChatSessionResponse.model_validate(chat),
        messages=chat_service.build_session_message_responses(db, principal, messages),
    )


@router.post(
    "/sessions/{session_id}/messages",
    status_code=status.HTTP_200_OK,
    summary="Send a message or explicit UI confirmation action; streams SSE events",
)
async def send_message_endpoint(
    session_id: uuid.UUID,
    payload: SendChatMessageRequest,
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    try:
        payload.validate_action_or_content()
    except ValueError as exc:
        raise ValidationDomainError(str(exc)) from exc

    raw_token, err_code = parse_bearer_header(authorization)
    if err_code is not None or raw_token is None:
        raise AuthRequiredError()

    request_id = get_request_id(request)
    # Verify ownership in worker thread BEFORE starting SSE stream (returns HTTP 404 on cross-user access).
    await anyio.to_thread.run_sync(
        lambda: chat_service.get_user_chat_session(
            db,
            principal,
            session_id,
            request_id=request_id,
            channel="agent",
        )
    )
    # Close DB session before long-lived streaming work begins (serverless connection hygiene).
    await anyio.to_thread.run_sync(db.close)

    generator = stream_agent_turn(
        asgi_app=request.app,
        principal=principal,
        bearer_token=raw_token,
        chat_session_id=session_id,
        payload=payload,
        request_id=request_id,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
