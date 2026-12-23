"""Official MCP Python SDK client bridge targeting this app's `/mcp` ASGI stack.

Using `httpx.ASGITransport(app=fastapi_app)` with `streamable_http_client` routes
every agent tool call through the REAL `/mcp` endpoint (auth middleware, strict
Pydantic schemas, `channel='mcp'` audit logs, and all server-side guardrails) with
zero external loopback socket required — fully compatible with Vercel serverless.

When used as an async context manager (`async with McpAgentClient(...) as client:`),
a single authenticated `ClientSession` and its discovered tool catalogue are lazily
opened on first use and reused across all tool calls within that single agent turn
for that single user, then closed reliably on exit (including exceptions/timeouts).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.app.config import get_settings


def _resolve_internal_mcp_url() -> tuple[str, str]:
    """Return `(base_url, mcp_url)` matching the server's active DNS rebinding allow-list.

    Never weakens `TransportSecuritySettings`; derives a valid exact Host (with port
    when the allow-list entry ends in `:*`) for in-process `httpx.ASGITransport`.
    """
    settings = get_settings()
    for entry in settings.mcp_allowed_host_list:
        clean = entry.strip()
        if not clean:
            continue
        host = f"{clean[:-2]}:8000" if clean.endswith(":*") else clean
        base = f"http://{host}"
        return base, f"{base}/mcp"
    base = "http://127.0.0.1:8000"
    return base, f"{base}/mcp"


@dataclass(frozen=True, slots=True)
class McpToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True, slots=True)
class McpCallOutcome:
    ok: bool
    data: dict[str, Any]
    raw_text: str


def _parse_call_result(result: Any) -> McpCallOutcome:
    text = ""
    if getattr(result, "content", None):
        first = result.content[0]
        raw = getattr(first, "text", None)
        if isinstance(raw, str):
            text = raw
    is_error = bool(getattr(result, "isError", False))
    parsed: dict[str, Any]
    if text:
        try:
            loaded = json.loads(text)
            parsed = loaded if isinstance(loaded, dict) else {"value": loaded}
        except json.JSONDecodeError:
            parsed = {"message": text} if is_error else {"text": text}
    else:
        parsed = {}
    return McpCallOutcome(ok=(not is_error), data=parsed, raw_text=text)


def _to_tool_specs(resp: Any) -> list[McpToolSpec]:
    return [
        McpToolSpec(
            name=t.name,
            description=t.description or "",
            input_schema=dict(t.inputSchema or {}),
        )
        for t in resp.tools
    ]


class McpAgentClient:
    """Per-user, per-turn async MCP client targeting `/mcp` via official MCP SDK.

    Never share an instance across users or concurrent turns.
    """

    def __init__(self, asgi_app: Any, bearer_token: str) -> None:
        self._asgi_app = asgi_app
        self._bearer_token = bearer_token
        self._lock = asyncio.Lock()
        self._in_context = False
        self._exit_stack: contextlib.AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._tools_cache: list[McpToolSpec] | None = None
        self._init_count = 0
        self._list_tools_rpc_count = 0
        self._call_tool_rpc_count = 0

    @property
    def init_count(self) -> int:
        return self._init_count

    @property
    def list_tools_rpc_count(self) -> int:
        return self._list_tools_rpc_count

    @property
    def call_tool_rpc_count(self) -> int:
        return self._call_tool_rpc_count

    async def __aenter__(self) -> McpAgentClient:
        async with self._lock:
            if self._in_context:
                raise RuntimeError("McpAgentClient context is already active.")
            # Lazy open: no transport/session created until first real RPC so turns
            # that fail pre-flight validation (or unit tests patching methods) incur zero I/O.
            self._exit_stack = contextlib.AsyncExitStack()
            self._in_context = True
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        async with self._lock:
            stack = self._exit_stack
            self._exit_stack = None
            self._session = None
            self._tools_cache = None
            self._in_context = False
            if stack is not None:
                await stack.aclose()

    async def _ensure_session_locked(self) -> ClientSession:
        if self._session is not None:
            return self._session
        assert self._exit_stack is not None
        base_url, mcp_url = _resolve_internal_mcp_url()
        transport = httpx.ASGITransport(app=self._asgi_app)
        headers = {"Authorization": f"Bearer {self._bearer_token}"}
        try:
            http_client = await self._exit_stack.enter_async_context(
                httpx.AsyncClient(
                    transport=transport,
                    base_url=base_url,
                    headers=headers,
                    timeout=30.0,
                )
            )
            read, write, _ = await self._exit_stack.enter_async_context(
                streamable_http_client(mcp_url, http_client=http_client)
            )
            session = await self._exit_stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._init_count += 1
            self._session = session
            return session
        except BaseException:
            # Tear down any partially opened transport/session immediately so we never
            # retain broken state, then reset the stack for clean exit in `__aexit__`.
            old_stack = self._exit_stack
            self._session = None
            self._tools_cache = None
            self._exit_stack = contextlib.AsyncExitStack()
            if old_stack is not None:
                await old_stack.aclose()
            raise

    async def list_tools(self) -> list[McpToolSpec]:
        if self._in_context:
            async with self._lock:
                if self._tools_cache is not None:
                    return list(self._tools_cache)
                session = await self._ensure_session_locked()
                resp = await session.list_tools()
                self._list_tools_rpc_count += 1
                self._tools_cache = _to_tool_specs(resp)
                return list(self._tools_cache)

        # Standalone one-shot fallback when called outside `async with`.
        async with self:
            return await self.list_tools()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpCallOutcome:
        if self._in_context:
            async with self._lock:
                session = await self._ensure_session_locked()
                result = await session.call_tool(name, arguments or {})
                self._call_tool_rpc_count += 1
                return _parse_call_result(result)

        # Standalone one-shot fallback when called outside `async with`.
        async with self:
            return await self.call_tool(name, arguments)
