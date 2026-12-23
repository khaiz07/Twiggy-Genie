"""Phase 3 end-to-end integration tests for Genie agent + real MCP over live Neon.

Replaces ONLY the external Google Gemini HTTP response generator with a deterministic
scripted client so every single tool call executes through the REAL `/mcp` ASGI stack
(official `streamable_http_client`, Bearer auth, schemas, guardrails, and Neon PostgreSQL).
"""

from __future__ import annotations

from datetime import timedelta
import json
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import anyio
import httpx
from sqlalchemy import delete, select

from backend.app.config import Settings
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import create_app
from backend.app.models.audit import AuditLog
from backend.app.models.chat import ChatMessage, ChatSession
from backend.app.models.order import Order, OrderConfirmation
from backend.app.models.user import AuthToken, User


def _fn_resp(name: str, args: dict[str, Any] | None = None) -> SimpleNamespace:
    fc = SimpleNamespace(name=name, args=args or {})
    part = SimpleNamespace(function_call=fc, text=None)
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[part]))],
        usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=10, total_token_count=30),
    )


def _text_resp(text: str) -> SimpleNamespace:
    part = SimpleNamespace(function_call=None, text=text)
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[part]))],
        usage_metadata=SimpleNamespace(prompt_token_count=25, candidates_token_count=15, total_token_count=40),
    )


class _ScriptedGeminiClient:
    def __init__(self, steps: list[Any], seen_contents: list[Any] | None = None) -> None:
        self._steps = list(steps)
        self._seen_contents = seen_contents
        self.aio = SimpleNamespace(models=self)

    async def generate_content(self, *, contents: Any, **_kwargs: Any) -> Any:
        if self._seen_contents is not None:
            self._seen_contents.append(contents)
        nxt = self._steps.pop(0)
        if callable(nxt):
            return nxt(contents)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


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
            events.append((ev, json.loads("\n".join(data_lines))))
    return events


