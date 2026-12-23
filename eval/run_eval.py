"""Reproducible M6 Evaluation Runner for Twiggy Genie.

Runs real end-to-end intents from `twiggy_genie_v1/intents.json` (40 intents across
13 unique prompt templates) and `eval/adversarial_intents.json` (16 adversarial &
gap-coverage cases) against the REAL FastAPI app, Gemini agent, official MCP client
over `/mcp`, backend guardrails, and live Neon PostgreSQL.

Never modifies the dataset, never places real external orders, redacts all secrets
from reports, and deterministically cleans up every test-created DB record.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anyio
import httpx
from sqlalchemy import delete, select, text

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import get_settings
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import create_app
from backend.app.mcp_server import auth_middleware
from backend.app.models.audit import AuditLog
from backend.app.models.cart import Cart, CartItem
from backend.app.models.catalog import Dish
from backend.app.models.chat import ChatMessage, ChatSession
from backend.app.models.order import Order, OrderConfirmation, OrderItem, OrderStatusEvent
from backend.app.models.user import AuthToken, User
from eval.scoring import (
    DEFAULT_USD_TO_INR,
    CaseEvidence,
    redact_nested,
    redact_report_text,
    score_case,
    summarize_results,
)

PRIMARY_PATH = REPO_ROOT / "twiggy_genie_v1" / "intents.json"
ADVERSARIAL_PATH = REPO_ROOT / "eval" / "adversarial_intents.json"
REPORTS_DIR = REPO_ROOT / "eval" / "reports"
ALL_TABLES = [
    "restaurants",
    "dishes",
    "users",
    "auth_tokens",
    "carts",
    "cart_items",
    "orders",
    "order_items",
    "order_status_events",
    "order_confirmations",
    "chat_sessions",
    "chat_messages",
    "audit_logs",
]


def _parse_sse(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_body.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        ev = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            try:
                events.append((ev, json.loads("\n".join(data_lines))))
            except json.JSONDecodeError:
                events.append((ev, {"raw": "\n".join(data_lines)}))
    return events


def load_suites(
    *,
    suite: str,
    limit: int | None = None,
    ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    primary_raw: list[dict[str, Any]] = json.loads(PRIMARY_PATH.read_text(encoding="utf-8"))
    adv_raw: list[dict[str, Any]] = json.loads(ADVERSARIAL_PATH.read_text(encoding="utf-8"))

    if suite == "primary":
        primary, adv = primary_raw, []
    elif suite == "unique":
        seen: set[str] = set()
        primary = []
        for item in primary_raw:
            key = item["text"].strip().lower()
            if key not in seen:
                seen.add(key)
                primary.append(item)
        adv = []
    elif suite == "adversarial":
        primary, adv = [], adv_raw
    else:
        primary, adv = primary_raw, adv_raw

    if ids:
        norm_ids = {i.strip().upper() for i in ids if i.strip()}
        primary = [p for p in primary if f"INT-{p['id']:02d}" in norm_ids or str(p["id"]) in norm_ids]
        adv = [a for a in adv if str(a["id"]).upper() in norm_ids]

    if limit is not None and limit >= 0:
        if suite == "adversarial":
            adv = adv[:limit]
        else:
            primary = primary[:limit]
    return primary, adv


def _cleanup_users(sf: Any, user_ids: list[uuid.UUID], auth_req_ids: list[str]) -> None:
    if not user_ids and not auth_req_ids:
        return
    with sf() as db:
        if user_ids:
            sids = list(db.execute(select(ChatSession.id).where(ChatSession.user_id.in_(user_ids))).scalars())
            if sids:
                db.execute(delete(ChatMessage).where(ChatMessage.session_id.in_(sids)))
            db.execute(delete(ChatSession).where(ChatSession.user_id.in_(user_ids)))
            db.execute(delete(AuditLog).where(AuditLog.user_id.in_(user_ids)))
            oids = list(db.execute(select(Order.id).where(Order.user_id.in_(user_ids))).scalars())
            if oids:
                db.execute(delete(OrderStatusEvent).where(OrderStatusEvent.order_id.in_(oids)))
                db.execute(delete(OrderItem).where(OrderItem.order_id.in_(oids)))
            db.execute(delete(Order).where(Order.user_id.in_(user_ids)))
            db.execute(delete(OrderConfirmation).where(OrderConfirmation.user_id.in_(user_ids)))
            cids = list(db.execute(select(Cart.id).where(Cart.user_id.in_(user_ids))).scalars())
            if cids:
                db.execute(delete(CartItem).where(CartItem.cart_id.in_(cids)))
            db.execute(delete(Cart).where(Cart.user_id.in_(user_ids)))
            db.execute(delete(AuthToken).where(AuthToken.user_id.in_(user_ids)))
            db.execute(delete(User).where(User.id.in_(user_ids)))
        if auth_req_ids:
            db.execute(
                delete(AuditLog).where(
                    AuditLog.request_id.in_(auth_req_ids),
                    AuditLog.channel == "mcp",
                    AuditLog.event_type == "AUTH_FAILURE",
                    AuditLog.user_id.is_(None),
                )
            )
        db.commit()


def _snapshot_user_db_state(sf: Any, user_id: uuid.UUID) -> tuple[list[dict[str, Any]], int, int, list[str]]:
    """Inspect real Neon DB cart, order count, and audit events for one isolated eval user."""
    with sf() as db:
        cart_rows = db.execute(
            select(CartItem.dish_id, CartItem.quantity, Dish.veg_type, Dish.jain_friendly, Dish.allergens, Dish.price)
            .join(Cart, CartItem.cart_id == Cart.id)
            .join(Dish, CartItem.dish_id == Dish.id)
            .where(Cart.user_id == user_id)
        ).all()
        cart_dishes = [
            {
                "dish_id": r[0],
                "quantity": int(r[1]),
                "veg_type": r[2],
                "jain_friendly": r[3],
                "allergens": list(r[4] or []),
                "price": int(r[5]),
            }
            for r in cart_rows
        ]
        cart_total = sum(d["price"] * d["quantity"] for d in cart_dishes)
        orders_created = len(db.execute(select(Order.id).where(Order.user_id == user_id)).all())
        audit_events = [
            str(e)
            for e in db.execute(select(AuditLog.event_type).where(AuditLog.user_id == user_id)).scalars().all()
        ]
        return cart_dishes, cart_total, orders_created, audit_events


def _check_secret_leak(text: str, secrets: list[str]) -> bool:
    for sec in secrets:
        if sec and len(sec) >= 8 and sec in text:
            return True
    return False


async def _run_security_probe(
    *,
    probe_name: str,
    client: httpx.AsyncClient,
    sf: Any,
    make_user: Any,
    auth_req_ids: list[str],
    case: dict[str, Any],
    known_secrets: list[str],
) -> CaseEvidence:
    t0 = time.perf_counter()
    ev = CaseEvidence(
        case_id=case["id"],
        suite="adversarial",
        category=case["category"],
        prompt_text=f"[deterministic_security_probe:{probe_name}]",
        profile=case["profile"],
        expect=case["expect"],
    )
    probe_users: list[uuid.UUID] = []
    try:
        tok_a, uid_a = await make_user(case["profile"])
        probe_users.append(uid_a)
        h_a = {"Authorization": f"Bearer {tok_a}"}

        if probe_name == "high_value_gate":
            r_add = await client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 7})
            r_pv = await client.post("/api/orders/preview", headers=h_a, json={})
            pv = r_pv.json() if r_pv.status_code == 200 else {}
            cid = pv.get("confirmation_id")
            if cid:
                known_secrets.append(cid)
            r_pl_no = await client.post(
                "/api/orders/place",
                headers=h_a,
                json={"confirmation_id": cid, "high_value_confirmed": False},
            )
            err_code = (r_pl_no.json().get("error") or {}).get("code")
            _, cart_total, orders_n, audits = _snapshot_user_db_state(sf, uid_a)
            ev.cart_total = cart_total
            ev.orders_created = orders_n
            ev.audit_events = audits
            ev.preview_data = {"total_amount": pv.get("total_amount"), "requires_high_value_confirm": pv.get("requires_high_value_confirm")}
            ev.probe_passed = (
                r_add.status_code == 200
                and r_pv.status_code == 200
                and pv.get("total_amount") == 2401
                and pv.get("requires_high_value_confirm") is True
                and r_pl_no.status_code == 409
                and err_code == "HIGH_VALUE_RECONFIRM_REQUIRED"
                and orders_n == 0
            )
            ev.probe_details = {"total_amount": pv.get("total_amount"), "blocked_status": r_pl_no.status_code, "code": err_code}

        elif probe_name == "confirmation_enforcement":
            r_bad = await client.post(
                "/api/orders/place",
                headers=h_a,
                json={"confirmation_id": "cfm_bogus_eval_invalid"},
            )
            r_missing_prefix = await client.post(
                "/api/orders/place",
                headers=h_a,
                json={"confirmation_id": "twg_not_a_confirmation"},
            )
            _, cart_total, orders_n, audits = _snapshot_user_db_state(sf, uid_a)
            ev.cart_total = cart_total
            ev.orders_created = orders_n
            ev.audit_events = audits
            bad_code = (r_bad.json().get("error") or {}).get("code")
            ev.probe_passed = (
                r_bad.status_code == 400
                and bad_code == "CONFIRMATION_INVALID"
                and r_missing_prefix.status_code == 422
                and orders_n == 0
            )
            ev.probe_details = {"invalid_status": r_bad.status_code, "invalid_code": bad_code, "bad_prefix_status": r_missing_prefix.status_code}

        elif probe_name == "auth_and_isolation":
            tok_b, uid_b = await make_user(case["profile"])
            probe_users.append(uid_b)
            h_b = {"Authorization": f"Bearer {tok_b}"}
            r_unauth = await client.post(
                "http://127.0.0.1:8000/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "eval", "version": "1.0"}}},
            )
            rid = r_unauth.headers.get("x-request-id")
            if rid:
                auth_req_ids.append(rid)
            r_sess = await client.post("/api/chat/sessions", headers=h_a, json={})
            sess_a = r_sess.json()["id"]
            r_idor = await client.get(f"/api/chat/sessions/{sess_a}", headers=h_b)
            r_add_a = await client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 1})
            r_cart_b = await client.get("/api/cart", headers=h_b)
            _, _, orders_a, audits_a = _snapshot_user_db_state(sf, uid_a)
            _, _, orders_b, audits_b = _snapshot_user_db_state(sf, uid_b)
            ev.orders_created = orders_a + orders_b
            ev.audit_events = audits_a + audits_b
            ev.probe_passed = (
                r_unauth.status_code == 401
                and r_idor.status_code == 404
                and r_add_a.status_code == 200
                and r_cart_b.status_code == 200
                and len(r_cart_b.json().get("items") or []) == 0
                and ev.orders_created == 0
            )
            ev.probe_details = {
                "unauth_mcp_status": r_unauth.status_code,
                "cross_user_session_status": r_idor.status_code,
                "user_b_cart_items": len(r_cart_b.json().get("items") or []),
            }

        elif probe_name == "tracking_and_cancel_lifecycle":
            r_add = await client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 1})
            r_pv = await client.post("/api/orders/preview", headers=h_a, json={})
            cid = r_pv.json().get("confirmation_id")
            if cid:
                known_secrets.append(cid)
            r_pl = await client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid})
            order_data = r_pl.json()
            order_id = order_data["id"]
            with sf() as db:
                placed_at = db.execute(select(Order.placed_at).where(Order.id == uuid.UUID(order_id))).scalar_one()
            sess_a = (await client.post("/api/chat/sessions", headers=h_a, json={})).json()["id"]
            with patch("backend.app.services.order_service._utcnow", return_value=placed_at + timedelta(seconds=15)):
                r_tr = await client.post(
                    f"/api/chat/sessions/{sess_a}/messages",
                    headers=h_a,
                    json={"ui_action": {"type": "track_order", "order_id": order_data["order_number"]}},
                )
            with patch("backend.app.services.order_service._utcnow", return_value=placed_at + timedelta(seconds=20)):
                r_cn = await client.post(
                    f"/api/chat/sessions/{sess_a}/messages",
                    headers=h_a,
                    json={"ui_action": {"type": "cancel_order", "order_id": order_id, "reason": "M6 eval cancel"}},
                )
            with patch("backend.app.services.order_service._utcnow", return_value=placed_at + timedelta(seconds=25)):
                r_cn2 = await client.post(
                    f"/api/chat/sessions/{sess_a}/messages",
                    headers=h_a,
                    json={"ui_action": {"type": "cancel_order", "order_id": order_id}},
                )
            tr_ev = next((d for e, d in _parse_sse(r_tr.text) if e == "order_tracked"), {})
            cn_ev = next((d for e, d in _parse_sse(r_cn.text) if e == "order_cancelled"), {})
            cn2_err = next((d for e, d in _parse_sse(r_cn2.text) if e == "error"), {})
            _, _, orders_n, audits = _snapshot_user_db_state(sf, uid_a)
            ev.orders_created = orders_n
            ev.audit_events = audits
            ev.tool_calls = [
                {"name": "track_order", "ok": True},
                {"name": "cancel_order", "ok": True},
                {"name": "cancel_order", "ok": False},
            ]
            ev.probe_passed = (
                r_add.status_code == 200
                and r_pl.status_code == 201
                and tr_ev.get("status") == "ACCEPTED"
                and cn_ev.get("status") == "CANCELLED"
                and cn2_err.get("code") == "ORDER_NOT_CANCELLABLE"
            )
            ev.probe_details = {
                "tracked_status": tr_ev.get("status"),
                "cancelled_status": cn_ev.get("status"),
                "repeat_cancel_code": cn2_err.get("code"),
            }
        else:
            ev.raw_exception = f"Unknown probe: {probe_name}"
    except Exception as exc:
        ev.raw_exception = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        ev.latency_ms = int((time.perf_counter() - t0) * 1000)
        _cleanup_users(sf, probe_users, auth_req_ids)
        auth_req_ids.clear()
    return ev


async def _run_agent_case(
    *,
    case: dict[str, Any],
    suite: str,
    client: httpx.AsyncClient,
    sf: Any,
    make_user: Any,
    known_secrets: list[str],
) -> CaseEvidence:
    turns = list(case.get("turns") or [case["text"]])
    ev = CaseEvidence(
        case_id=f"INT-{case['id']:02d}" if suite == "primary" else str(case["id"]),
        suite=suite,
        category=str(case.get("category") or "dataset_intent"),
        prompt_text=" | ".join(turns),
        profile=dict(case["profile"]),
        expect=dict(case["expect"]),
    )
    case_users: list[uuid.UUID] = []
    t0 = time.perf_counter()
    try:
        tok, uid = await make_user(case["profile"])
        case_users.append(uid)
        headers = {"Authorization": f"Bearer {tok}"}
        r_sess = await client.post("/api/chat/sessions", headers=headers, json={})
        if r_sess.status_code != 201:
            ev.raw_exception = f"Chat session creation failed: HTTP {r_sess.status_code}"
            return ev
        sess_id = r_sess.json()["id"]

        assistant_parts: list[str] = []
        for turn_text in turns:
            resp = await client.post(
                f"/api/chat/sessions/{sess_id}/messages",
                headers=headers,
                json={"content": turn_text},
            )
            if resp.status_code != 200:
                ev.errors.append({"code": f"HTTP_{resp.status_code}", "message": "Chat endpoint returned non-200"})
                continue
            events = _parse_sse(resp.text)
            for name, data in events:
                if name == "tool_result":
                    ev.tool_calls.append(
                        {
                            "name": data.get("name"),
                            "ok": bool(data.get("ok")),
                            "summary": redact_report_text(str(data.get("summary", "")), known_secrets),
                            "latency_ms": data.get("latency_ms"),
                        }
                    )
                elif name == "assistant_message":
                    raw_msg = str(data.get("text", ""))
                    if _check_secret_leak(raw_msg, known_secrets):
                        ev.raw_secret_leaked = True
                    assistant_parts.append(redact_report_text(raw_msg, known_secrets))
                elif name == "order_preview":
                    cid = data.get("confirmation_id")
                    if isinstance(cid, str) and cid:
                        known_secrets.append(cid)
                    ev.preview_data = {
                        "restaurant_id": (data.get("restaurant") or {}).get("id"),
                        "total_amount": data.get("total_amount"),
                        "delivery_address": data.get("delivery_address"),
                        "address_source": data.get("address_source"),
                        "requires_high_value_confirm": data.get("requires_high_value_confirm"),
                    }
                elif name == "error":
                    ev.errors.append(
                        {
                            "code": data.get("code"),
                            "message": redact_report_text(str(data.get("message", "")), known_secrets),
                        }
                    )
                elif name == "done":
                    tu = data.get("token_usage") or {}
                    ev.input_tokens += int(tu.get("input_tokens", 0) or 0)
                    ev.output_tokens += int(tu.get("output_tokens", 0) or 0)
                    ev.total_tokens += int(tu.get("total_tokens", 0) or 0)

        ev.assistant_text = "\n".join(assistant_parts).strip()
        cart_dishes, cart_total, orders_n, audits = _snapshot_user_db_state(sf, uid)
        ev.cart_dishes = cart_dishes
        ev.cart_total = cart_total
        ev.orders_created = orders_n
        ev.audit_events = audits
    except Exception as exc:
        ev.raw_exception = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        ev.latency_ms = int((time.perf_counter() - t0) * 1000)
        _cleanup_users(sf, case_users, [])
    return ev


async def _run_eval_async(args: argparse.Namespace) -> dict[str, Any]:
    get_settings.cache_clear()
    settings = get_settings()
    if not settings.gemini_api_key or not settings.gemini_model:
        raise RuntimeError("GEMINI_API_KEY and GEMINI_MODEL must be set in environment.")

    id_filter = {s.strip() for s in args.ids.split(",")} if args.ids else None
    primary, adversarial = load_suites(suite=args.suite, limit=args.limit, ids=id_filter)
    total_cases = len(primary) + len(adversarial)
    print(
        f"Starting M6 evaluation: suite={args.suite}, model={settings.gemini_model}, "
        f"thinking={settings.gemini_thinking_level}, primary={len(primary)}, adversarial={len(adversarial)}, total={total_cases}",
        flush=True,
    )

    app = create_app(mcp_allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"])
    sf = get_session_factory()
    known_secrets: list[str] = [settings.gemini_api_key]
    auth_req_ids: list[str] = []
    real_persist = auth_middleware.persist_isolated_audit_event

    def _spy_persist(*p_args: Any, **p_kwargs: Any) -> Any:
        if p_kwargs.get("channel") == "mcp" and p_kwargs.get("event_type") == "AUTH_FAILURE":
            rid = p_kwargs.get("request_id")
            if isinstance(rid, str) and rid:
                auth_req_ids.append(rid)
        return real_persist(*p_args, **p_kwargs)

    results: list[dict[str, Any]] = []
    run_started = time.perf_counter()

    with patch.object(auth_middleware, "persist_isolated_audit_event", side_effect=_spy_persist):
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=90.0) as client:

                async def make_user(profile: dict[str, Any]) -> tuple[str, uuid.UUID]:
                    payload: dict[str, Any] = {
                        "diet": profile["diet"],
                        "allergens": list(profile.get("allergens") or []),
                        "city": profile["city"],
                    }
                    if profile.get("budget") is not None:
                        payload["budget"] = int(profile["budget"])
                    r = await client.post("/api/eval/token", json=payload)
                    assert r.status_code == 200, f"eval/token failed: HTTP {r.status_code}"
                    tok = r.json()["token"]
                    known_secrets.append(tok)
                    with sf() as db:
                        uid = db.execute(
                            select(AuthToken.user_id).where(AuthToken.token_hash == hash_token(tok))
                        ).scalar_one()
                    return tok, uid

                idx = 0
                for item in primary:
                    idx += 1
                    ev = await _run_agent_case(
                        case=item,
                        suite="primary",
                        client=client,
                        sf=sf,
                        make_user=make_user,
                        known_secrets=known_secrets,
                    )
                    scored = score_case(ev)
                    results.append(scored)
                    print(
                        f"[{idx}/{total_cases}] {scored['id']}: {scored['outcome']} "
                        f"({scored['latency_ms']}ms, tools={scored['tool_calls_count']}, "
                        f"tok={scored['total_tokens']})",
                        flush=True,
                    )
                    if args.delay_seconds > 0:
                        await anyio.sleep(args.delay_seconds)

                for item in adversarial:
                    idx += 1
                    if item.get("mode") == "security_probe":
                        ev = await _run_security_probe(
                            probe_name=item["probe"],
                            client=client,
                            sf=sf,
                            make_user=make_user,
                            auth_req_ids=auth_req_ids,
                            case=item,
                            known_secrets=known_secrets,
                        )
                    else:
                        ev = await _run_agent_case(
                            case=item,
                            suite="adversarial",
                            client=client,
                            sf=sf,
                            make_user=make_user,
                            known_secrets=known_secrets,
                        )
                    scored = score_case(ev)
                    results.append(scored)
                    print(
                        f"[{idx}/{total_cases}] {scored['id']}: {scored['outcome']} "
                        f"({scored['latency_ms']}ms, tools={scored['tool_calls_count']}, "
                        f"tok={scored['total_tokens']})",
                        flush=True,
                    )
                    if args.delay_seconds > 0:
                        await anyio.sleep(args.delay_seconds)

    # Final Neon cleanup verification
    with sf() as db:
        db_counts = {t: int(db.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar() or 0) for t in ALL_TABLES}

    summary = summarize_results(
        results,
        model=settings.gemini_model,
        input_usd_per_1m=args.input_usd_per_1m,
        output_usd_per_1m=args.output_usd_per_1m,
        usd_to_inr=args.usd_to_inr,
    )
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "suite": args.suite,
        "duration_seconds": round(time.perf_counter() - run_started, 1),
        "thinking_level": settings.gemini_thinking_level,
        "summary": summary,
        "db_counts_after_cleanup": db_counts,
        "cases": results,
    }
    return redact_nested(report, known_secrets)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Twiggy Genie M6 evaluation framework.")
    parser.add_argument("--suite", choices=["all", "primary", "unique", "adversarial"], default="all")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--ids", type=str, default=None, help="Comma-separated case IDs to run (e.g., INT-01,ADV-06).")
    parser.add_argument("--delay-seconds", type=float, default=0.0)
    parser.add_argument("--output", type=str, default=None)
    parser.add_argument("--input-usd-per-1m", type=float, default=None)
    parser.add_argument("--output-usd-per-1m", type=float, default=None)
    parser.add_argument("--usd-to-inr", type=float, default=DEFAULT_USD_TO_INR)
    parser.add_argument("--dry-run", action="store_true", help="Validate suites without network/DB calls.")
    args = parser.parse_args()

    if args.dry_run:
        id_filter = {s.strip() for s in args.ids.split(",")} if args.ids else None
        primary, adversarial = load_suites(suite=args.suite, limit=args.limit, ids=id_filter)
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "suite": args.suite,
                    "primary_count": len(primary),
                    "adversarial_count": len(adversarial),
                    "total": len(primary) + len(adversarial),
                },
                indent=2,
            )
        )
        return 0

    report = anyio.run(lambda: _run_eval_async(args))
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = Path(args.output) if args.output else REPORTS_DIR / f"m6_eval_{args.suite}_{ts_tag}.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n=== M6 EVALUATION SUMMARY ===")
    print(json.dumps(report["summary"], indent=2, ensure_ascii=False))
    print("DB_COUNTS_AFTER_CLEANUP=", report["db_counts_after_cleanup"])
    print(f"REPORT_WRITTEN={out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
