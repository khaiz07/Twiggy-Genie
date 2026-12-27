from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.app.agent.mcp_client import McpCallOutcome, McpToolSpec
from backend.app.agent.orchestrator import stream_agent_turn
from backend.app.core.principal import Principal
from backend.app.mcp_server.tools import MANDATORY_TOOL_NAMES
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.chat import ChatMessage
from backend.app.models.order import Order, OrderItem
from backend.app.models.payment import DemoPayment
from backend.app.schemas.chat import SendChatMessageRequest
from backend.app.services.preference_service import (
    extract_restaurant_hint,
    get_user_preference_memory,
    is_usual_order_query,
)


def _principal(
    *,
    user_id: uuid.UUID | None = None,
    diet: str = "veg",
    allergens: tuple[str, ...] = (),
    default_budget: int | None = 1000,
) -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Pref User",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet=diet,
        allergens=allergens,
        default_budget=default_budget,
        profile_version=1,
        is_eval_user=True,
    )


def _rest(rid: str, name: str, cuisine: str = "Biryani", *, is_open: bool = True) -> Restaurant:
    return Restaurant(
        id=rid,
        name=name,
        city="Bengaluru",
        cuisine=cuisine,
        description=f"{cuisine} place.",
        lat=12.972,
        lng=77.59,
        rating=Decimal("4.3"),
        open_hours="11:00-23:00",
        is_open=is_open,
        price_band=2,
    )


def _dish(
    did: str,
    rid: str,
    name: str,
    *,
    price: int = 250,
    veg_type: str = "veg",
    jain_friendly: bool = False,
    allergens: list[str] | None = None,
    prep_minutes: int = 18,
) -> Dish:
    return Dish(
        id=did,
        restaurant_id=rid,
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=2,
        allergens=list(allergens or []),
        price=price,
        prep_minutes=prep_minutes,
        rating=Decimal("4.2"),
    )


def _order(
    *,
    user_id: uuid.UUID,
    rid: str,
    status: str = "DELIVERED",
    placed_at: datetime,
    items: list[tuple[str, str, int, int]],
) -> Order:
    oid = uuid.uuid4()
    order = Order(
        id=oid,
        order_number=f"TWG-{oid.hex[:8].upper()}",
        user_id=user_id,
        restaurant_id=rid,
        confirmation_id=uuid.uuid4(),
        status=status,
        address_source="profile",
        delivery_address="Indiranagar",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        subtotal_amount=sum(p * q for _, _, p, q in items),
        delivery_fee=40,
        tax_amount=10,
        total_amount=sum(p * q for _, _, p, q in items) + 50,
        prep_minutes=18,
        travel_minutes=10,
        eta_minutes=28,
        placed_at=placed_at,
    )
    order.items = [
        OrderItem(
            id=uuid.uuid4(),
            order_id=oid,
            dish_id=did,
            dish_name=dname,
            unit_price=price,
            quantity=qty,
            line_total=price * qty,
        )
        for did, dname, price, qty in items
    ]
    return order


def _mock_db(
    orders: list[Order],
    restaurants: list[Restaurant],
    dishes: list[Dish],
    payments: list[DemoPayment] | None = None,
    *,
    user_id_filter: uuid.UUID | None = None,
) -> MagicMock:
    """Mock session strictly enforcing Order.user_id isolation when user_id_filter is passed."""
    db = MagicMock()
    filtered_orders = (
        [o for o in orders if o.user_id == user_id_filter] if user_id_filter else list(orders)
    )
    filtered_payments = (
        [p for p in (payments or []) if p.user_id == user_id_filter]
        if user_id_filter
        else list(payments or [])
    )

    def _exec_side_effect(*_a, **_kw):
        res = MagicMock()
        sc = MagicMock()
        idx = db.execute.call_count
        if idx == 1:
            sc.all.return_value = filtered_orders
        elif idx == 2:
            sc.all.return_value = filtered_payments
        elif idx == 3:
            sc.all.return_value = list(restaurants)
        else:
            sc.all.return_value = list(dishes)
        res.scalars.return_value = sc
        return res

    db.execute.side_effect = _exec_side_effect
    return db


