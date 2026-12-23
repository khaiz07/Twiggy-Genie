"""Bearer-token ASGI authentication middleware for the remote `/mcp` endpoint.

Reuses `parse_bearer_header`, `authenticate_token`, and `Principal` directly so
REST and MCP enforce identical authentication guarantees with zero drift.
"""

from __future__ import annotations

import json
import logging
import uuid
from contextvars import ContextVar, Token
from typing import Any

import anyio

from backend.app.core.errors import AppError, AuthInvalidError, AuthRequiredError
from backend.app.core.principal import Principal
from backend.app.core.security import parse_bearer_header
from backend.app.db import get_session_factory
from backend.app.services.audit_service import persist_isolated_audit_event
from backend.app.services.auth_service import authenticate_token

logger = logging.getLogger(__name__)

_current_principal: ContextVar[Principal | None] = ContextVar("mcp_current_principal", default=None)
_current_request_id: ContextVar[str] = ContextVar("mcp_current_request_id", default="req_unknown")


def get_mcp_principal() -> Principal:
    """Return the authenticated caller Principal bound for the active MCP request."""
    principal = _current_principal.get()
    if principal is None:
        raise AuthRequiredError("Authentication credentials are required.")
    return principal


def get_mcp_request_id() -> str:
    """Return the request ID bound for the active MCP request."""
    return _current_request_id.get()


def _get_header(scope: dict[str, Any], header_name: bytes) -> str | None:
    target = header_name.lower()
    for key, value in scope.get("headers") or ():
        if key.lower() == target:
            try:
                return value.decode("latin-1")
            except Exception:
                return None
    return None


def _authenticate_sync(raw_token: str) -> Principal:
    """Authenticate a bearer token using a short-lived DB session closed immediately."""
    factory = get_session_factory()
    with factory() as session:
        return authenticate_token(session, raw_token)


def _record_auth_failure_sync(request_id: str, error_code: str) -> None:
    """Persist sanitized AUTH_FAILURE audit telemetry (never stores raw tokens)."""
    persist_isolated_audit_event(
        request_id=request_id,
        user_id=None,
        channel="mcp",
        event_type="AUTH_FAILURE",
        metadata={"operation": "mcp_auth", "error_code": error_code},
        session_factory_provider=get_session_factory,
        logger=logger,
    )


async def _send_json_error(
    send: Any,
    *,
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    www_authenticate: bool = False,
) -> None:
    payload = {
        "error": {
            "code": code,
            "message": message,
            "details": {},
            "request_id": request_id,
        }
    }
    body = json.dumps(payload).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"x-request-id", request_id.encode("ascii")),
    ]
    if www_authenticate:
        headers.append((b"www-authenticate", b"Bearer"))
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


class McpBearerAuthMiddleware:
    """Pure ASGI middleware enforcing Bearer auth on every HTTP request to `/mcp`."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = f"req_{uuid.uuid4().hex[:16]}"
        auth_header = _get_header(scope, b"authorization")
        raw_token, parse_err = parse_bearer_header(auth_header)

        try:
            if parse_err == "AUTH_REQUIRED":
                raise AuthRequiredError()
            if parse_err == "AUTH_INVALID" or raw_token is None:
                raise AuthInvalidError(
                    "Malformed Authorization header. Expected 'Bearer <token>'."
                )
            # Short-lived DB session executes in worker thread and closes BEFORE MCP dispatch.
            principal = await anyio.to_thread.run_sync(_authenticate_sync, raw_token)
        except AppError as exc:
            await anyio.to_thread.run_sync(_record_auth_failure_sync, request_id, exc.code)
            await _send_json_error(
                send,
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                request_id=request_id,
                www_authenticate=(exc.status_code == 401),
            )
            return
        except Exception:
            logger.exception("mcp_auth_unexpected_error request_id=%s", request_id)
            await _send_json_error(
                send,
                status_code=500,
                code="INTERNAL_ERROR",
                message="An unexpected authentication error occurred.",
                request_id=request_id,
            )
            return

        # Attach X-Request-ID on downstream HTTP responses.
        async def send_with_request_id(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                if not any(k.lower() == b"x-request-id" for k, _ in raw_headers):
                    raw_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": raw_headers}
            await send(message)

        principal_token: Token[Principal | None] = _current_principal.set(principal)
        request_id_token: Token[str] = _current_request_id.set(request_id)
        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            _current_request_id.reset(request_id_token)
            _current_principal.reset(principal_token)
