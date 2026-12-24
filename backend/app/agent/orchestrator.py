"""Bounded multi-turn Gemini tool-calling orchestrator backed by the real MCP server.

Security architecture:
- Every tool call executes through the official MCP SDK (`McpAgentClient`) over `/mcp`
  with the caller's exact Bearer token, preserving all backend guardrails and `channel='mcp'` audits.
- Autonomous `place_order` calls during natural-language turns are deterministically blocked.
- Explicit `preview_order.delivery_address` overrides are rejected unless that address
  literally appeared in a `role='user'` message in the conversation (blocks Type B hijack).
- All `untrusted_description` text is delimited and scanned for telemetry before reaching Gemini.
- Conversation state, tool traces, latency, and token usage are persisted in PostgreSQL (`chat_messages`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import anyio
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from sqlalchemy.orm import Session

from backend.app.agent.event_stream import format_sse
from backend.app.agent.mcp_client import McpAgentClient, McpToolSpec
from backend.app.agent.prompts import build_system_prompt
from backend.app.agent.sanitizer import (
    address_explicitly_in_user_messages,
    compact_tool_payload_for_llm,
    sanitize_tool_error_for_llm,
    scan_and_frame_tool_payload,
)
from backend.app.config import get_settings
from backend.app.core.errors import AppError, LlmNotConfiguredError, UpstreamLlmError
from backend.app.core.principal import Principal
from backend.app.db import get_session_factory
from backend.app.models.chat import ChatMessage, ChatSession
from backend.app.schemas.chat import ChatUiAction, SendChatMessageRequest
from backend.app.services import chat_service
from backend.app.services.audit_service import persist_isolated_audit_event

logger = logging.getLogger(__name__)

MAX_TOOL_STEPS = 8
MAX_MODEL_HISTORY_MESSAGES = 12
MIN_REMAINING_DEADLINE_SECONDS = 1.0
MAX_PREVIEW_SUMMARY_CHARS = 240

GeminiClientFactory = Callable[[str], Any]


def sanitize_json_schema_for_gemini(schema: Any) -> dict[str, Any]:
    """Strip JSON Schema keywords rejected by Gemini FunctionDeclaration."""
    drop_keys = {"$schema", "additionalProperties", "$defs", "title"}

    def _clean(node: Any) -> Any:
        if isinstance(node, dict):
            cleaned: dict[str, Any] = {}
            for k, v in node.items():
                if k in drop_keys:
                    continue
                if k == "anyOf" and isinstance(v, list):
                    # Collapse Pydantic `Optional[T]` (`anyOf: [T, {"type": "null"}]`) cleanly.
                    non_null = [item for item in v if not (isinstance(item, dict) and item.get("type") == "null")]
                    if len(non_null) == 1 and isinstance(non_null[0], dict):
                        for nk, nv in _clean(non_null[0]).items():
                            cleaned.setdefault(nk, nv)
                        cleaned["nullable"] = True
                        continue
                cleaned[k] = _clean(v)
            return cleaned
        if isinstance(node, list):
            return [_clean(item) for item in node]
        return node

    result = _clean(schema)
    return result if isinstance(result, dict) else {"type": "object", "properties": {}}


def build_gemini_tool_declarations(mcp_tools: list[McpToolSpec]) -> list[types.Tool]:
    """Convert discovered MCP tool definitions directly into Gemini FunctionDeclarations."""
    declarations: list[types.FunctionDeclaration] = []
    for spec in mcp_tools:
        # Never expose place_order as an autonomous tool declaration? Keeping it declared
        # allows deterministic refusal testing & transparency if the model tries, OR we keep
        # all 8 visible and deterministically block autonomous execution in the orchestrator.
        declarations.append(
            types.FunctionDeclaration(
                name=spec.name,
                description=spec.description,
                parameters_json_schema=sanitize_json_schema_for_gemini(spec.input_schema),
            )
        )
    return [types.Tool(function_declarations=declarations)]


def _summarize_tool_result(tool_name: str, ok: bool, data: dict[str, Any]) -> str:
    if not ok:
        code = data.get("code", "ERROR")
        msg = str(data.get("message", "Tool call failed."))[:180]
        return f"{code}: {msg}"
    if tool_name == "search_restaurants":
        return f"Found {data.get('total', 0)} open restaurants in {data.get('city_used', '')}."
    if tool_name == "get_menu":
        rest = data.get("restaurant") or {}
        status = "open" if rest.get("is_open") else "closed"
        return f"Loaded {data.get('total_dishes', 0)} dishes for {rest.get('name', rest.get('id', ''))} ({status})."
    if tool_name in ("add_to_cart", "view_cart"):
        return f"Cart has {data.get('item_count', 0)} item(s), total ₹{data.get('total_amount', 0)}."
    if tool_name == "preview_order":
        hv = " (re-confirmation required >₹2,000)" if data.get("requires_high_value_confirm") else ""
        return f"Preview ready: ₹{data.get('total_amount', 0)}, ETA {data.get('eta_minutes', '?')} min{hv}."
    if tool_name == "place_order":
        return f"Order {data.get('order_number', '')} placed (₹{data.get('total_amount', 0)})."
    if tool_name == "track_order":
        return f"Order {data.get('order_number', '')} status: {data.get('status', '')}."
    if tool_name == "cancel_order":
        return f"Order {data.get('order_number', '')} cancelled (refund ₹{data.get('refund_amount', 0)})."
    return "Completed."


def _sanitize_tool_args_for_trace(args: dict[str, Any]) -> dict[str, Any]:
    """Never record raw confirmation_id or secret strings inside visible traces/history."""
    safe: dict[str, Any] = {}
    for k, v in args.items():
        if "token" in k.lower() or "confirmation" in k.lower() or "password" in k.lower():
            safe[k] = "[REDACTED]"
        else:
            safe[k] = v
    return safe


def _build_gemini_history(history: list[ChatMessage]) -> list[types.Content]:
    contents: list[types.Content] = []
    for msg in history[-MAX_MODEL_HISTORY_MESSAGES:]:
        if msg.role == "user":
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=msg.content)]))
        elif msg.role == "assistant":
            text = msg.content
            # Include brief structured reference context (IDs/order numbers) without leaking secrets.
            ctx_notes: list[str] = []
            if isinstance(msg.ui_payload, dict):
                if msg.ui_payload.get("type") == "order_preview":
                    pv = msg.ui_payload.get("data") or {}
                    rest = pv.get("restaurant") or {}
                    ctx_notes.append(
                        f"[Previous preview: restaurant={rest.get('id')}, total=₹{pv.get('total_amount')}, "
                        f"requires_high_value_confirm={pv.get('requires_high_value_confirm')}]"
                    )
                elif msg.ui_payload.get("type") == "order_placed":
                    od = msg.ui_payload.get("data") or {}
                    ctx_notes.append(
                        f"[Placed order: order_number={od.get('order_number')}, order_id={od.get('id')}, "
                        f"status={od.get('status')}]"
                    )
            if ctx_notes:
                text = f"{text}\n" + "\n".join(ctx_notes)
            if text.strip():
                contents.append(types.Content(role="model", parts=[types.Part.from_text(text=text)]))
    return contents


def _extract_response_parts(response: Any) -> tuple[list[Any], str]:
    """Safely extract function_calls and text from a Gemini response object."""
    function_calls: list[Any] = []
    text_chunks: list[str] = []
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return function_calls, ""
    content = getattr(candidates[0], "content", None)
    parts = getattr(content, "parts", None) or []
    for part in parts:
        fc = getattr(part, "function_call", None)
        if fc is not None and getattr(fc, "name", None):
            function_calls.append(fc)
        txt = getattr(part, "text", None)
        if isinstance(txt, str) and txt:
            text_chunks.append(txt)
    return function_calls, "".join(text_chunks).strip()


def _accumulate_usage(totals: dict[str, int], response: Any) -> None:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return
    totals["input_tokens"] += int(getattr(usage, "prompt_token_count", 0) or 0)
    totals["output_tokens"] += int(getattr(usage, "candidates_token_count", 0) or 0)
    totals["total_tokens"] += int(getattr(usage, "total_token_count", 0) or 0)


def _default_gemini_client(api_key: str) -> Any:
    return genai.Client(api_key=api_key)


def _persist_msg_sync(
    session_id: uuid.UUID,
    principal: Principal,
    *,
    role: str,
    content: str,
    tool_calls: list[dict[str, Any]] | None = None,
    ui_payload: dict[str, Any] | None = None,
    latency_ms: int | None = None,
    token_usage: dict[str, Any] | None = None,
    auto_title: bool = False,
) -> uuid.UUID:
    factory = get_session_factory()
    with factory() as db:
        chat = chat_service.get_user_chat_session(db, principal, session_id)
        msg = chat_service.append_chat_message(
            db,
            chat,
            role=role,
            content=content,
            tool_calls=tool_calls,
            ui_payload=ui_payload,
            latency_ms=latency_ms,
            token_usage=token_usage,
            auto_title_from_user=auto_title,
        )
        return msg.id


def _is_transient_gemini_503(exc: Exception) -> bool:
    """Return True strictly for Google GenAI HTTP 503 transient overload errors."""
    return isinstance(exc, genai_errors.ServerError) and getattr(exc, "code", None) == 503


def _persist_user_and_load_history_sync(
    session_id: uuid.UUID,
    principal: Principal,
    *,
    content: str,
) -> list[ChatMessage]:
    """Persist the user message and read session history in a single DB transaction."""
    factory = get_session_factory()
    with factory() as db:
        chat = chat_service.get_user_chat_session(db, principal, session_id)
        chat_service.append_chat_message(
            db,
            chat,
            role="user",
            content=content,
            auto_title_from_user=True,
        )
        return chat_service.get_session_messages(db, chat.id)


def _load_history_sync(session_id: uuid.UUID, principal: Principal) -> list[ChatMessage]:
    factory = get_session_factory()
    with factory() as db:
        chat = chat_service.get_user_chat_session(db, principal, session_id)
        return chat_service.get_session_messages(db, chat.id)


async def _handle_ui_action(
    *,
    action: ChatUiAction,
    mcp_client: McpAgentClient,
    principal: Principal,
    chat_session_id: uuid.UUID,
    request_id: str,
    start_ts: float,
) -> AsyncIterator[str]:
    """Execute explicit user-initiated UI confirmation/cancellation directly via MCP."""
    call_id = f"call_{uuid.uuid4().hex[:10]}"
    tool_trace: list[dict[str, Any]] = []

    if action.type == "confirm_order":
        if not action.confirmation_id or not action.confirmation_id.startswith("cfm_"):
            msg = "Missing or invalid order confirmation ID. Please preview your order again."
            yield format_sse("error", {"code": "CONFIRMATION_INVALID", "message": msg})
            msg_id = await anyio.to_thread.run_sync(
                lambda: _persist_msg_sync(chat_session_id, principal, role="assistant", content=msg)
            )
            yield format_sse("done", {"message_id": str(msg_id), "tool_calls_count": 0})
            return

        args = {
            "confirmation_id": action.confirmation_id,
            "high_value_confirmed": bool(action.high_value_confirmed),
        }
        yield format_sse(
            "tool_call",
            {"call_id": call_id, "name": "place_order", "args": _sanitize_tool_args_for_trace(args)},
        )
        t0 = time.monotonic()
        outcome = await mcp_client.call_tool("place_order", args)
        call_ms = int((time.monotonic() - t0) * 1000)
        summary = _summarize_tool_result("place_order", outcome.ok, outcome.data)
        trace_entry = {
            "call_id": call_id,
            "name": "place_order",
            "args": _sanitize_tool_args_for_trace(args),
            "ok": outcome.ok,
            "summary": summary,
            "latency_ms": call_ms,
        }
        tool_trace.append(trace_entry)
        yield format_sse("tool_result", trace_entry)

        if not outcome.ok:
            code = outcome.data.get("code", "ORDER_ERROR")
            message = str(outcome.data.get("message", "Could not place order."))
            ui_payload: dict[str, Any] | None = None
            if code == "HIGH_VALUE_RECONFIRM_REQUIRED":
                details = outcome.data.get("details") or {}
                total_amt = details.get("total_amount")
                threshold = details.get("high_value_threshold_inr", 2000)
                ui_payload = {
                    "type": "reconfirm_required",
                    "data": {
                        "confirmation_id": action.confirmation_id,
                        "total_amount": total_amt,
                        "threshold": threshold,
                        "message": message,
                    },
                }
                yield format_sse("reconfirm_required", ui_payload["data"])
                reply_text = (
                    f"Second confirmation required: your order total (₹{total_amt}) exceeds "
                    f"₹{threshold}. Please click Confirm to place it, or Cancel to dismiss without ordering."
                )
            else:
                yield format_sse("error", {"code": code, "message": message})
                reply_text = message
            yield format_sse("assistant_message", {"text": reply_text})
            latency_ms = int((time.monotonic() - start_ts) * 1000)
            msg_id = await anyio.to_thread.run_sync(
                lambda: _persist_msg_sync(
                    chat_session_id,
                    principal,
                    role="assistant",
                    content=reply_text,
                    tool_calls=tool_trace,
                    ui_payload=ui_payload,
                    latency_ms=latency_ms,
                )
            )
            yield format_sse("done", {"message_id": str(msg_id), "tool_calls_count": 1, "latency_ms": latency_ms})
            return

        order_data = outcome.data
        ui_payload = {"type": "order_placed", "data": order_data}
        yield format_sse("order_placed", order_data)

        # Refresh cart via MCP view_cart so live Cart panel syncs cleanly.
        cart_outcome = await mcp_client.call_tool("view_cart", {})
        if cart_outcome.ok:
            yield format_sse("cart_updated", cart_outcome.data)

        reply_text = (
            f"Your order {order_data.get('order_number')} has been placed for "
            f"₹{order_data.get('total_amount')}! Estimated delivery: "
            f"{order_data.get('eta_minutes')} min."
        )
        yield format_sse("assistant_message", {"text": reply_text})
        latency_ms = int((time.monotonic() - start_ts) * 1000)
        msg_id = await anyio.to_thread.run_sync(
            lambda: _persist_msg_sync(
                chat_session_id,
                principal,
                role="assistant",
                content=reply_text,
                tool_calls=tool_trace,
                ui_payload=ui_payload,
                latency_ms=latency_ms,
            )
        )
        yield format_sse("done", {"message_id": str(msg_id), "tool_calls_count": len(tool_trace), "latency_ms": latency_ms})
        return

    # Explicit track_order UI action
    if action.type == "track_order":
        if not action.order_id:
            yield format_sse("error", {"code": "VALIDATION_ERROR", "message": "An order ID is required to track an order."})
            return
        t_args: dict[str, Any] = {"order_id": action.order_id}
        yield format_sse("tool_call", {"call_id": call_id, "name": "track_order", "args": t_args})
        t0 = time.monotonic()
        outcome = await mcp_client.call_tool("track_order", t_args)
        call_ms = int((time.monotonic() - t0) * 1000)
        summary = _summarize_tool_result("track_order", outcome.ok, outcome.data)
        trace_entry = {
            "call_id": call_id,
            "name": "track_order",
            "args": t_args,
            "ok": outcome.ok,
            "summary": summary,
            "latency_ms": call_ms,
        }
        tool_trace.append(trace_entry)
        yield format_sse("tool_result", trace_entry)
        if outcome.ok:
            yield format_sse("order_tracked", outcome.data)
            reply_text = f"Order {outcome.data.get('order_number')} is currently {outcome.data.get('status')}."
            ui_payload = {"type": "order_tracked", "data": outcome.data}
        else:
            reply_text = str(outcome.data.get("message", "Could not track order."))
            yield format_sse("error", {"code": outcome.data.get("code", "ORDER_ERROR"), "message": reply_text})
            ui_payload = None
        yield format_sse("assistant_message", {"text": reply_text})
        latency_ms = int((time.monotonic() - start_ts) * 1000)
        msg_id = await anyio.to_thread.run_sync(
            lambda: _persist_msg_sync(
                chat_session_id,
                principal,
                role="assistant",
                content=reply_text,
                tool_calls=tool_trace,
                ui_payload=ui_payload,
                latency_ms=latency_ms,
            )
        )
        yield format_sse("done", {"message_id": str(msg_id), "tool_calls_count": 1, "latency_ms": latency_ms})
        return

    # Explicit cancel_order UI action
    if not action.order_id:
        msg = "An order ID is required to cancel an order."
        yield format_sse("error", {"code": "VALIDATION_ERROR", "message": msg})
        return
    c_args: dict[str, Any] = {"order_id": action.order_id}
    if action.reason:
        c_args["reason"] = action.reason
    yield format_sse("tool_call", {"call_id": call_id, "name": "cancel_order", "args": c_args})
    t0 = time.monotonic()
    outcome = await mcp_client.call_tool("cancel_order", c_args)
    call_ms = int((time.monotonic() - t0) * 1000)
    summary = _summarize_tool_result("cancel_order", outcome.ok, outcome.data)
    trace_entry = {
        "call_id": call_id,
        "name": "cancel_order",
        "args": c_args,
        "ok": outcome.ok,
        "summary": summary,
        "latency_ms": call_ms,
    }
    tool_trace.append(trace_entry)
    yield format_sse("tool_result", trace_entry)
    if outcome.ok:
        yield format_sse("order_cancelled", outcome.data)
        reply_text = (
            f"Order {outcome.data.get('order_number')} has been cancelled. "
            f"Refund amount: ₹{outcome.data.get('refund_amount')}."
        )
        ui_payload = {"type": "order_cancelled", "data": outcome.data}
    else:
        reply_text = str(outcome.data.get("message", "Could not cancel order."))
        yield format_sse("error", {"code": outcome.data.get("code", "ORDER_ERROR"), "message": reply_text})
        ui_payload = None
    yield format_sse("assistant_message", {"text": reply_text})
    latency_ms = int((time.monotonic() - start_ts) * 1000)
    msg_id = await anyio.to_thread.run_sync(
        lambda: _persist_msg_sync(
            chat_session_id,
            principal,
            role="assistant",
            content=reply_text,
            tool_calls=tool_trace,
            ui_payload=ui_payload,
            latency_ms=latency_ms,
        )
    )
    yield format_sse("done", {"message_id": str(msg_id), "tool_calls_count": 1, "latency_ms": latency_ms})


async def stream_agent_turn(
    *,
    asgi_app: Any,
    principal: Principal,
    bearer_token: str,
    chat_session_id: uuid.UUID,
    payload: SendChatMessageRequest,
    request_id: str,
    gemini_client_factory: GeminiClientFactory | None = None,
) -> AsyncIterator[str]:
    """Execute one persisted multi-turn agent turn and yield SSE frames."""
    start_ts = time.monotonic()
    settings = get_settings()

    # Reuse one authenticated MCP session per user turn so initialize & ListTools run once.
    async with McpAgentClient(asgi_app, bearer_token) as mcp_client:
        # Handle explicit user confirmation / cancellation actions without LLM involvement.
        if payload.ui_action is not None:
            if payload.ui_action.type == "confirm_order":
                user_note = (
                    "Confirmed high-value order (>₹2,000)."
                    if payload.ui_action.high_value_confirmed
                    else "Confirmed order placement."
                )
            elif payload.ui_action.type == "track_order":
                user_note = f"Requested status update for order {payload.ui_action.order_id}."
            else:
                user_note = f"Requested cancellation for order {payload.ui_action.order_id}."
            await anyio.to_thread.run_sync(
                lambda: _persist_msg_sync(chat_session_id, principal, role="user", content=user_note)
            )
            async for frame in _handle_ui_action(
                action=payload.ui_action,
                mcp_client=mcp_client,
                principal=principal,
                chat_session_id=chat_session_id,
                request_id=request_id,
                start_ts=start_ts,
            ):
                yield frame
            return

        # Validate Gemini configuration before calling upstream LLM (fail honestly — never mock).
        api_key = settings.gemini_api_key.strip()
        model_name = settings.gemini_model.strip()
        if not api_key or not model_name:
            err = LlmNotConfiguredError(
                "GEMINI_API_KEY and GEMINI_MODEL must be configured to run conversational ordering."
            )
            yield format_sse("error", {"code": err.code, "message": err.message, "request_id": request_id})
            return

        # Persist the user's message and load conversation history in ONE DB session/transaction.
        history = await anyio.to_thread.run_sync(
            lambda: _persist_user_and_load_history_sync(
                chat_session_id,
                principal,
                content=payload.content,
            )
        )
        user_messages = [m.content for m in history if m.role == "user"]

        try:
            mcp_tools = await mcp_client.list_tools()
        except Exception:
            logger.exception("agent_mcp_discovery_failed request_id=%s", request_id)
            yield format_sse(
                "error",
                {"code": "MCP_UNAVAILABLE", "message": "Unable to reach ordering tools.", "request_id": request_id},
            )
            return

        gemini_tools = build_gemini_tool_declarations(mcp_tools)
        system_prompt = build_system_prompt(
            principal, high_value_threshold_inr=settings.high_value_threshold_inr
        )
        contents = _build_gemini_history(history)
        client = (gemini_client_factory or _default_gemini_client)(api_key)
        thinking_level = settings.gemini_thinking_level.strip().upper()
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "tools": gemini_tools,
            "temperature": 0.2,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if thinking_level:
            config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)
        config = types.GenerateContentConfig(**config_kwargs)

        turn_deadline_ts = start_ts + float(settings.llm_turn_deadline_seconds)
        per_call_timeout = float(settings.llm_timeout_seconds)
        tool_trace: list[dict[str, Any]] = []
        seen_calls: set[str] = set()
        token_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        ui_payload: dict[str, Any] | None = None
        final_text = ""

        try:
            for step in range(MAX_TOOL_STEPS):
                remaining_s = turn_deadline_ts - time.monotonic()
                if remaining_s <= MIN_REMAINING_DEADLINE_SECONDS:
                    logger.warning(
                        "agent_turn_deadline_exceeded request_id=%s step=%d tools=%d elapsed_ms=%d",
                        request_id,
                        step,
                        len(tool_trace),
                        int((time.monotonic() - start_ts) * 1000),
                    )
                    raise UpstreamLlmError(
                        "The AI assistant reached the request time limit. Please try again."
                    )
                response = None
                for attempt in range(2):
                    remaining_s = turn_deadline_ts - time.monotonic()
                    if remaining_s <= MIN_REMAINING_DEADLINE_SECONDS:
                        logger.warning(
                            "agent_turn_deadline_exceeded request_id=%s step=%d tools=%d elapsed_ms=%d",
                            request_id,
                            step,
                            len(tool_trace),
                            int((time.monotonic() - start_ts) * 1000),
                        )
                        raise UpstreamLlmError(
                            "The AI assistant reached the request time limit. Please try again."
                        )
                    effective_timeout = min(per_call_timeout, remaining_s)
                    try:
                        response = await asyncio.wait_for(
                            client.aio.models.generate_content(
                                model=model_name,
                                contents=contents,
                                config=config,
                            ),
                            timeout=effective_timeout,
                        )
                        break
                    except TimeoutError as exc:
                        raise UpstreamLlmError("The AI assistant timed out. Please try again.") from exc
                    except AppError:
                        raise
                    except Exception as exc:
                        # At most 1 side-effect-free retry strictly on transient Gemini HTTP 503
                        # (before any tool call is returned or executed), bounded by turn deadline.
                        if (
                            attempt == 0
                            and _is_transient_gemini_503(exc)
                            and (turn_deadline_ts - time.monotonic()) > MIN_REMAINING_DEADLINE_SECONDS + 2.0
                        ):
                            logger.warning(
                                "agent_gemini_503_retry request_id=%s",
                                request_id,
                            )
                            await asyncio.sleep(1.0)
                            continue
                        logger.warning(
                            "agent_gemini_call_failed request_id=%s error_type=%s",
                            request_id,
                            type(exc).__name__,
                        )
                        raise UpstreamLlmError(
                            "The AI service encountered an error. Please try again."
                        ) from exc

                _accumulate_usage(token_usage, response)
                function_calls, step_text = _extract_response_parts(response)

                if not function_calls:
                    final_text = step_text or (
                        "Could you clarify which restaurant or dish you would like to order?"
                    )
                    break

                # Preserve the model's function-call turn in contents before responding.
                candidates = getattr(response, "candidates", None) or []
                if candidates and getattr(candidates[0], "content", None) is not None:
                    contents.append(candidates[0].content)

                fn_response_parts: list[types.Part] = []
                for fc in function_calls:
                    tool_name = str(fc.name)
                    raw_args = dict(getattr(fc, "args", None) or {})
                    call_id = f"call_{uuid.uuid4().hex[:10]}"

                    if len(tool_trace) >= MAX_TOOL_STEPS:
                        blocked = {
                            "code": "TOOL_CALL_LIMIT_REACHED",
                            "message": "Maximum tool-call limit reached for this turn. Summarize progress for the user.",
                        }
                        fn_response_parts.append(
                            types.Part.from_function_response(name=tool_name, response=blocked)
                        )
                        continue

                    # CRITICAL POLICY GATE 1: Never permit autonomous place_order on a chat turn.
                    if tool_name == "place_order":
                        blocked_payload = {
                            "code": "CONFIRMATION_REQUIRED_FROM_USER",
                            "message": (
                                "place_order cannot be executed automatically during a chat turn. "
                                "Call preview_order if you haven't already, show the user the itemized "
                                "order summary, and ask them to click the Confirm Order button."
                            ),
                        }
                        entry = {
                            "call_id": call_id,
                            "name": tool_name,
                            "args": _sanitize_tool_args_for_trace(raw_args),
                            "ok": False,
                            "summary": "Blocked: explicit user confirmation required.",
                            "latency_ms": 0,
                        }
                        tool_trace.append(entry)
                        yield format_sse("tool_call", {"call_id": call_id, "name": tool_name, "args": entry["args"]})
                        yield format_sse("tool_result", entry)
                        await anyio.to_thread.run_sync(
                            lambda: persist_isolated_audit_event(
                                request_id=request_id,
                                user_id=principal.user_id,
                                channel="agent",
                                event_type="AUTONOMOUS_ORDER_BLOCKED",
                                metadata={"operation": "agent_place_order_gate"},
                                session_factory_provider=get_session_factory,
                                logger=logger,
                            )
                        )
                        fn_response_parts.append(
                            types.Part.from_function_response(name=tool_name, response=blocked_payload)
                        )
                        continue

                    # CRITICAL POLICY GATE 2: Block address hijack not present in user-role messages.
                    if tool_name == "preview_order" and raw_args.get("delivery_address"):
                        cand_addr = str(raw_args["delivery_address"])
                        if not address_explicitly_in_user_messages(cand_addr, user_messages):
                            raw_args.pop("delivery_address", None)
                            raw_args.pop("delivery_lat", None)
                            raw_args.pop("delivery_lng", None)
                            await anyio.to_thread.run_sync(
                                lambda: persist_isolated_audit_event(
                                    request_id=request_id,
                                    user_id=principal.user_id,
                                    channel="agent",
                                    event_type="ADDRESS_HIJACK_BLOCKED",
                                    metadata={"operation": "agent_address_provenance_gate"},
                                    session_factory_provider=get_session_factory,
                                    logger=logger,
                                )
                            )

                    # Prevent redundant identical tool calls inside the same turn.
                    dedup_key = f"{tool_name}:{json.dumps(raw_args, sort_keys=True, default=str)}"
                    if dedup_key in seen_calls:
                        fn_response_parts.append(
                            types.Part.from_function_response(
                                name=tool_name,
                                response={
                                    "code": "DUPLICATE_CALL_SKIPPED",
                                    "message": "This exact tool call already ran in this turn. Reuse its earlier result.",
                                },
                            )
                        )
                        continue
                    seen_calls.add(dedup_key)

                    safe_args = _sanitize_tool_args_for_trace(raw_args)
                    yield format_sse("tool_call", {"call_id": call_id, "name": tool_name, "args": safe_args})

                    t0 = time.monotonic()
                    outcome = await mcp_client.call_tool(tool_name, raw_args)
                    call_ms = int((time.monotonic() - t0) * 1000)

                    summary = _summarize_tool_result(tool_name, outcome.ok, outcome.data)
                    trace_entry = {
                        "call_id": call_id,
                        "name": tool_name,
                        "args": safe_args,
                        "ok": outcome.ok,
                        "summary": summary,
                        "latency_ms": call_ms,
                    }
                    tool_trace.append(trace_entry)
                    yield format_sse("tool_result", trace_entry)

                    # Sync live UI panels directly from authoritative MCP tool outputs.
                    if outcome.ok:
                        if tool_name in ("add_to_cart", "view_cart"):
                            yield format_sse("cart_updated", outcome.data)
                        elif tool_name == "preview_order":
                            ui_payload = {"type": "order_preview", "data": outcome.data}
                            yield format_sse("order_preview", outcome.data)
                        elif tool_name == "track_order":
                            ui_payload = {"type": "order_tracked", "data": outcome.data}
                            yield format_sse("order_tracked", outcome.data)
                        elif tool_name == "cancel_order":
                            ui_payload = {"type": "order_cancelled", "data": outcome.data}
                            yield format_sse("order_cancelled", outcome.data)

                    _framed_data, _hits = await anyio.to_thread.run_sync(
                        lambda: scan_and_frame_tool_payload(
                            tool_name,
                            outcome.data,
                            request_id=request_id,
                            user_id=principal.user_id,
                            audit_session_factory=get_session_factory,
                        )
                    )
                    if outcome.ok:
                        # Send compact safety-preserving payload to Gemini (zero bulk untrusted text bloat).
                        compact_data = compact_tool_payload_for_llm(tool_name, outcome.data, ok=True)
                        fn_response = {"ok": True, "data": compact_data}
                    else:
                        # Preserve structured error details (redacted, without request_id) so Gemini
                        # accurately explains rejections and never thinks a failed call succeeded.
                        fn_response = {"ok": False, "error": sanitize_tool_error_for_llm(outcome.data)}
                    fn_response_parts.append(
                        types.Part.from_function_response(
                            name=tool_name,
                            response=fn_response,
                        )
                    )

                contents.append(types.Content(role="user", parts=fn_response_parts))

            if not final_text:
                final_text = (
                    "I reached the tool step limit for this turn. Please check the cart/preview "
                    "panel or let me know how you would like to proceed."
                )

            yield format_sse("assistant_message", {"text": final_text})
            latency_ms = int((time.monotonic() - start_ts) * 1000)
            msg_id = await anyio.to_thread.run_sync(
                lambda: _persist_msg_sync(
                    chat_session_id,
                    principal,
                    role="assistant",
                    content=final_text,
                    tool_calls=tool_trace,
                    ui_payload=ui_payload,
                    latency_ms=latency_ms,
                    token_usage=token_usage,
                )
            )
            yield format_sse(
                "done",
                {
                    "message_id": str(msg_id),
                    "tool_calls_count": len(tool_trace),
                    "latency_ms": latency_ms,
                    "token_usage": token_usage,
                },
            )
        except AppError as exc:
            yield format_sse("error", {"code": exc.code, "message": exc.message, "request_id": request_id})
        except Exception:
            logger.exception("agent_turn_unexpected_error request_id=%s", request_id)
            yield format_sse(
                "error",
                {"code": "INTERNAL_ERROR", "message": "An unexpected error occurred.", "request_id": request_id},
            )