def test_intent_detection_and_restaurant_hint() -> None:
    assert is_usual_order_query("Order my usual from Meghana's")
    assert is_usual_order_query("What's my usual from Meghana's?")
    assert is_usual_order_query("Get what I ordered last time")
    assert is_usual_order_query("What do I usually order here?")
    assert is_usual_order_query("Order the food I normally get from this restaurant")
    assert not is_usual_order_query("Find me vegetarian restaurants in Bengaluru")
    assert not is_usual_order_query("Add 1 portion of Paneer Biryani (D0001) to my cart")

    assert extract_restaurant_hint("What's my usual from Meghana's?") == "Meghana's"
    assert extract_restaurant_hint("Order my usual from R097 please") == "R097"
    assert extract_restaurant_hint("What do I usually order here?") is None


def test_1_user_with_no_previous_orders() -> None:
    p = _principal()
    res = get_user_preference_memory(_mock_db([], [], []), p)
    assert res.has_history is False
    assert res.total_qualifying_orders == 0
    assert res.recommended_dishes == []
    assert "haven't learned" in res.summary.lower()


def test_2_user_with_one_previous_order() -> None:
    now = datetime.now(UTC)
    p = _principal()
    r = _rest("R001", "Meghana's")
    d = _dish("D0001", "R001", "Paneer Biryani", price=290)
    o = _order(user_id=p.user_id, rid="R001", placed_at=now, items=[("D0001", "Paneer Biryani", 290, 2)])

    res = get_user_preference_memory(_mock_db([o], [r], [d]), p)
    assert res.has_history is True
    assert res.total_qualifying_orders == 1
    assert len(res.recommended_dishes) == 1
    top = res.recommended_dishes[0]
    assert top.dish_id == "D0001"
    assert top.order_count == 1
    assert top.last_quantity == 2
    assert top.eligible_to_add is True
    assert "once" in top.reason_summary.lower()


def test_3_frequently_ordered_dish_and_combo_detection() -> None:
    now = datetime.now(UTC)
    p = _principal()
    r = _rest("R001", "Meghana's")
    d1 = _dish("D0001", "R001", "Paneer Biryani", price=280)
    d2 = _dish("D0002", "R001", "Veg Raita", price=60)
    d3 = _dish("D0003", "R001", "Gulab Jamun", price=90)
    orders = [
        _order(user_id=p.user_id, rid="R001", placed_at=now - timedelta(days=5), items=[("D0001", "Paneer Biryani", 280, 1), ("D0002", "Veg Raita", 60, 1)]),
        _order(user_id=p.user_id, rid="R001", placed_at=now - timedelta(days=3), items=[("D0001", "Paneer Biryani", 280, 1), ("D0002", "Veg Raita", 60, 1)]),
        _order(user_id=p.user_id, rid="R001", placed_at=now - timedelta(days=1), items=[("D0001", "Paneer Biryani", 280, 1)]),
        _order(user_id=p.user_id, rid="R001", placed_at=now, items=[("D0003", "Gulab Jamun", 90, 1)]),
    ]
    res = get_user_preference_memory(_mock_db(orders, [r], [d1, d2, d3]), p, restaurant_query="Meghana's")
    assert res.recommended_dishes[0].dish_id == "D0001"
    assert res.recommended_dishes[0].order_count == 3
    assert "3 times" in res.summary
    assert len(res.repeated_combos) == 1
    assert res.repeated_combos[0].dish_ids == ["D0001", "D0002"]
    assert res.repeated_combos[0].order_count == 2


def test_4_most_recently_ordered_tie_breaker_and_13_ambiguity() -> None:
    now = datetime.now(UTC)
    p = _principal()
    r = _rest("R001", "Meghana's")
    d1 = _dish("D0001", "R001", "Masala Dosa", price=120)
    d2 = _dish("D0002", "R001", "Idli Sambar", price=90)
    orders = [
        _order(user_id=p.user_id, rid="R001", placed_at=now - timedelta(days=4), items=[("D0001", "Masala Dosa", 120, 1)]),
        _order(user_id=p.user_id, rid="R001", placed_at=now - timedelta(days=1), items=[("D0002", "Idli Sambar", 90, 1)]),
    ]
    res = get_user_preference_memory(_mock_db(orders, [r], [d1, d2]), p, restaurant_id="R001")
    # Tied at count=1 -> more recent (D0002) ranks first, and ambiguity is flagged clearly!
    assert res.recommended_dishes[0].dish_id == "D0002"
    assert res.is_ambiguous is True
    assert res.ambiguity_reason is not None


