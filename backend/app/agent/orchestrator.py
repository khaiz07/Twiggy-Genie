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
import re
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
from backend.app.services import chat_service, preference_service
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
        total = int(data.get("total_dishes", 0) or 0)
        qualifying = data.get("qualifying_dish_count")
        filtered_out = data.get("filtered_out_count")
        returned = data.get("returned_count")
        offset = int(data.get("offset", 0) or 0)
        has_more = bool(data.get("has_more", False))
        next_offset = data.get("next_offset")
        rid = rest.get("id", "")
        rname = rest.get("name", rid)
        if isinstance(qualifying, int) and isinstance(returned, int):
            scope = "qualifying" if data.get("qualifying_only") else "menu"
            range_txt = f"{offset + 1}-{offset + returned}" if returned > 0 else "0"
            extra = f", next_offset={next_offset}" if has_more and next_offset is not None else ""
            filt_txt = f", {filtered_out} filtered out" if isinstance(filtered_out, int) and filtered_out > 0 else ""
            return (
                f"Loaded {range_txt} ({returned} returned) {scope} dishes for {rname} ({rid}, {status}): "
                f"{qualifying} qualifying of {total} total{filt_txt}{extra}."
            )
        return f"Loaded {total} dishes for {rname} ({status})."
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


_DISH_ID_PATTERN = re.compile(r"\bD\d+\b")
_EXPLICIT_SWITCH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bclear\s+(?:my\s+|the\s+)?cart\b", re.I),
    re.compile(r"\breplace\s+(?:my\s+|the\s+)?cart\b", re.I),
    re.compile(r"\bswitch\s+(?:restaurants?|to\b)", re.I),
    re.compile(r"\bclear\s+and\s+add\b", re.I),
    re.compile(r"\bdiscard\s+(?:my\s+|the\s+)?cart\b", re.I),
    re.compile(r"\bempty\s+(?:my\s+|the\s+)?cart\b", re.I),
    re.compile(r"\bstart\s+a?\s*new\s+cart\b", re.I),
)


def user_explicitly_confirmed_cart_switch(text: str | None) -> bool:
    """Return True only when the user explicitly authorized clearing/switching restaurants.

    An ordinary 'yes', 'ok', or 'add pizza from Domino's' returns False so Genie can
    never silently wipe an existing restaurant's cart.
    """
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pat.search(text) for pat in _EXPLICIT_SWITCH_PATTERNS)


def _extract_menu_continuation_states(history: list[ChatMessage]) -> dict[str, dict[str, Any]]:
    """Derive exact per-restaurant menu pagination state strictly from persisted `tool_calls`.

    Never reads or trusts assistant prose messages for dish IDs, offsets, or counts.
    """
    states: dict[str, dict[str, Any]] = {}
    for msg in history:
        if msg.role != "assistant" or not isinstance(msg.tool_calls, list):
            continue
        for tc in msg.tool_calls:
            if not isinstance(tc, dict) or tc.get("name") != "get_menu" or not tc.get("ok"):
                continue
            meta = tc.get("menu_meta")
            if not isinstance(meta, dict):
                continue
            rid = str(meta.get("restaurant_id") or "").strip()
            if not rid:
                continue
            state = states.setdefault(
                rid,
                {
                    "restaurant_id": rid,
                    "displayed_dish_ids": [],
                    "total_dishes": None,
                    "qualifying_dish_count": None,
                    "filtered_out_count": None,
                    "unavailable_count": None,
                    "qualifying_only": False,
                    "last_offset": 0,
                    "last_limit": None,
                    "has_more": False,
                    "next_offset": None,
                    "menu_complete": False,
                },
            )
            seen = set(state["displayed_dish_ids"])
            for did in meta.get("dish_ids") or []:
                if isinstance(did, str) and did not in seen:
                    state["displayed_dish_ids"].append(did)
                    seen.add(did)
            state["total_dishes"] = meta.get("total_dishes", state["total_dishes"])
            state["qualifying_dish_count"] = meta.get(
                "qualifying_dish_count", state["qualifying_dish_count"]
            )
            state["filtered_out_count"] = meta.get("filtered_out_count", state["filtered_out_count"])
            state["unavailable_count"] = meta.get("unavailable_count", state["unavailable_count"])
            state["qualifying_only"] = bool(meta.get("qualifying_only", state["qualifying_only"]))
            state["last_offset"] = int(meta.get("offset") or 0)
            state["last_limit"] = meta.get("limit")
            state["has_more"] = bool(meta.get("has_more", False))
            state["next_offset"] = meta.get("next_offset")
            state["menu_complete"] = bool(meta.get("menu_complete", False))
    return states