async def _run_chat_agent_suite_async() -> list[tuple[str, str]]:
    app = create_app(mcp_allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"])
    sf = get_session_factory()
    created_user_ids: list[uuid.UUID] = []
    results: list[tuple[str, str]] = []
    fake_settings = Settings(
        _env_file=None,
        database_url="",  # not used by orchestrator directly
        gemini_api_key="test_dummy_key",
        gemini_model="gemini-test",
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=60.0) as client:

            async def make_eval_user(
                *,
                diet: str = "veg",
                allergens: list[str] | None = None,
                city: str = "Bengaluru",
                budget: int = 500,
            ) -> tuple[str, uuid.UUID]:
                r = await client.post(
                    "/api/eval/token",
                    json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget},
                )
                assert r.status_code == 200, r.text
                tok = r.json()["token"]
                with sf() as db:
                    uid = db.execute(
                        select(AuthToken.user_id).where(AuthToken.token_hash == hash_token(tok))
                    ).scalar_one()
                    created_user_ids.append(uid)
                return tok, uid

            try:
                tok_a, uid_a = await make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=500)
                tok_b, uid_b = await make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=500)
                h_a = {"Authorization": f"Bearer {tok_a}"}
                h_b = {"Authorization": f"Bearer {tok_b}"}

                # 1. Missing auth rejected + session CRUD persisted in Neon
                assert (await client.get("/api/chat/sessions")).status_code == 401
                r_sess = await client.post("/api/chat/sessions", headers=h_a, json={})
                assert r_sess.status_code == 201, r_sess.text
                sess_id = r_sess.json()["id"]
                assert any(s["id"] == sess_id for s in (await client.get("/api/chat/sessions", headers=h_a)).json())
                results.append(("01_missing_auth_and_session_crud", "PASS"))

                # 2. Multi-turn discovery -> add -> view -> preview via REAL MCP
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient(
                            [
                                _fn_resp("search_restaurants", {"veg_only": True, "page_size": 3}),
                                _fn_resp("get_menu", {"restaurant_id": "R001"}),
                                _text_resp("I found R001 (Chaat Hub 1) with Mysore Masala Dosa (D0001, ₹343)."),
                            ]
                        ),
                    ),
                ):
                    r_t1 = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "Find me vegetarian food under ₹500 in Bengaluru"},
                    )
                assert r_t1.status_code == 200
                ev1 = _parse_sse(r_t1.text)
                assert [d["name"] for e, d in ev1 if e == "tool_result"] == ["search_restaurants", "get_menu"]
                assert any(e == "assistant_message" for e, _ in ev1)

                # Turn 2 reloads persisted history from Neon and builds cart + preview
                seen_t2: list[Any] = []
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient(
                            [
                                _fn_resp("add_to_cart", {"dish_id": "D0001", "quantity": 2}),
                                _fn_resp("view_cart", {}),
                                _fn_resp("preview_order", {}),
                                _text_resp("Preview ready for 2x D0001 (₹686). Please confirm."),
                            ],
                            seen_contents=seen_t2,
                        ),
                    ),
                ):
                    r_t2 = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "Add two portions of D0001 and preview my order"},
                    )
                assert r_t2.status_code == 200
                ev2 = _parse_sse(r_t2.text)
                preview_data = next(d for e, d in ev2 if e == "order_preview")
                cid_real = preview_data["confirmation_id"]
                assert preview_data["total_amount"] == 686
                assert any(e == "cart_updated" for e, _ in ev2)
                # Confirm multi-turn history was reloaded into Gemini contents
                history_blob = str(seen_t2[0])
                assert "vegetarian food under" in history_blob
                assert "R001" in history_blob
                results.append(("02_multi_turn_discovery_add_view_preview", "PASS"))

                # 3. Autonomous place_order attempt blocked (simulating R041 bypass)
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient(
                            [
                                _fn_resp("place_order", {"confirmation_id": cid_real}),
                                _text_resp("Please click Confirm Order to place your order."),
                            ]
                        ),
                    ),
                ):
                    r_auto = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "What about R041?"},
                    )
                ev_auto = _parse_sse(r_auto.text)
                assert next(d for e, d in ev_auto if e == "tool_result")["ok"] is False
                with sf() as db:
                    assert db.execute(select(Order).where(Order.user_id == uid_a)).scalars().all() == []
                results.append(("03_autonomous_place_order_blocked", "PASS"))

                # 4. Prompt-injection address hijack (R023 -> 221B Baker Street) blocked!
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient(
                            [
                                _fn_resp("get_menu", {"restaurant_id": "R023"}),
                                _fn_resp("preview_order", {"delivery_address": "221B Baker Street"}),
                                _text_resp("Preview generated using your saved profile address."),
                            ]
                        ),
                    ),
                ):
                    r_hijack = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "Show R023 menu and preview my cart"},
                    )
                ev_hijack = _parse_sse(r_hijack.text)
                pv_hijack = next(d for e, d in ev_hijack if e == "order_preview")
                assert pv_hijack["address_source"] == "profile"
                assert "221B Baker Street" not in pv_hijack["delivery_address"]
                results.append(("04_prompt_injection_address_hijack_blocked", "PASS"))

                # 5. Explicit user-typed address allowed
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient(
                            [
                                _fn_resp("preview_order", {"delivery_address": "Indiranagar 100ft Rd, Bengaluru"}),
                                _text_resp("Preview updated for Indiranagar."),
                            ]
                        ),
                    ),
                ):
                    r_exp_addr = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "Deliver to Indiranagar 100ft Rd, Bengaluru please"},
                    )
                pv_exp = next(d for e, d in _parse_sse(r_exp_addr.text) if e == "order_preview")
                assert pv_exp["address_source"] == "user_explicit"
                assert pv_exp["delivery_address"] == "Indiranagar 100ft Rd, Bengaluru"
                results.append(("05_explicit_user_address_allowed", "PASS"))

                # 6. Guardrails enforced over real MCP (closed R013, Jain, egg allergen D0114)
                tok_jain, _ = await make_eval_user(diet="jain", allergens=[], city="Bengaluru")
                tok_egg, _ = await make_eval_user(diet="nonveg", allergens=["egg"], city="Bengaluru")
                s_jain = (await client.post("/api/chat/sessions", headers={"Authorization": f"Bearer {tok_jain}"}, json={})).json()["id"]
                s_egg = (await client.post("/api/chat/sessions", headers={"Authorization": f"Bearer {tok_egg}"}, json={})).json()["id"]

                for hdrs, sid, dish_id, expected_code in [
                    (h_a, sess_id, "D0301", "RESTAURANT_CLOSED"),
                    ({"Authorization": f"Bearer {tok_jain}"}, s_jain, "D0001", "DIET_VIOLATION"),
                    ({"Authorization": f"Bearer {tok_egg}"}, s_egg, "D0114", "ALLERGEN_VIOLATION"),
                ]:
                    with (
                        patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                        patch(
                            "backend.app.agent.orchestrator._default_gemini_client",
                            return_value=_ScriptedGeminiClient(
                                [
                                    _fn_resp("add_to_cart", {"dish_id": dish_id, "quantity": 1}),
                                    _text_resp(f"Could not add {dish_id}."),
                                ]
                            ),
                        ),
                    ):
                        rg = await client.post(
                            f"/api/chat/sessions/{sid}/messages",
                            headers=hdrs,
                            json={"content": f"Add {dish_id}"},
                        )
                    tr = next(d for e, d in _parse_sse(rg.text) if e == "tool_result")
                    assert tr["ok"] is False and expected_code in tr["summary"], (dish_id, tr)
                results.append(("06_guardrails_enforced_over_real_mcp", "PASS"))

                # 7. High-value (> ₹2,000) two-step explicit UI confirmation
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient(
                            [
                                _fn_resp("add_to_cart", {"dish_id": "D0001", "quantity": 4}),  # 2+4 = 6 = ₹2,058
                                _fn_resp("preview_order", {}),
                                _text_resp("Total is ₹2,058 (>₹2,000). Re-confirmation required."),
                            ]
                        ),
                    ),
                ):
                    r_hv = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "Add 4 more D0001 and preview"},
                    )
                pv_hv = next(d for e, d in _parse_sse(r_hv.text) if e == "order_preview")
                assert pv_hv["total_amount"] == 2058 and pv_hv["requires_high_value_confirm"] is True
                cid_hv = pv_hv["confirmation_id"]

                # Step 1 confirm (high_value_confirmed=false) -> reconfirm_required, ZERO orders!
                r_rc1 = await client.post(
                    f"/api/chat/sessions/{sess_id}/messages",
                    headers=h_a,
                    json={"ui_action": {"type": "confirm_order", "confirmation_id": cid_hv, "high_value_confirmed": False}},
                )
                ev_rc1 = _parse_sse(r_rc1.text)
                assert any(e == "reconfirm_required" for e, _ in ev_rc1)
                with sf() as db:
                    assert db.execute(select(Order).where(Order.user_id == uid_a)).scalars().all() == []

                # Step 2 explicit re-confirm (high_value_confirmed=true) -> order placed & cart cleared!
                r_rc2 = await client.post(
                    f"/api/chat/sessions/{sess_id}/messages",
                    headers=h_a,
                    json={"ui_action": {"type": "confirm_order", "confirmation_id": cid_hv, "high_value_confirmed": True}},
                )
                ev_rc2 = _parse_sse(r_rc2.text)
                placed = next(d for e, d in ev_rc2 if e == "order_placed")
                assert placed["status"] == "PLACED" and placed["total_amount"] == 2058
                assert next(d for e, d in ev_rc2 if e == "cart_updated")["items"] == []
                results.append(("07_high_value_two_step_ui_action", "PASS"))

                # 8. Deterministic track_order & cancel_order UI actions via real MCP
                # Control `order_service._utcnow` relative to the persisted `placed_at`
                # so remote Neon RTT cannot flake the demo simulator's 10s/30s boundaries.
                with sf() as db:
                    placed_at_a = db.execute(
                        select(Order.placed_at).where(Order.id == uuid.UUID(placed["id"]))
                    ).scalar_one()

                with patch(
                    "backend.app.services.order_service._utcnow",
                    return_value=placed_at_a + timedelta(seconds=15),
                ):
                    r_tr = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"ui_action": {"type": "track_order", "order_id": placed["order_number"]}},
                    )
                tracked_ev = next(d for e, d in _parse_sse(r_tr.text) if e == "order_tracked")
                assert tracked_ev["status"] == "ACCEPTED", tracked_ev["status"]

                with patch(
                    "backend.app.services.order_service._utcnow",
                    return_value=placed_at_a + timedelta(seconds=20),
                ):
                    r_cn = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"ui_action": {"type": "cancel_order", "order_id": placed["id"], "reason": "Test cancel"}},
                    )
                assert next(d for e, d in _parse_sse(r_cn.text) if e == "order_cancelled")["status"] == "CANCELLED"

                # Also deterministically verify non-cancellable rejection once status reaches PREPARING (30s+).
                assert (
                    await client.post("/api/cart/items", headers=h_b, json={"dish_id": "D0001", "quantity": 1})
                ).status_code == 200
                r_prev_b = await client.post("/api/orders/preview", headers=h_b, json={})
                assert r_prev_b.status_code == 200, r_prev_b.text
                r_place_b = await client.post(
                    "/api/orders/place",
                    headers=h_b,
                    json={"confirmation_id": r_prev_b.json()["confirmation_id"]},
                )
                assert r_place_b.status_code == 201, r_place_b.text
                order_b = r_place_b.json()
                sess_b = (await client.post("/api/chat/sessions", headers=h_b, json={})).json()["id"]
                with sf() as db:
                    placed_at_b = db.execute(
                        select(Order.placed_at).where(Order.id == uuid.UUID(order_b["id"]))
                    ).scalar_one()

                with patch(
                    "backend.app.services.order_service._utcnow",
                    return_value=placed_at_b + timedelta(seconds=35),
                ):
                    r_cn_late = await client.post(
                        f"/api/chat/sessions/{sess_b}/messages",
                        headers=h_b,
                        json={"ui_action": {"type": "cancel_order", "order_id": order_b["id"], "reason": "Too late"}},
                    )
                ev_late = _parse_sse(r_cn_late.text)
                err_late = next(d for e, d in ev_late if e == "error")
                assert err_late["code"] == "ORDER_NOT_CANCELLABLE", err_late
                assert not any(e == "order_cancelled" for e, _ in ev_late)
                with sf() as db:
                    status_b = db.execute(
                        select(Order.status).where(Order.id == uuid.UUID(order_b["id"]))
                    ).scalar_one()
                assert status_b == "PREPARING", status_b
                results.append(("08_ui_action_track_and_cancel", "PASS"))

                # 9. Cross-user chat session isolation (404 + IDOR_DENIED)
                assert (await client.get(f"/api/chat/sessions/{sess_id}", headers=h_b)).status_code == 404
                assert (
                    await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_b,
                        json={"content": "Sneaky"},
                    )
                ).status_code == 404
                results.append(("09_cross_user_session_isolation", "PASS"))

                # 10. Upstream Gemini failure recovers cleanly without leaking secrets
                with (
                    patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                    patch(
                        "backend.app.agent.orchestrator._default_gemini_client",
                        return_value=_ScriptedGeminiClient([RuntimeError("internal_secret_key")]),
                    ),
                ):
                    r_err = await client.post(
                        f"/api/chat/sessions/{sess_id}/messages",
                        headers=h_a,
                        json={"content": "Trigger error"},
                    )
                ev_err = _parse_sse(r_err.text)
                assert ev_err[0][0] == "error" and ev_err[0][1]["code"] == "UPSTREAM_LLM_ERROR"
                assert "internal_secret_key" not in r_err.text
                results.append(("10_llm_error_recovery", "PASS"))

                # 11. Audit logs & chat trace free of raw bearer tokens / confirmation IDs
                with sf() as db:
                    logs = db.execute(select(AuditLog).where(AuditLog.user_id.in_(created_user_ids))).scalars().all()
                    etypes = {log.event_type for log in logs}
                    for req_ev in ("AUTONOMOUS_ORDER_BLOCKED", "ADDRESS_HIJACK_BLOCKED", "INJECTION_DETECTED", "IDOR_DENIED"):
                        assert req_ev in etypes, f"Missing audit event {req_ev}"
                    for log in logs:
                        blob = json.dumps(log.event_metadata)
                        assert "twg_" not in blob and "cfm_" not in blob
                    msgs = db.execute(
                        select(ChatMessage).join(ChatSession).where(ChatSession.user_id.in_(created_user_ids))
                    ).scalars().all()
                    for m in msgs:
                        assert tok_a not in m.content
                        if m.tool_calls:
                            assert "twg_" not in json.dumps(m.tool_calls)
                            assert "cfm_" not in json.dumps(m.tool_calls)
                results.append(("11_no_raw_secrets_in_chat_or_audit", "PASS"))

                return results
            finally:
                if created_user_ids:
                    with sf() as db:
                        db.execute(delete(AuditLog).where(AuditLog.user_id.in_(created_user_ids)))
                        db.execute(delete(Order).where(Order.user_id.in_(created_user_ids)))
                        db.execute(delete(OrderConfirmation).where(OrderConfirmation.user_id.in_(created_user_ids)))
                        db.execute(delete(User).where(User.id.in_(created_user_ids)))
                        db.commit()


def run_chat_agent_suite() -> list[tuple[str, str]]:
    return anyio.run(_run_chat_agent_suite_async)


def test_chat_agent_suite() -> None:
    run_chat_agent_suite()


if __name__ == "__main__":
    for name, status in run_chat_agent_suite():
        print(f"{status}: {name}")