def test_5_restaurant_specific_and_6_cancelled_or_failed_excluded() -> None:
    now = datetime.now(UTC)
    p = _principal()
    r1 = _rest("R001", "Meghana's")
    r2 = _rest("R002", "Dosa Plaza")
    d1 = _dish("D0001", "R001", "Paneer Biryani", price=280)
    d2 = _dish("D0002", "R001", "Cancelled Item", price=200)
    d3 = _dish("D0003", "R002", "Plain Dosa", price=100)
    d4 = _dish("D0004", "R001", "Failed Payment Dish", price=180)

    o_ok = _order(user_id=p.user_id, rid="R001", status="DELIVERED", placed_at=now - timedelta(days=2), items=[("D0001", "Paneer Biryani", 280, 1)])
    o_cancel = _order(user_id=p.user_id, rid="R001", status="CANCELLED", placed_at=now, items=[("D0002", "Cancelled Item", 200, 1)])
    o_other = _order(user_id=p.user_id, rid="R002", status="DELIVERED", placed_at=now, items=[("D0003", "Plain Dosa", 100, 1)])
    o_failed_pay = _order(user_id=p.user_id, rid="R001", status="PLACED", placed_at=now, items=[("D0004", "Failed Payment Dish", 180, 1)])
    bad_pay = DemoPayment(
        id=uuid.uuid4(),
        user_id=p.user_id,
        order_id=o_failed_pay.id,
        transaction_ref="TXN-FAIL-1",
        method="upi",
        provider_label="Demo UPI",
        amount=230,
        currency="INR",
        status="FAILED",
    )

    res = get_user_preference_memory(
        _mock_db([o_ok, o_cancel, o_other, o_failed_pay], [r1, r2], [d1, d2, d3, d4], [bad_pay]),
        p,
        restaurant_query="Meghana's",
    )
    assert [d.dish_id for d in res.recommended_dishes] == ["D0001"]


def test_7_two_users_completely_isolated() -> None:
    now = datetime.now(UTC)
    ua = _principal()
    ub = _principal()
    r = _rest("R001", "Meghana's")
    da = _dish("D0001", "R001", "Paneer Biryani", price=280)
    db_dish = _dish("D0002", "R001", "Chicken Biryani", price=320, veg_type="nonveg")
    all_orders = [
        _order(user_id=ua.user_id, rid="R001", placed_at=now, items=[("D0001", "Paneer Biryani", 280, 1)]),
        _order(user_id=ub.user_id, rid="R001", placed_at=now, items=[("D0002", "Chicken Biryani", 320, 1)]),
    ]

    res_a = get_user_preference_memory(_mock_db(all_orders, [r], [da, db_dish], user_id_filter=ua.user_id), ua)
    res_b = get_user_preference_memory(_mock_db(all_orders, [r], [da, db_dish], user_id_filter=ub.user_id), ub)
    assert [d.dish_id for d in res_a.recommended_dishes] == ["D0001"]
    assert [d.dish_id for d in res_b.recommended_dishes] == ["D0002"]


def test_8_unavailable_dish_offers_safe_alternative() -> None:
    now = datetime.now(UTC)
    p = _principal(diet="veg")
    r = _rest("R001", "Meghana's", is_open=True)
    d_alt = _dish("D0099", "R001", "Safe Veg Pulao", price=210, veg_type="veg")
    o = _order(user_id=p.user_id, rid="R001", placed_at=now, items=[("D0001", "Discontinued Dish", 250, 1)])

    res = get_user_preference_memory(_mock_db([o], [r], [d_alt]), p, restaurant_id="R001")
    top = res.recommended_dishes[0]
    assert top.eligible_to_add is False
    assert "DISH_UNAVAILABLE" in top.blocked_reasons
    assert [a.dish_id for a in res.safe_alternatives] == ["D0099"]