def _build_menu_meta(
    data: dict[str, Any],
    *,
    prior_displayed_ids: list[str],
    duplicate_auto_corrected: bool = False,
) -> dict[str, Any]:
    rest = data.get("restaurant") or {}
    rid = str(rest.get("id") or "").strip()
    dishes = [d for d in (data.get("dishes") or []) if isinstance(d, dict) and isinstance(d.get("id"), str)]
    batch_ids = [str(d["id"]) for d in dishes]

    prior_set = set(prior_displayed_ids)
    cumulative: list[str] = list(prior_displayed_ids)
    seen = set(cumulative)
    new_ids: list[str] = []
    for did in batch_ids:
        if did not in seen:
            cumulative.append(did)
            seen.add(did)
        if did not in prior_set and did not in new_ids:
            new_ids.append(did)

    qualifying_only = bool(data.get("qualifying_only", False))
    has_more = bool(data.get("has_more", False))
    total_dishes = int(data.get("total_dishes", 0) or 0)
    qualifying_count = data.get("qualifying_dish_count")
    target_count = (
        int(qualifying_count)
        if qualifying_only and isinstance(qualifying_count, int)
        else total_dishes
    )
    menu_complete = (not has_more) and len(cumulative) >= target_count

    qualifying_prices = [
        int(d["price"])
        for d in dishes
        if isinstance(d.get("price"), (int, float))
        and not isinstance(d.get("price"), bool)
        and d.get("qualifies_for_profile") is not False
    ]
    has_jain_dish = any(
        d.get("jain_friendly") is True and d.get("qualifies_for_profile") is not False
        for d in dishes
    )
    has_mild_option = any(
        isinstance(d.get("spice_level"), int)
        and not isinstance(d.get("spice_level"), bool)
        and int(d["spice_level"]) <= 1
        and d.get("qualifies_for_profile") is not False
        for d in dishes
    )

    return {
        "restaurant_id": rid,
        "restaurant_name": rest.get("name", rid),
        "is_open": bool(rest.get("is_open", True)),
        "orderable": bool(rest.get("orderable", rest.get("is_open", True))),
        "dish_ids": batch_ids,
        "new_dish_ids": new_ids,
        "displayed_dish_ids": cumulative,
        "total_dishes": total_dishes,
        "qualifying_dish_count": qualifying_count,
        "filtered_out_count": data.get("filtered_out_count"),
        "unavailable_count": data.get("unavailable_count"),
        "offset": int(data.get("offset") or 0),
        "limit": data.get("limit"),
        "qualifying_only": qualifying_only,
        "has_more": has_more,
        "next_offset": data.get("next_offset"),
        "menu_complete": menu_complete,
        "duplicate_auto_corrected": duplicate_auto_corrected,
        "has_jain_dish": has_jain_dish,
        "has_mild_option": has_mild_option,
        "min_qualifying_price": min(qualifying_prices) if qualifying_prices else None,
        "max_qualifying_price": max(qualifying_prices) if qualifying_prices else None,
    }


def _dish_id_order_index(dish_id: str) -> tuple[int, int, str]:
    digits = "".join(ch for ch in dish_id if ch.isdigit())
    return (0, int(digits), dish_id) if digits else (1, 0, dish_id)


