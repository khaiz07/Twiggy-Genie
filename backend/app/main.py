from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.app.api.routes import auth as auth_routes
from backend.app.api.routes import cart as cart_routes
from backend.app.api.routes import catalog as catalog_routes
from backend.app.api.routes import chat as chat_routes
from backend.app.api.routes import eval as eval_routes
from backend.app.api.routes import health as health_routes
from backend.app.api.routes import orders as orders_routes
from backend.app.api.routes import payments as payments_routes
from backend.app.api.routes import suggestions as suggestions_routes
from backend.app.config import get_settings
from backend.app.core.errors import AppError, build_error_payload
from backend.app.mcp_server.server import McpLifecycleManager


class _McpExactPathMiddleware:
    """Dispatch `/mcp` and `/mcp/` directly to the MCP ASGI app without 307 redirects."""

    def __init__(self, app: Any, *, mcp_manager: McpLifecycleManager) -> None:
        self.app = app
        self.mcp_manager = mcp_manager

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope.get("path") in ("/mcp", "/mcp/"):
            await self.mcp_manager.asgi_app(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _sanitize_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip raw input values so passwords/tokens are never echoed back in 422 responses."""
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        loc = [str(part) for part in err.get("loc", ())]
        sanitized.append(
            {
                "field": ".".join(loc[1:]) if len(loc) > 1 else ".".join(loc),
                "type": err.get("type", "validation_error"),
                "message": err.get("msg", "Invalid value."),
            }
        )
    return sanitized


def create_app(*, mcp_allowed_hosts: list[str] | None = None) -> FastAPI:
    settings = get_settings()
    mcp_manager = McpLifecycleManager(allowed_hosts=mcp_allowed_hosts)

    @contextlib.asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        is_owner, server = mcp_manager.acquire_lifespan_owner(fastapi_app.state)
        if not is_owner:
            yield
            return
        try:
            async with contextlib.AsyncExitStack() as stack:
                await stack.enter_async_context(server.session_manager.run())
                yield
        finally:
            mcp_manager.release_lifespan_owner()

    app = FastAPI(
        title="Twiggy Genie API",
        version="0.1.0",
        description="Twiggy Genie — Commerce API & Remote MCP Server (Phase 2D)",
        lifespan=lifespan,
    )
    app.state.mcp_server = mcp_manager.mcp_server

    # Route /mcp and /mcp/ before FastAPI routing so Starlette never emits a 307 redirect.
    app.add_middleware(_McpExactPathMiddleware, mcp_manager=mcp_manager)

    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request_id = f"req_{uuid.uuid4().hex[:16]}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "req_unknown")
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content=build_error_payload(
                code=exc.code,
                message=exc.message,
                request_id=request_id,
                details=exc.details,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "req_unknown")
        return JSONResponse(
            status_code=422,
            content=build_error_payload(
                code="VALIDATION_ERROR",
                message="Request validation failed.",
                request_id=request_id,
                details={"issues": _sanitize_validation_errors(list(exc.errors()))},
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, _exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "req_unknown")
        return JSONResponse(
            status_code=500,
            content=build_error_payload(
                code="INTERNAL_ERROR",
                message="An unexpected internal error occurred.",
                request_id=request_id,
            ),
        )

    # Phase 2C.1, 2C.2, 2C.4, 2C.5 & health routes (MCP handled via _McpExactPathMiddleware).
    app.include_router(health_routes.router)
    app.include_router(eval_routes.router)
    app.include_router(auth_routes.router)
    app.include_router(catalog_routes.router)
    app.include_router(cart_routes.router)
    app.include_router(orders_routes.router)
    app.include_router(payments_routes.router)
    app.include_router(suggestions_routes.router)
    app.include_router(chat_routes.router)
    return app


app = create_app()