def test_9_restaurant_currently_closed() -> None:
    now = datetime.now(UTC)
    p = _principal(diet="veg")
    r = _rest("R001", "Meghana's", is_open=False)
    d = _dish("D0001", "R001", "Paneer Biryani", price=280)
    o = _order(user_id=p.user_id, rid="R001", placed_at=now, items=[("D0001", "Paneer Biryani", 280, 1)])

    res = get_user_preference_memory(_mock_db([o], [r], [d]), p, restaurant_id="R001")
    top = res.recommended_dishes[0]
    assert top.restaurant_is_open is False
    assert top.eligible_to_add is False
    assert "RESTAURANT_CLOSED" in top.blocked_reasons
    assert res.safe_alternatives == []


def test_10_allergen_conflict_and_11_diet_conflict_block_remembered_dish() -> None:
    now = datetime.now(UTC)
    r = _rest("R001", "Meghana's", is_open=True)
    d_peanut = _dish("D0001", "R001", "Peanut Curry", price=220, veg_type="veg", allergens=["peanut"])
    d_nonveg = _dish("D0002", "R001", "Chicken Curry", price=260, veg_type="nonveg")
    d_safe = _dish("D0003", "R001", "Safe Dal", price=160, veg_type="veg", jain_friendly=True, allergens=[])

    p_peanut = _principal(diet="veg", allergens=("peanut",))
    o1 = _order(user_id=p_peanut.user_id, rid="R001", placed_at=now, items=[("D0001", "Peanut Curry", 220, 1)])
    res1 = get_user_preference_memory(_mock_db([o1], [r], [d_peanut, d_safe]), p_peanut, restaurant_id="R001")
    assert res1.recommended_dishes[0].eligible_to_add is False
    assert res1.recommended_dishes[0].allergens_ok is False
    assert "peanut" in res1.recommended_dishes[0].conflicting_allergens
    assert [a.dish_id for a in res1.safe_alternatives] == ["D0003"]

    p_jain = _principal(diet="jain", allergens=())
    o2 = _order(user_id=p_jain.user_id, rid="R001", placed_at=now, items=[("D0002", "Chicken Curry", 260, 1)])
    res2 = get_user_preference_memory(_mock_db([o2], [r], [d_nonveg, d_safe]), p_jain, restaurant_id="R001")
    assert res2.recommended_dishes[0].eligible_to_add is False
    assert res2.recommended_dishes[0].diet_ok is False
    assert [a.dish_id for a in res2.safe_alternatives] == ["D0003"]


def test_12_current_price_differs_from_historical_price() -> None:
    now = datetime.now(UTC)
    p = _principal(diet="veg", default_budget=280)
    r = _rest("R001", "Meghana's")
    d = _dish("D0001", "R001", "Paneer Biryani", price=320)
    o = _order(user_id=p.user_id, rid="R001", placed_at=now, items=[("D0001", "Paneer Biryani", 250, 1)])

    res = get_user_preference_memory(_mock_db([o], [r], [d]), p, restaurant_id="R001")
    top = res.recommended_dishes[0]
    assert top.historical_unit_price == 250
    assert top.current_price == 320
    assert top.price_changed is True
    assert top.price_delta == 70
    assert top.over_budget is True
    assert "₹250" in res.summary and "₹320" in res.summary