def format_authoritative_menu_batch(
    data: dict[str, Any],
    *,
    menu_meta: dict[str, Any],
) -> str:
    """Format a deterministic, zero-hallucination menu batch directly from MCP output."""
    rest = data.get("restaurant") or {}
    rname = rest.get("name") or menu_meta.get("restaurant_name") or menu_meta.get("restaurant_id")
    rid = rest.get("id") or menu_meta.get("restaurant_id")
    dishes = sorted(
        [d for d in (data.get("dishes") or []) if isinstance(d, dict) and isinstance(d.get("id"), str)],
        key=lambda d: _dish_id_order_index(str(d["id"])),
    )
    total = int(menu_meta.get("total_dishes") or 0)
    qualifying = menu_meta.get("qualifying_dish_count")
    filtered_out = int(menu_meta.get("filtered_out_count") or 0)
    unavailable = int(menu_meta.get("unavailable_count") or 0)
    offset = int(menu_meta.get("offset") or 0)
    qualifying_only = bool(menu_meta.get("qualifying_only", False))
    has_more = bool(menu_meta.get("has_more", False))
    next_offset = menu_meta.get("next_offset")
    menu_complete = bool(menu_meta.get("menu_complete", False))

    scope_label = "qualifying" if qualifying_only else "menu"
    target_total = int(qualifying) if qualifying_only and isinstance(qualifying, int) else total
    if not dishes:
        return (
            f"No additional {scope_label} dishes remain for **{rname}** ({rid}). "
            f"({qualifying if qualifying is not None else total} qualifying of {total} total"
            f"{f', {filtered_out} filtered out by your profile' if filtered_out else ''}.)"
        )

    start_num = offset + 1
    end_num = offset + len(dishes)
    lines: list[str] = [
        f"Here are dishes **{start_num}–{end_num} of {target_total}** {scope_label} items at **{rname}** ({rid}):"
    ]
    for idx, dish in enumerate(dishes, start=start_num):
        tags: list[str] = [str(dish.get("veg_type", ""))]
        if dish.get("jain_friendly"):
            tags.append("Jain-friendly")
        allergens = dish.get("allergens") or []
        alg_text = f" · Allergens: {', '.join(allergens)}" if allergens else ""
        eta = dish.get("estimated_eta_minutes")
        eta_text = f", ETA ~{eta} min" if eta is not None else ""
        lines.append(
            f"{idx}. **{dish.get('name')}** (`{dish.get('id')}`) — ₹{dish.get('price')} "
            f"({', '.join(t for t in tags if t)}{eta_text}, prep {dish.get('prep_minutes')}m{alg_text})"
        )

    meta_bits = [f"{total} total menu items"]
    if isinstance(qualifying, int):
        meta_bits.append(f"{qualifying} qualifying for your profile")
    if filtered_out > 0:
        meta_bits.append(f"{filtered_out} filtered out")
    if unavailable > 0:
        meta_bits.append(f"{unavailable} unavailable (restaurant closed)")
    lines.append("")
    lines.append(f"*{' · '.join(meta_bits)}.*")

    if has_more and next_offset is not None:
        lines.append(
            f"Showing {start_num}–{end_num} of {target_total} {scope_label} dishes. "
            "Say **show more** for the next batch or **show all** to view the rest."
        )
    elif menu_complete:
        lines.append(f"All **{target_total}** {scope_label} dishes have now been displayed.")
    return "\n".join(lines)


