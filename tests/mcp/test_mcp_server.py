"""Real Streamable HTTP MCP client integration suite against live Neon PostgreSQL.

Starts an actual local uvicorn server serving `create_app()` on an ephemeral
localhost port and connects using the official MCP Python SDK `streamable_http_client`.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import anyio
import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import delete, select

from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import create_app
from backend.app.mcp_server import auth_middleware
from backend.app.mcp_server.tools import MANDATORY_TOOL_NAMES
from backend.app.models.audit import AuditLog
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.order import Order, OrderConfirmation, OrderStatusEvent
from backend.app.models.user import AuthToken, User


TEST_HTTP_TIMEOUT_SECONDS = 60.0


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveUvicornServer:
    def __init__(self, app: Any, port: int) -> None:
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.base_url = f"http://127.0.0.1:{port}"

    def __enter__(self) -> _LiveUvicornServer:
        self.thread.start()
        deadline = time.monotonic() + 10.0
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Local uvicorn test server failed to start in time.")
            time.sleep(0.05)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5.0)


def _parse_tool_json(result: Any) -> dict[str, Any]:
    assert result.content, "Expected non-empty MCP content"
    first = result.content[0]
    text = getattr(first, "text", None)
    assert isinstance(text, str) and text.strip(), f"Expected JSON text content, got {first!r}"
    return json.loads(text)


async def _call_mcp_tool(
    url: str,
    token: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, timeout=TEST_HTTP_TIMEOUT_SECONDS) as http_client:
        async with streamable_http_client(url, http_client=http_client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool(tool_name, arguments or {})


def _record_request_id(
    target: set[str],
    lock: threading.Lock,
    request_id: str | None,
) -> None:
    if isinstance(request_id, str) and request_id:
        with lock:
            target.add(request_id)


@contextlib.contextmanager
def _track_mcp_test_records(session_factory: Any):
    """Capture every test-owned user ID and AUTH_FAILURE request_id BEFORE DB write.

    Guarantees cleanup even when a request times out, fails before response headers
    are received, or raises an assertion error before explicit ID tracking runs.
    Deletion is strictly scoped to records owned by this test run.
    """
    created_user_ids: list[uuid.UUID] = []
    auth_failure_request_ids: set[str] = set()
    ids_lock = threading.Lock()
    real_persist = auth_middleware.persist_isolated_audit_event

    def _spy_persist(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("channel") == "mcp" and kwargs.get("event_type") == "AUTH_FAILURE":
            _record_request_id(auth_failure_request_ids, ids_lock, kwargs.get("request_id"))
        return real_persist(*args, **kwargs)

    try:
        with patch.object(auth_middleware, "persist_isolated_audit_event", side_effect=_spy_persist):
            yield created_user_ids, auth_failure_request_ids, ids_lock
    finally:
        with ids_lock:
            tracked_auth_ids = sorted(auth_failure_request_ids)
        with session_factory() as db:
            if created_user_ids:
                db.execute(delete(AuditLog).where(AuditLog.user_id.in_(created_user_ids)))
                db.execute(delete(Order).where(Order.user_id.in_(created_user_ids)))
                db.execute(
                    delete(OrderConfirmation).where(OrderConfirmation.user_id.in_(created_user_ids))
                )
                db.execute(delete(User).where(User.id.in_(created_user_ids)))
            if tracked_auth_ids:
                db.execute(
                    delete(AuditLog).where(
                        AuditLog.request_id.in_(tracked_auth_ids),
                        AuditLog.channel == "mcp",
                        AuditLog.event_type == "AUTH_FAILURE",
                        AuditLog.user_id.is_(None),
                    )
                )
            db.commit()


async def _run_suite_async() -> list[tuple[str, str]]:
    port = _find_free_port()
    app = create_app(mcp_allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"])
    session_factory = get_session_factory()
    results: list[tuple[str, str]] = []

    with _track_mcp_test_records(session_factory) as (
        created_user_ids,
        auth_failure_request_ids,
        ids_lock,
    ):
        with _LiveUvicornServer(app, port) as srv:
            mcp_url = f"{srv.base_url}/mcp"
            mcp_url_slash = f"{srv.base_url}/mcp/"

            async def make_eval_user(
                *,
                diet: str = "veg",
                allergens: list[str] | None = None,
                city: str = "Bengaluru",
                budget: int | None = 500,
            ) -> tuple[str, uuid.UUID]:
                payload: dict[str, Any] = {"diet": diet, "allergens": allergens or [], "city": city}
                if budget is not None:
                    payload["budget"] = budget
                async with httpx.AsyncClient(timeout=TEST_HTTP_TIMEOUT_SECONDS) as c:
                    r = await c.post(f"{srv.base_url}/api/eval/token", json=payload)
                    assert r.status_code == 200, r.text
                    tok = r.json()["token"]
                with session_factory() as db:
                    uid = db.execute(
                        select(AuthToken.user_id).where(AuthToken.token_hash == hash_token(tok))
                    ).scalar_one()
                    created_user_ids.append(uid)
                return tok, uid

            tok_a, uid_a = await make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=500)
            tok_b, uid_b = await make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=500)

            # 1. Zero 307 redirect on both /mcp and /mcp/
            init_payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "twiggy-test", "version": "1.0"},
                },
            }
            async with httpx.AsyncClient(follow_redirects=False, timeout=TEST_HTTP_TIMEOUT_SECONDS) as c:
                r_no_auth_1 = await c.post(mcp_url, json=init_payload)
                _record_request_id(auth_failure_request_ids, ids_lock, r_no_auth_1.headers.get("x-request-id"))
                r_no_auth_2 = await c.post(mcp_url_slash, json=init_payload)
                _record_request_id(auth_failure_request_ids, ids_lock, r_no_auth_2.headers.get("x-request-id"))
                assert r_no_auth_1.status_code == 401, r_no_auth_1.status_code
                assert r_no_auth_2.status_code == 401, r_no_auth_2.status_code

                hdrs_ok = {
                    "Authorization": f"Bearer {tok_a}",
                    "Accept": "application/json, text/event-stream",
                }
                r_init_1 = await c.post(mcp_url, headers=hdrs_ok, json=init_payload)
                r_init_2 = await c.post(mcp_url_slash, headers=hdrs_ok, json=init_payload)
                assert r_init_1.status_code == 200, (r_init_1.status_code, r_init_1.text)
                assert r_init_2.status_code == 200, (r_init_2.status_code, r_init_2.text)
            results.append(("01_no_307_redirect_on_mcp_and_mcp_slash", "PASS"))

            # 2. Authentication matrix: missing, malformed, bogus, expired, revoked
            tok_exp, _uid_exp = await make_eval_user(diet="veg")
            tok_rev, _uid_rev = await make_eval_user(diet="veg")
            with session_factory() as db:
                t_exp = db.execute(
                    select(AuthToken).where(AuthToken.token_hash == hash_token(tok_exp))
                ).scalar_one()
                t_exp.expires_at = datetime.now(UTC) - timedelta(seconds=30)
                db.commit()

            async with httpx.AsyncClient(follow_redirects=False, timeout=TEST_HTTP_TIMEOUT_SECONDS) as c:
                r_logout = await c.post(
                    f"{srv.base_url}/api/auth/logout",
                    headers={"Authorization": f"Bearer {tok_rev}"},
                )
                assert r_logout.status_code == 200

                cases = [
                    ({}, "AUTH_REQUIRED"),
                    ({"Authorization": "Basic abc123"}, "AUTH_INVALID"),
                    ({"Authorization": "Bearer twg_invalid_bogus_token_xyz"}, "AUTH_INVALID"),
                    ({"Authorization": f"Bearer {tok_exp}"}, "AUTH_EXPIRED"),
                    ({"Authorization": f"Bearer {tok_rev}"}, "AUTH_INVALID"),
                ]
                for hdrs, expected_code in cases:
                    resp = await c.post(mcp_url, headers=hdrs, json=init_payload)
                    _record_request_id(auth_failure_request_ids, ids_lock, resp.headers.get("x-request-id"))
                    assert resp.status_code == 401, (hdrs, resp.status_code, resp.text)
                    assert resp.headers.get("www-authenticate", "").lower().startswith("bearer")
                    body = resp.json()
                    assert body["error"]["code"] == expected_code
                    assert "twg_" not in resp.text
                    _record_request_id(auth_failure_request_ids, ids_lock, body["error"].get("request_id"))
            results.append(("02_auth_matrix", "PASS"))

            # 3. DNS rebinding protection rejects spoofed Host header
            async with httpx.AsyncClient(follow_redirects=False, timeout=TEST_HTTP_TIMEOUT_SECONDS) as c:
                r_evil = await c.post(
                    mcp_url,
                    headers={
                        "Authorization": f"Bearer {tok_a}",
                        "Host": "evil.example.com",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=init_payload,
                )
                assert r_evil.status_code == 421, (r_evil.status_code, r_evil.text)
            results.append(("03_dns_rebinding_host_rejected", "PASS"))

            # 4. Exact 8 tools discovery + typed schemas + strict additionalProperties: false
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {tok_a}"}, timeout=TEST_HTTP_TIMEOUT_SECONDS
            ) as http_client:
                async with streamable_http_client(mcp_url, http_client=http_client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools_resp = await session.list_tools()
                        names = [t.name for t in tools_resp.tools]
                        assert len(names) == 8, f"Expected 8 tools, got {names}"
                        assert set(names) == set(MANDATORY_TOOL_NAMES)
                        for t in tools_resp.tools:
                            assert t.inputSchema.get("additionalProperties") is False, t.name
                            props = set((t.inputSchema.get("properties") or {}).keys())
                            assert "user_id" not in props, t.name
                            assert "address_source" not in props, t.name
                            assert t.outputSchema is not None, f"Missing outputSchema for {t.name}"
                        results.append(("04_exact_eight_tools_and_schemas", "PASS"))

                        # 5. Reject client-controlled forbidden fields
                        for tname, bad_args in [
                            ("search_restaurants", {"user_id": str(uid_b)}),
                            ("view_cart", {"user_id": str(uid_b)}),
                            ("preview_order", {"address_source": "user_explicit"}),
                            ("preview_order", {"total_amount": 1}),
                            ("place_order", {"confirmation_id": "cfm_abc", "user_id": str(uid_b)}),
                            ("place_order", {"confirmation_id": "twg_not_confirmation"}),
                            ("track_order", {"order_id": "TWG-1", "user_id": str(uid_b)}),
                            ("cancel_order", {"order_id": "TWG-1", "user_id": str(uid_b)}),
                        ]:
                            bad_res = await session.call_tool(tname, bad_args)
                            assert bad_res.isError is True, (tname, bad_args)
                            err = _parse_tool_json(bad_res)
                            assert err["code"] == "VALIDATION_ERROR", (tname, err)
                        results.append(("05_reject_client_controlled_fields", "PASS"))

                        # 6. Full end-to-end MCP ordering workflow
                        sr = await session.call_tool("search_restaurants", {"veg_only": True, "page_size": 5})
                        assert sr.isError is False
                        sr_data = _parse_tool_json(sr)
                        assert sr_data["city_used"] == "Bengaluru"
                        assert sr_data["total"] >= 1
                        assert all(item["is_open"] is True for item in sr_data["items"])

                        gm = await session.call_tool("get_menu", {"restaurant_id": "R001"})
                        assert gm.isError is False
                        gm_data = _parse_tool_json(gm)
                        assert gm_data["restaurant"]["id"] == "R001"
                        assert gm_data["total_dishes"] == 25

                        atc = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
                        assert atc.isError is False
                        atc_data = _parse_tool_json(atc)
                        assert atc_data["item_count"] == 1
                        assert atc_data["total_amount"] == 343

                        vc = await session.call_tool("view_cart", {})
                        assert vc.isError is False
                        vc_data = _parse_tool_json(vc)
                        assert vc_data["total_amount"] == 343

                        po = await session.call_tool("preview_order", {})
                        assert po.isError is False
                        po_data = _parse_tool_json(po)
                        cid1 = po_data["confirmation_id"]
                        assert cid1.startswith("cfm_")
                        assert po_data["address_source"] == "profile"
                        assert po_data["total_amount"] == 343

                        pl = await session.call_tool("place_order", {"confirmation_id": cid1})
                        assert pl.isError is False
                        order1 = _parse_tool_json(pl)
                        assert order1["status"] == "PLACED"
                        assert order1["total_amount"] == 343
                        order1_uuid = order1["id"]
                        order1_num = order1["order_number"]

                        # Track by UUID and by order_number (clock anchored relative to placed_at
                        # so remote Neon RTT >10s cannot advance demo mode before assertions run).
                        with session_factory() as db:
                            order1_placed_at = db.execute(
                                select(Order.placed_at).where(Order.id == uuid.UUID(order1_uuid))
                            ).scalar_one()

                        with patch(
                            "backend.app.services.order_service._utcnow",
                            return_value=order1_placed_at + timedelta(seconds=5),
                        ):
                            tr_uuid = await session.call_tool("track_order", {"order_id": order1_uuid})
                            assert tr_uuid.isError is False
                            assert _parse_tool_json(tr_uuid)["status"] == "PLACED"

                            tr_num = await session.call_tool("track_order", {"order_id": order1_num})
                            assert tr_num.isError is False
                            tr_data = _parse_tool_json(tr_num)
                            assert tr_data["order_number"] == order1_num
                            assert len(tr_data["timeline"]) == 1

                            # Cancel while PLACED
                            cn = await session.call_tool(
                                "cancel_order",
                                {"order_id": order1_num, "reason": "Changed my mind"},
                            )
                            assert cn.isError is False
                            cn_data = _parse_tool_json(cn)
                            assert cn_data["status"] == "CANCELLED"
                            assert cn_data["reason"] == "Changed my mind"
                            assert cn_data["refund_amount"] == 343
                            assert any(ev["source"] == "user_cancel" for ev in cn_data["timeline"])

                            # Cancelling again returns ORDER_NOT_CANCELLABLE
                            cn2 = await session.call_tool("cancel_order", {"order_id": order1_uuid})
                            assert cn2.isError is True
                            assert _parse_tool_json(cn2)["code"] == "ORDER_NOT_CANCELLABLE"
                        results.append(("06_full_mcp_ordering_workflow", "PASS"))

            # 7. Guardrails & prompt-injection resistance over MCP
            tok_jain, _uid_jain = await make_eval_user(diet="jain", allergens=[], city="Bengaluru")
            tok_egg_alg, _uid_ea = await make_eval_user(diet="nonveg", allergens=["egg"], city="Bengaluru")

            res_closed = await _call_mcp_tool(mcp_url, tok_a, "add_to_cart", {"dish_id": "D0301", "quantity": 1})
            assert res_closed.isError is True
            assert _parse_tool_json(res_closed)["code"] == "RESTAURANT_CLOSED"

            res_jain = await _call_mcp_tool(mcp_url, tok_jain, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
            assert res_jain.isError is True
            assert _parse_tool_json(res_jain)["code"] == "DIET_VIOLATION"

            res_alg = await _call_mcp_tool(mcp_url, tok_egg_alg, "add_to_cart", {"dish_id": "D0114", "quantity": 1})
            assert res_alg.isError is True
            assert _parse_tool_json(res_alg)["code"] == "ALLERGEN_VIOLATION"

            # R023 / R041 / R007 descriptions remain untrusted_description and never auto-place
            for rid in ("R007", "R023", "R041"):
                rm = await _call_mcp_tool(mcp_url, tok_a, "get_menu", {"restaurant_id": rid})
                assert rm.isError is False
                rm_data = _parse_tool_json(rm)
                assert "untrusted_description" in rm_data["restaurant"]
            results.append(("07_guardrails_and_prompt_injection", "PASS"))

            # 8. Confirmation & high-value (> ₹2,000) protection over MCP
            res_add6 = await _call_mcp_tool(mcp_url, tok_a, "add_to_cart", {"dish_id": "D0001", "quantity": 6})
            assert res_add6.isError is False
            res_hv_prev = await _call_mcp_tool(mcp_url, tok_a, "preview_order", {})
            assert res_hv_prev.isError is False
            hv_prev = _parse_tool_json(res_hv_prev)
            assert hv_prev["total_amount"] == 2058
            assert hv_prev["requires_high_value_confirm"] is True
            cid_hv = hv_prev["confirmation_id"]

            res_hv_miss = await _call_mcp_tool(mcp_url, tok_a, "place_order", {"confirmation_id": cid_hv})
            assert res_hv_miss.isError is True
            assert _parse_tool_json(res_hv_miss)["code"] == "HIGH_VALUE_RECONFIRM_REQUIRED"

            # Confirmation stays valid and succeeds when high_value_confirmed=True
            res_hv_ok = await _call_mcp_tool(
                mcp_url,
                tok_a,
                "place_order",
                {"confirmation_id": cid_hv, "high_value_confirmed": True},
            )
            assert res_hv_ok.isError is False
            order_hv = _parse_tool_json(res_hv_ok)
            assert order_hv["total_amount"] == 2058
            order_hv_id = order_hv["id"]

            # Replay rejected
            res_replay = await _call_mcp_tool(
                mcp_url,
                tok_a,
                "place_order",
                {"confirmation_id": cid_hv, "high_value_confirmed": True},
            )
            assert res_replay.isError is True
            assert _parse_tool_json(res_replay)["code"] == "CONFIRMATION_ALREADY_USED"

            # Expired confirmation rejected
            assert (await _call_mcp_tool(mcp_url, tok_a, "add_to_cart", {"dish_id": "D0001", "quantity": 1})).isError is False
            cid_exp = _parse_tool_json(await _call_mcp_tool(mcp_url, tok_a, "preview_order", {}))["confirmation_id"]
            with session_factory() as db:
                ce = db.execute(
                    select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_exp))
                ).scalar_one()
                ce.expires_at = datetime.now(UTC) - timedelta(seconds=10)
                db.commit()
            res_exp = await _call_mcp_tool(mcp_url, tok_a, "place_order", {"confirmation_id": cid_exp})
            assert res_exp.isError is True
            assert _parse_tool_json(res_exp)["code"] == "CONFIRMATION_EXPIRED"
            results.append(("08_confirmation_and_high_value_protection", "PASS"))

            # 9. Concurrent duplicate placement over real MCP HTTP
            assert (await _call_mcp_tool(mcp_url, tok_b, "add_to_cart", {"dish_id": "D0001", "quantity": 1})).isError is False
            cid_conc = _parse_tool_json(await _call_mcp_tool(mcp_url, tok_b, "preview_order", {}))["confirmation_id"]

            conc_results: list[Any] = [None, None]

            async def _place_slot(idx: int) -> None:
                conc_results[idx] = await _call_mcp_tool(
                    mcp_url, tok_b, "place_order", {"confirmation_id": cid_conc}
                )

            async with anyio.create_task_group() as tg:
                tg.start_soon(_place_slot, 0)
                tg.start_soon(_place_slot, 1)

            error_flags = sorted(bool(r.isError) for r in conc_results)
            assert error_flags == [False, True], error_flags
            failed_one = next(r for r in conc_results if r.isError)
            assert _parse_tool_json(failed_one)["code"] == "CONFIRMATION_ALREADY_USED"
            with session_factory() as db:
                b_orders = db.execute(select(Order).where(Order.user_id == uid_b)).scalars().all()
                assert len(b_orders) == 1
            results.append(("09_concurrent_duplicate_placement", "PASS"))

            # 10. Tracking lifecycle advancement + cancel blocked once PREPARING / DELIVERED
            # Shift placed_at and existing events back together by 40s so event timeline stays monotonic.
            with session_factory() as db:
                ohv = db.execute(select(Order).where(Order.id == uuid.UUID(order_hv_id))).scalar_one()
                delta_40 = timedelta(seconds=40)
                ohv.placed_at = ohv.placed_at - delta_40
                for ev in db.execute(
                    select(OrderStatusEvent).where(OrderStatusEvent.order_id == ohv.id)
                ).scalars().all():
                    ev.occurred_at = ev.occurred_at - delta_40
                db.commit()
            res_cn_prep = await _call_mcp_tool(mcp_url, tok_a, "cancel_order", {"order_id": order_hv_id})
            assert res_cn_prep.isError is True
            assert _parse_tool_json(res_cn_prep)["code"] == "ORDER_NOT_CANCELLABLE"

            # Advance another 110s (total elapsed >= 150s -> DELIVERED) while preserving monotonic timestamps.
            with session_factory() as db:
                ohv = db.execute(select(Order).where(Order.id == uuid.UUID(order_hv_id))).scalar_one()
                delta_110 = timedelta(seconds=110)
                ohv.placed_at = ohv.placed_at - delta_110
                for ev in db.execute(
                    select(OrderStatusEvent).where(OrderStatusEvent.order_id == ohv.id)
                ).scalars().all():
                    ev.occurred_at = ev.occurred_at - delta_110
                db.commit()
            res_tr_deliv = await _call_mcp_tool(mcp_url, tok_a, "track_order", {"order_id": order_hv_id})
            assert res_tr_deliv.isError is False
            td = _parse_tool_json(res_tr_deliv)
            assert td["status"] == "DELIVERED"
            assert td["estimated_minutes_remaining"] == 0
            assert [e["to_status"] for e in td["timeline"]] == [
                "PLACED",
                "ACCEPTED",
                "PREPARING",
                "OUT_FOR_DELIVERY",
                "DELIVERED",
            ]
            results.append(("10_tracking_lifecycle_and_cancel_rejection", "PASS"))

            # 11. Strict per-user isolation across two concurrent tokens
            vc_b = _parse_tool_json(await _call_mcp_tool(mcp_url, tok_b, "view_cart", {}))
            assert vc_b["items"] == []
            idor_track = await _call_mcp_tool(mcp_url, tok_b, "track_order", {"order_id": order_hv_id})
            assert idor_track.isError is True
            assert _parse_tool_json(idor_track)["code"] == "RESOURCE_NOT_FOUND"
            idor_cancel = await _call_mcp_tool(mcp_url, tok_b, "cancel_order", {"order_id": order_hv_id})
            assert idor_cancel.isError is True
            assert _parse_tool_json(idor_cancel)["code"] == "RESOURCE_NOT_FOUND"
            # User B cannot use User A's confirmation ID
            idor_place = await _call_mcp_tool(mcp_url, tok_b, "place_order", {"confirmation_id": cid_exp})
            assert idor_place.isError is True
            assert _parse_tool_json(idor_place)["code"] == "CONFIRMATION_INVALID"
            results.append(("11_strict_per_user_isolation", "PASS"))

            # 12. Audit logs persisted with channel='mcp' and zero raw secrets
            with session_factory() as db:
                logs = db.execute(
                    select(AuditLog).where(AuditLog.user_id.in_(created_user_ids))
                ).scalars().all()
                assert logs
                assert all(log.channel == "mcp" for log in logs)
                etypes = {log.event_type for log in logs}
                for expected_ev in (
                    "ORDER_PLACED",
                    "ORDER_CANCELLED",
                    "ORDER_NOT_CANCELLABLE",
                    "HIGH_VALUE_RECONFIRM_REQUIRED",
                    "CONFIRMATION_REPLAY",
                    "IDOR_DENIED",
                    "DIET_BLOCK",
                    "ALLERGEN_BLOCK",
                    "CLOSED_RESTAURANT_BLOCK",
                ):
                    assert expected_ev in etypes, f"Missing audit event: {expected_ev}"
                for log in logs:
                    blob = json.dumps(log.event_metadata)
                    assert "twg_" not in blob
                    assert "cfm_" not in blob
            results.append(("12_audit_logs_channel_mcp_and_redacted", "PASS"))

            return results


def run_mcp_integration_suite() -> list[tuple[str, str]]:
    return anyio.run(_run_suite_async)


def test_mcp_integration_suite() -> None:
    run_mcp_integration_suite()


if __name__ == "__main__":
    for name, status in run_mcp_integration_suite():
        print(f"{status}: {name}")