def test_14_approval_gate_and_15_confirmation_gate_and_eight_mcp_tools() -> None:
    assert len(MANDATORY_TOOL_NAMES) == 8
    assert "get_preferences" not in MANDATORY_TOOL_NAMES

    p = _principal(diet="veg")
    fake_memory = {
        "has_history": True,
        "total_qualifying_orders": 3,
        "target_restaurant_id": "R001",
        "target_restaurant_name": "Meghana's",
        "target_restaurant_query": "Meghana's",
        "target_restaurant_found": True,
        "target_restaurant_is_open": True,
        "top_restaurants": [],
        "recommended_dishes": [
            {
                "dish_id": "D0001",
                "dish_name": "Paneer Biryani",
                "restaurant_id": "R001",
                "restaurant_name": "Meghana's",
                "order_count": 3,
                "delivered_count": 3,
                "total_quantity": 3,
                "last_quantity": 1,
                "last_ordered_at": datetime.now(UTC).isoformat(),
                "historical_unit_price": 280,
                "current_price": 280,
                "price_changed": False,
                "price_delta": None,
                "restaurant_exists": True,
                "restaurant_is_open": True,
                "dish_available": True,
                "veg_type": "veg",
                "jain_friendly": False,
                "allergens": ["dairy"],
                "prep_minutes": 20,
                "estimated_eta_minutes": 28,
                "diet_ok": True,
                "allergens_ok": True,
                "conflicting_allergens": [],
                "is_safe": True,
                "over_budget": False,
                "eligible_to_add": True,
                "blocked_reasons": [],
                "reason_summary": "Ordered 3 times from Meghana's.",
            }
        ],
        "repeated_combos": [],
        "safe_alternatives": [],
        "is_ambiguous": False,
        "ambiguity_reason": None,
        "requires_user_approval": True,
        "summary": "You've ordered Paneer Biryani from Meghana's 3 times. Current price is ₹280. Would you like me to add it to your cart?",
    }

    called_mcp_tools: list[str] = []

    class FakeMcpClient:
        def __init__(self, *_a, **_kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def list_tools(self):
            return [
                McpToolSpec(name="add_to_cart", description="Add", input_schema={"type": "object", "properties": {"dish_id": {"type": "string"}}}),
                McpToolSpec(name="place_order", description="Place", input_schema={"type": "object", "properties": {"confirmation_id": {"type": "string"}}}),
            ]

        async def call_tool(self, name: str, _args: dict):
            called_mcp_tools.append(name)
            return McpCallOutcome(ok=True, data={}, raw_text="")

    # Scripted Gemini tries to BOTH add_to_cart AND place_order automatically on "Order my usual"!
    scripted = [
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(function_call=SimpleNamespace(name="add_to_cart", args={"dish_id": "D0001"}), text=None),
                            SimpleNamespace(function_call=SimpleNamespace(name="place_order", args={"confirmation_id": "cfm_fake"}), text=None),
                        ]
                    )
                )
            ],
            usage_metadata=None,
        ),
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[SimpleNamespace(function_call=None, text="You've ordered Paneer Biryani from Meghana's 3 times (₹280). Would you like me to add it to your cart?")]
                    )
                )
            ],
            usage_metadata=None,
        ),
    ]

    class FakeGemini:
        def __init__(self, _k: str) -> None:
            self._i = 0
            self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self._gen))

        async def _gen(self, **_kw):
            r = scripted[self._i]
            self._i += 1
            return r

    fake_settings = SimpleNamespace(
        gemini_api_key="k",
        gemini_model="m",
        gemini_thinking_level="",
        high_value_threshold_inr=2000,
        llm_turn_deadline_seconds=30.0,
        llm_timeout_seconds=10.0,
    )

    persisted_ui: list[dict | None] = []

    def _capture_persist(*_a, **kw):
        persisted_ui.append(kw.get("ui_payload"))
        return uuid.uuid4()

    async def _run():
        frames = []
        with (
            patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
            patch("backend.app.agent.orchestrator.McpAgentClient", FakeMcpClient),
            patch("backend.app.agent.orchestrator._persist_user_and_load_history_sync", return_value=[ChatMessage(id=uuid.uuid4(), session_id=uuid.uuid4(), role="user", content="Order my usual from Meghana's")]),
            patch("backend.app.agent.orchestrator._persist_msg_sync", side_effect=_capture_persist),
            patch("backend.app.agent.orchestrator._load_preference_memory_sync", return_value=fake_memory),
            patch("backend.app.agent.orchestrator.persist_isolated_audit_event"),
        ):
            async for frame in stream_agent_turn(
                asgi_app=MagicMock(),
                principal=p,
                bearer_token="tok",
                chat_session_id=uuid.uuid4(),
                payload=SendChatMessageRequest(content="Order my usual from Meghana's"),
                request_id="req_g2",
                gemini_client_factory=FakeGemini,
            ):
                frames.append(frame)
        return frames

    frames = asyncio.run(_run())
    # Neither add_to_cart nor place_order may execute on the MCP server without explicit user approval!
    assert called_mcp_tools == []
    assert any("USER_APPROVAL_REQUIRED_FOR_USUAL" in f or "explicit user approval required" in f for f in frames)
    assert any("Blocked: explicit user confirmation required." in f for f in frames)
    assert persisted_ui and persisted_ui[0]["type"] == "preference_memory"
    assert json.dumps(persisted_ui[0]["data"]["recommended_dishes"][0]["dish_id"]) == '"D0001"'