def reconcile_menu_reply_with_authoritative_data(
    reply_text: str,
    *,
    latest_menu_data: dict[str, Any],
    latest_menu_meta: dict[str, Any],
    prior_displayed_ids: list[str],
) -> tuple[str, bool]:
    """Verify Gemini's reply against authoritative MCP `get_menu` output.

    If the LLM repeated a previously displayed dish ID, cited any dish ID absent
    from the authoritative batch (e.g. a nonveg dish leaking into a veg batch),
    or scrambled ascending ID order, replace with the exact deterministic batch.
    """
    mentioned = _DISH_ID_PATTERN.findall(reply_text or "")
    if not mentioned:
        return reply_text, False

    batch_ids = [str(d) for d in (latest_menu_meta.get("dish_ids") or [])]
    batch_set = set(batch_ids)
    prior_set = set(prior_displayed_ids)

    repeated_prior = any(did in prior_set and did not in batch_set for did in mentioned)
    invalid_or_disqualified = any(did not in batch_set for did in mentioned)
    dup_in_reply = len(mentioned) != len(set(mentioned))

    # Preserve order check strictly over distinct mentioned IDs present in this batch.
    mentioned_batch_seq = [did for did in mentioned if did in batch_set]
    expected_pos = {did: idx for idx, did in enumerate(batch_ids)}
    out_of_order = [expected_pos[did] for did in mentioned_batch_seq] != sorted(
        expected_pos[did] for did in mentioned_batch_seq
    )

    if repeated_prior or invalid_or_disqualified or dup_in_reply or out_of_order:
        return (
            format_authoritative_menu_batch(latest_menu_data, menu_meta=latest_menu_meta),
            True,
        )
    return reply_text, False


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
            if isinstance(msg.tool_calls, list):
                for tc in msg.tool_calls:
                    if isinstance(tc, dict) and tc.get("name") == "get_menu" and tc.get("ok"):
                        tc_args = tc.get("args") or {}
                        tc_summary = tc.get("summary") or ""
                        tc_meta = tc.get("menu_meta") or {}
                        disp_ids = tc_meta.get("displayed_dish_ids") or tc_meta.get("dish_ids") or []
                        ids_note = f", displayed_dish_ids={disp_ids}" if disp_ids else ""
                        next_off = tc_meta.get("next_offset")
                        has_more = tc_meta.get("has_more")
                        comp = tc_meta.get("menu_complete")
                        ctx_notes.append(
                            f"[Previous menu lookup: restaurant_id={tc_meta.get('restaurant_id') or tc_args.get('restaurant_id')}, "
                            f"offset={tc_meta.get('offset', tc_args.get('offset', 0))}, "
                            f"limit={tc_meta.get('limit', tc_args.get('limit'))}, "
                            f"qualifying_only={tc_meta.get('qualifying_only', tc_args.get('qualifying_only', False))}, "
                            f"has_more={has_more}, next_offset={next_off}, menu_complete={comp}{ids_note} | {tc_summary}]"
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


def _load_preference_memory_sync(
    principal: Principal,
    *,
    restaurant_id: str | None = None,
    restaurant_query: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    with factory() as db:
        result = preference_service.get_user_preference_memory(
            db,
            principal,
            restaurant_id=restaurant_id,
            restaurant_query=restaurant_query,
        )
        return result.to_dict()


def _format_preference_memory_context(memory: dict[str, Any]) -> str:
    """Compact user-scoped preference context appended to system instruction for usual-order turns."""
    slim_dishes = [
        {
            "dish_id": d.get("dish_id"),
            "dish_name": d.get("dish_name"),
            "restaurant_id": d.get("restaurant_id"),
            "restaurant_name": d.get("restaurant_name"),
            "order_count": d.get("order_count"),
            "delivered_count": d.get("delivered_count"),
            "last_quantity": d.get("last_quantity"),
            "historical_unit_price": d.get("historical_unit_price"),
            "current_price": d.get("current_price"),
            "price_changed": d.get("price_changed"),
            "restaurant_is_open": d.get("restaurant_is_open"),
            "dish_available": d.get("dish_available"),
            "veg_type": d.get("veg_type"),
            "jain_friendly": d.get("jain_friendly"),
            "allergens": d.get("allergens"),
            "estimated_eta_minutes": d.get("estimated_eta_minutes"),
            "eligible_to_add": d.get("eligible_to_add"),
            "blocked_reasons": d.get("blocked_reasons"),
            "reason_summary": d.get("reason_summary"),
        }
        for d in (memory.get("recommended_dishes") or [])[:5]
    ]
    compact = {
        "has_history": memory.get("has_history"),
        "total_qualifying_orders": memory.get("total_qualifying_orders"),
        "target_restaurant_id": memory.get("target_restaurant_id"),
        "target_restaurant_name": memory.get("target_restaurant_name"),
        "target_restaurant_is_open": memory.get("target_restaurant_is_open"),
        "is_ambiguous": memory.get("is_ambiguous"),
        "ambiguity_reason": memory.get("ambiguity_reason"),
        "recommended_dishes": slim_dishes,
        "repeated_combos": memory.get("repeated_combos") or [],
        "safe_alternatives": memory.get("safe_alternatives") or [],
        "requires_user_approval": True,
        "summary": memory.get("summary"),
    }
    return (
        "\n\n[AUTHENTICATED_PAST_ORDER_MEMORY — USER-SCOPED, READ-ONLY, ALREADY VALIDATED]\n"
        f"{json.dumps(compact, ensure_ascii=False)}\n"
        "[/AUTHENTICATED_PAST_ORDER_MEMORY]"
    )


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


def _extract_provider_http_status(exc: Exception) -> int | None:
    """Safely extract an HTTP status code (100..599) without touching messages or headers."""
    candidates: list[Any] = []
    if isinstance(exc, genai_errors.APIError):
        candidates.append(getattr(exc, "code", None))
    candidates.append(getattr(exc, "status_code", None))
    resp = getattr(exc, "response", None)
    if resp is not None:
        candidates.append(getattr(resp, "status_code", None))
    for value in candidates:
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    return None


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
        menu_states = _extract_menu_continuation_states(history)
        usual_query = preference_service.is_usual_order_query(payload.content)
        preference_ui_payload: dict[str, Any] | None = None
        if usual_query:
            rest_hint = preference_service.extract_restaurant_hint(payload.content)
            inferred_rid: str | None = None
            rest_query: str | None = None
            if rest_hint:
                if rest_hint.upper().startswith("R") and rest_hint[1:].isdigit():
                    inferred_rid = rest_hint.upper()
                else:
                    rest_query = rest_hint
            elif len(menu_states) == 1:
                inferred_rid = next(iter(menu_states.keys()))
            try:
                pref_data = await anyio.to_thread.run_sync(
                    lambda: _load_preference_memory_sync(
                        principal,
                        restaurant_id=inferred_rid,
                        restaurant_query=rest_query,
                    )
                )
                system_prompt += _format_preference_memory_context(pref_data)
                preference_ui_payload = {"type": "preference_memory", "data": pref_data}
            except Exception:
                logger.warning("agent_preference_memory_unavailable request_id=%s", request_id)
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
        latest_menu_turn: dict[str, Any] | None = None
        ui_payload: dict[str, Any] | None = preference_ui_payload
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
                        http_status = _extract_provider_http_status(exc)
                        logger.warning(
                            "agent_gemini_call_failed request_id=%s error_type=%s http_status=%s",
                            request_id,
                            type(exc).__name__,
                            http_status if http_status is not None else "unknown",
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

                    # CRITICAL POLICY GATE 3: Never auto-add a remembered dish on a "my usual" lookup turn.
                    if usual_query and tool_name == "add_to_cart":
                        blocked_add = {
                            "code": "USER_APPROVAL_REQUIRED_FOR_USUAL",
                            "message": (
                                "Do not add remembered dishes automatically on a 'my usual' query. "
                                "Present the validated recommendation(s) from AUTHENTICATED_PAST_ORDER_MEMORY "
                                "and ask the user to explicitly approve adding to cart."
                            ),
                        }
                        entry = {
                            "call_id": call_id,
                            "name": tool_name,
                            "args": _sanitize_tool_args_for_trace(raw_args),
                            "ok": False,
                            "summary": "Blocked: explicit user approval required before adding usual dish.",
                            "latency_ms": 0,
                        }
                        tool_trace.append(entry)
                        yield format_sse("tool_call", {"call_id": call_id, "name": tool_name, "args": entry["args"]})
                        yield format_sse("tool_result", entry)
                        fn_response_parts.append(
                            types.Part.from_function_response(name=tool_name, response=blocked_add)
                        )
                        continue

                    # CRITICAL POLICY GATE 4: Never allow silent cross-restaurant replacement.
                    # Plain "yes" or "add X from Y" does not authorize clearing an existing cart.
                    if (
                        tool_name == "add_to_cart"
                        and raw_args.get("replace_cart") is True
                        and not user_explicitly_confirmed_cart_switch(payload.content)
                    ):
                        raw_args["replace_cart"] = False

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

                    # Deterministic Menu Continuation Guard:
                    # Never mix filtered and unfiltered offsets when continuing a restaurant menu.
                    prior_menu_state: dict[str, Any] | None = None
                    prior_displayed_ids: list[str] = []
                    duplicate_auto_corrected = False
                    if tool_name == "get_menu":
                        req_rid = str(raw_args.get("restaurant_id") or "").strip()
                        prior_menu_state = menu_states.get(req_rid)
                        if prior_menu_state is not None:
                            prior_displayed_ids = list(prior_menu_state.get("displayed_dish_ids") or [])
                            if (
                                prior_menu_state.get("qualifying_only") is True
                                and raw_args.get("qualifying_only") is False
                            ):
                                raw_args["qualifying_only"] = True
                            if (
                                prior_menu_state.get("has_more") is True
                                and prior_menu_state.get("next_offset") is not None
                                and int(raw_args.get("offset") or 0) == 0
                                and raw_args.get("limit") is not None
                            ):
                                raw_args["offset"] = int(prior_menu_state["next_offset"])
                                duplicate_auto_corrected = True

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

                    # If a paginated continuation batch still overlaps previously shown dishes,
                    # deterministically advance once to the authoritative `next_offset`.
                    if tool_name == "get_menu" and outcome.ok and prior_menu_state is not None:
                        returned_ids = [
                            str(d.get("id"))
                            for d in (outcome.data.get("dishes") or [])
                            if isinstance(d, dict) and isinstance(d.get("id"), str)
                        ]
                        prior_set = set(prior_displayed_ids)
                        has_overlap = any(did in prior_set for did in returned_ids)
                        next_off = prior_menu_state.get("next_offset")
                        if (
                            has_overlap
                            and prior_menu_state.get("has_more") is True
                            and isinstance(next_off, int)
                            and next_off != int(raw_args.get("offset") or 0)
                        ):
                            retry_args = dict(raw_args)
                            retry_args["offset"] = next_off
                            retry_args["qualifying_only"] = bool(
                                prior_menu_state.get("qualifying_only", retry_args.get("qualifying_only", False))
                            )
                            retry_outcome = await mcp_client.call_tool("get_menu", retry_args)
                            if retry_outcome.ok:
                                outcome = retry_outcome
                                raw_args = retry_args
                                safe_args = _sanitize_tool_args_for_trace(raw_args)
                                duplicate_auto_corrected = True

                    menu_meta: dict[str, Any] | None = None
                    if tool_name == "get_menu" and outcome.ok:
                        menu_meta = _build_menu_meta(
                            outcome.data,
                            prior_displayed_ids=prior_displayed_ids,
                            duplicate_auto_corrected=duplicate_auto_corrected,
                        )
                        rid_key = menu_meta["restaurant_id"]
                        if rid_key:
                            menu_states[rid_key] = menu_meta
                        latest_menu_turn = {
                            "data": outcome.data,
                            "meta": menu_meta,
                            "prior_displayed_ids": prior_displayed_ids,
                        }

                    summary = _summarize_tool_result(tool_name, outcome.ok, outcome.data)
                    trace_entry: dict[str, Any] = {
                        "call_id": call_id,
                        "name": tool_name,
                        "args": safe_args,
                        "ok": outcome.ok,
                        "summary": summary,
                        "latency_ms": call_ms,
                    }
                    if menu_meta is not None:
                        trace_entry["menu_meta"] = menu_meta
                    if tool_name == "search_restaurants" and outcome.ok:
                        raw_items = [
                            i
                            for i in (outcome.data.get("items") or [])
                            if isinstance(i, dict) and i.get("is_open") is True
                        ]
                        trace_entry["search_meta"] = {
                            "city_used": outcome.data.get("city_used"),
                            "total": int(outcome.data.get("total") or 0),
                            "restaurants": [
                                {
                                    "id": i.get("id"),
                                    "name": i.get("name"),
                                    "cuisine": i.get("cuisine"),
                                    "min_price": i.get("min_price"),
                                    "estimated_eta_minutes": i.get("estimated_eta_minutes"),
                                    "is_open": True,
                                }
                                for i in raw_items[:3]
                            ],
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
                    elif (
                        tool_name == "add_to_cart"
                        and isinstance(outcome.data, dict)
                        and outcome.data.get("code") == "CART_RESTAURANT_CONFLICT"
                    ):
                        conflict_details = dict(outcome.data.get("details") or {})
                        conflict_payload = {
                            "code": "CART_RESTAURANT_CONFLICT",
                            "message": str(
                                outcome.data.get(
                                    "message",
                                    "Your cart already contains items from another restaurant.",
                                )
                            ),
                            "current_restaurant_id": conflict_details.get("current_restaurant_id"),
                            "current_restaurant_name": conflict_details.get("current_restaurant_name")
                            or conflict_details.get("current_restaurant_id")
                            or "your current restaurant",
                            "requested_restaurant_id": conflict_details.get("requested_restaurant_id"),
                            "requested_restaurant_name": conflict_details.get("requested_restaurant_name")
                            or conflict_details.get("requested_restaurant_id")
                            or "the new restaurant",
                            "dish_id": conflict_details.get("dish_id") or raw_args.get("dish_id"),
                            "dish_name": conflict_details.get("dish_name"),
                            "quantity": int(
                                conflict_details.get("requested_quantity")
                                or raw_args.get("quantity")
                                or 1
                            ),
                        }
                        ui_payload = {"type": "cart_conflict", "data": conflict_payload}
                        yield format_sse("restaurant_switch_required", conflict_payload)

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
                        if tool_name == "get_menu" and menu_meta is not None and isinstance(compact_data, dict):
                            compact_data["displayed_dish_ids_previously"] = prior_displayed_ids
                            compact_data["new_dish_ids"] = menu_meta["new_dish_ids"]
                            compact_data["total_unique_displayed"] = len(menu_meta["displayed_dish_ids"])
                            compact_data["menu_complete"] = menu_meta["menu_complete"]
                            compact_data["duplicate_auto_corrected"] = duplicate_auto_corrected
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

            # Reconcile any hallucinated, duplicated, disqualified, or out-of-order dish IDs
            # against the authoritative MCP `get_menu` payload from this turn.
            if latest_menu_turn is not None:
                final_text, reconciled = reconcile_menu_reply_with_authoritative_data(
                    final_text,
                    latest_menu_data=latest_menu_turn["data"],
                    latest_menu_meta=latest_menu_turn["meta"],
                    prior_displayed_ids=latest_menu_turn["prior_displayed_ids"],
                )
                if reconciled:
                    logger.warning(
                        "agent_menu_reply_reconciled request_id=%s restaurant_id=%s",
                        request_id,
                        latest_menu_turn["meta"].get("restaurant_id"),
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
