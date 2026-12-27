from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from backend.app.agent.mcp_client import McpCallOutcome, McpToolSpec
from backend.app.agent.orchestrator import _sanitize_tool_args_for_trace, stream_agent_turn
from backend.app.agent.prompts import build_system_prompt
from backend.app.agent.sanitizer import compact_tool_payload_for_llm
from backend.app.core.errors import (
    AllergenViolationError,
    CartRestaurantConflictError,
    DietViolationError,
    ResourceNotFoundError,
    RestaurantClosedError,
    ValidationDomainError,
)
from backend.app.core.principal import Principal
from backend.app.mcp_server.schemas import TOOL_INPUT_MODELS
from backend.app.mcp_server.server import build_mcp_server
from backend.app.models.cart import Cart, CartItem
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.chat import ChatMessage
from backend.app.schemas.cart import MAX_CART_ITEM_QUANTITY, AddCartItemRequest
from backend.app.schemas.chat import SendChatMessageRequest
from backend.app.services.cart_service import add_to_cart


def _principal(
    *,
    diet: str = "veg",
    allergens: tuple[str, ...] = (),
    default_budget: int | None = 500,
) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Swap Tester",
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


def _rest(rid: str, name: str, *, is_open: bool = True) -> Restaurant:
    return Restaurant(
        id=rid,
        name=name,
        city="Bengaluru",
        cuisine="North Indian",
        description=f"{name} kitchen.",
        lat=12.972,
        lng=77.59,
        rating=Decimal("4.4"),
        open_hours="10:00-23:00",
        is_open=is_open,
        price_band=2,
    )


def _dish(
    did: str,
    rid: str,
    name: str,
    *,
    price: int = 220,
    veg_type: str = "veg",
    jain_friendly: bool = False,
    spice_level: int = 2,
    prep_minutes: int = 15,
    allergens: list[str] | None = None,
) -> Dish:
    return Dish(
        id=did,
        restaurant_id=rid,
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=spice_level,
        allergens=list(allergens or []),
        price=price,
        prep_minutes=prep_minutes,
        rating=Decimal("4.3"),
    )


def _make_stateful_cart_session(
    *,
    cart: Cart,
    items: list[CartItem],
    restaurants: dict[str, Restaurant],
    dishes: dict[str, Dish],
) -> tuple[MagicMock, list[CartItem], dict[str, int]]:
    """In-memory transactional fake session supporting add, delete, rollback, and confirmations."""
    db = MagicMock()
    live_items: list[CartItem] = list(items)
    stats = {"confirmations_invalidated": 0, "rollbacks": 0, "commits": 0, "deletes": 0}
    snapshot = {
        "items": [(ci, ci.quantity) for ci in live_items],
        "restaurant_id": cart.restaurant_id,
        "version": cart.version,
    }

    def _exec(stmt, *_a, **_kw):
        sql = str(stmt).lower()
        res = MagicMock()

        if sql.startswith("delete from cart_items"):
            live_items.clear()
            stats["deletes"] += 1
            return res

        if sql.startswith("update order_confirmations"):
            stats["confirmations_invalidated"] += 1
            return res

        if "from carts" in sql:
            res.scalar_one_or_none.return_value = cart
            res.scalar_one.return_value = cart
            return res

        if "from dishes join restaurants" in sql:
            params = stmt.compile().params
            did = next((v for k, v in params.items() if "id" in k), None)
            dish = dishes.get(did)
            res.one_or_none.return_value = None if dish is None else (dish, restaurants[dish.restaurant_id])
            return res

        if "from cart_items join dishes" in sql:
            if "dishes.name" in sql or "dishes.price" in sql:
                res.all.return_value = [(ci, dishes[ci.dish_id]) for ci in live_items if ci.dish_id in dishes]
            else:
                res.all.return_value = [(ci, dishes[ci.dish_id].restaurant_id) for ci in live_items]
            return res

        if "from restaurants" in sql:
            params = stmt.compile().params
            rid = next((v for k, v in params.items() if "id" in k), None)
            res.scalar_one_or_none.return_value = restaurants.get(rid)
            return res

        res.all.return_value = []
        res.scalar_one_or_none.return_value = None
        return res

    def _add(obj):
        if isinstance(obj, CartItem):
            live_items.append(obj)

    def _delete(obj):
        if isinstance(obj, CartItem) and obj in live_items:
            live_items.remove(obj)
            stats["deletes"] += 1

    def _commit():
        stats["commits"] += 1
        snapshot["items"] = [(ci, ci.quantity) for ci in live_items]
        snapshot["restaurant_id"] = cart.restaurant_id
        snapshot["version"] = cart.version

    def _rollback():
        stats["rollbacks"] += 1
        live_items.clear()
        for ci, qty in snapshot["items"]:
            ci.quantity = qty
            live_items.append(ci)
        cart.restaurant_id = snapshot["restaurant_id"]
        cart.version = snapshot["version"]

    db.execute.side_effect = _exec
    db.add.side_effect = _add
    db.delete.side_effect = _delete
    db.flush.return_value = None
    db.commit.side_effect = _commit
    db.rollback.side_effect = _rollback
    db.refresh.return_value = None
    return db, live_items, stats


def _seed_catalog():
    r1 = _rest("R001", "Spice Hub", is_open=True)
    r2 = _rest("R002", "Other Bistro", is_open=True)
    r_closed = _rest("R003", "Closed Dhaba", is_open=False)
    dishes = {
        "D001": _dish("D001", "R001", "Paneer Tikka Masala", price=300, spice_level=3, prep_minutes=20, allergens=["dairy"]),
        "D002": _dish("D002", "R001", "Mild Dal Tadka", price=180, spice_level=1, prep_minutes=12),
        "D003": _dish("D003", "R001", "Butter Naan", price=60, spice_level=0, prep_minutes=8),
        "D004": _dish("D004", "R001", "Peanut Curry", price=240, spice_level=1, allergens=["peanut"]),
        "D005": _dish("D005", "R001", "Chicken Korma", price=320, veg_type="nonveg", spice_level=1),
        "D006": _dish("D006", "R002", "Mild Veg Pulao", price=210, spice_level=1),
        "D007": _dish("D007", "R003", "Mild Khichdi", price=160, spice_level=0),
    }
    return {"R001": r1, "R002": r2, "R003": r_closed}, dishes


class TestReplaceSchemaAndMcpContract:
    def test_schema_supports_optional_replace_dish_id_and_preserves_defaults(self) -> None:
        default_req = AddCartItemRequest(dish_id="D001")
        assert default_req.quantity == 1
        assert default_req.replace_cart is False
        assert default_req.replace_dish_id is None
        assert default_req.mode == "increment"

        swap_inherit = AddCartItemRequest(dish_id="  D002  ", replace_dish_id="  D001  ")
        assert swap_inherit.dish_id == "D002"
        assert swap_inherit.replace_dish_id == "D001"
        assert swap_inherit.quantity is None
        assert swap_inherit.replace_cart is False

        swap_explicit = AddCartItemRequest(dish_id="D002", replace_dish_id="D001", quantity=3)
        assert swap_explicit.quantity == 3

        for bad_replace in ("", "   ", 123, True, "D" * 65):
            with pytest.raises(ValidationError):
                AddCartItemRequest(dish_id="D002", replace_dish_id=bad_replace)  # type: ignore[arg-type]

        with pytest.raises(ValidationError):
            AddCartItemRequest(dish_id="D002", replace_dish_id="D001", unknown_field="x")  # type: ignore[call-arg]

    def test_mcp_keeps_exact_eight_tools_and_exposes_replace_dish_id(self) -> None:
        mcp, _mgr = build_mcp_server()
        tools = asyncio.run(mcp.list_tools())
        assert len(tools) == 8
        assert set(TOOL_INPUT_MODELS.keys()) == {t.name for t in tools}

        add_tool = next(t for t in tools if t.name == "add_to_cart")
        schema = add_tool.inputSchema
        assert "replace_dish_id" in schema["properties"]
        assert schema.get("additionalProperties") is False
        assert add_tool.outputSchema is not None


class TestAtomicDishReplacementSuccessAndIntegrity:
    def test_replace_paneer_inherits_quantity_preserves_other_items_and_updates_totals(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal(default_budget=600)
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=2)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=2)
        naan = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D003", quantity=3)
        db, live, stats = _make_stateful_cart_session(cart=cart, items=[paneer, naan], restaurants=rests, dishes=dishes)

        resp = add_to_cart(
            db,
            p,
            AddCartItemRequest(dish_id="D002", replace_dish_id="D001"),
            channel="mcp",
        )

        assert resp.restaurant is not None and resp.restaurant.id == "R001"
        by_id = {i.dish_id: i for i in resp.items}
        assert "D001" not in by_id
        assert by_id["D002"].quantity == 2  # inherited from Paneer x2
        assert by_id["D002"].spice_level == 1
        assert by_id["D003"].quantity == 3  # unrelated item preserved
        assert resp.subtotal_amount == 2 * 180 + 3 * 60
        assert resp.total_amount == resp.subtotal_amount + resp.delivery_fee + resp.tax_amount
        assert resp.max_prep_minutes == 12  # dropped from Paneer's 20m to Dal's 12m
        assert resp.estimated_eta_minutes is not None
        assert resp.version == 3
        assert stats["confirmations_invalidated"] == 1
        assert stats["commits"] == 1
        assert stats["rollbacks"] == 0
        assert {ci.dish_id for ci in live} == {"D002", "D003"}

    def test_replace_with_explicit_quantity_and_recalculates_over_budget(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal(default_budget=500)
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=1)
        db, _live, _stats = _make_stateful_cart_session(cart=cart, items=[paneer], restaurants=rests, dishes=dishes)

        resp = add_to_cart(
            db,
            p,
            AddCartItemRequest(dish_id="D002", replace_dish_id="D001", quantity=4),
            channel="mcp",
        )
        assert len(resp.items) == 1
        assert resp.items[0].dish_id == "D002"
        assert resp.items[0].quantity == 4
        assert resp.subtotal_amount == 4 * 180
        assert resp.over_budget is True
        assert any("budget" in w.lower() for w in resp.warnings)

    def test_replace_dish_with_itself_is_safe(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal()
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=2)
        db, live, _stats = _make_stateful_cart_session(cart=cart, items=[paneer], restaurants=rests, dishes=dishes)

        # No quantity specified -> stays 2, never deleted.
        resp1 = add_to_cart(db, p, AddCartItemRequest(dish_id="D001", replace_dish_id="D001"))
        assert len(live) == 1
        assert resp1.items[0].dish_id == "D001"
        assert resp1.items[0].quantity == 2

        # Explicit quantity with mode=set -> sets to 3 safely.
        resp2 = add_to_cart(db, p, AddCartItemRequest(dish_id="D001", replace_dish_id="D001", quantity=3, mode="set"))
        assert len(live) == 1
        assert resp2.items[0].quantity == 3

    def test_replace_when_target_dish_already_in_cart_merges_without_losing_quantity(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal()
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=1)
        dal = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D002", quantity=2)
        db, live, _stats = _make_stateful_cart_session(cart=cart, items=[paneer, dal], restaurants=rests, dishes=dishes)

        resp = add_to_cart(db, p, AddCartItemRequest(dish_id="D002", replace_dish_id="D001"))
        assert [ci.dish_id for ci in live] == ["D002"]
        assert resp.items[0].dish_id == "D002"
        assert resp.items[0].quantity == 3  # 2 existing + 1 inherited

    def test_replace_enforces_max_quantity_and_rolls_back_cleanly(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal()
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=5)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=2)
        dal = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D002", quantity=MAX_CART_ITEM_QUANTITY)
        db, live, stats = _make_stateful_cart_session(cart=cart, items=[paneer, dal], restaurants=rests, dishes=dishes)

        with pytest.raises(ValidationDomainError):
            add_to_cart(db, p, AddCartItemRequest(dish_id="D002", replace_dish_id="D001"))

        assert stats["rollbacks"] == 1
        assert cart.version == 5
        assert {ci.dish_id: ci.quantity for ci in live} == {"D001": 2, "D002": MAX_CART_ITEM_QUANTITY}


class TestAtomicDishReplacementSafety:
    @pytest.mark.parametrize(
        ("user_allergens", "diet", "target_dish_id", "exc_cls"),
        [
            (("nuts",), "veg", "D004", AllergenViolationError),
            ((), "veg", "D005", DietViolationError),
            ((), "veg", "D007", RestaurantClosedError),
            ((), "veg", "D999", ResourceNotFoundError),
        ],
    )
    def test_unsafe_or_missing_replacement_preserves_original_cart(
        self,
        user_allergens: tuple[str, ...],
        diet: str,
        target_dish_id: str,
        exc_cls: type[Exception],
    ) -> None:
        rests, dishes = _seed_catalog()
        p = _principal(diet=diet, allergens=user_allergens)
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=3)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=2)
        naan = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D003", quantity=1)
        db, live, stats = _make_stateful_cart_session(cart=cart, items=[paneer, naan], restaurants=rests, dishes=dishes)

        with patch("backend.app.services.cart_service._persist_rejection_audit"):
            with pytest.raises(exc_cls):
                add_to_cart(db, p, AddCartItemRequest(dish_id=target_dish_id, replace_dish_id="D001"))

        assert stats["rollbacks"] == 1
        assert stats["commits"] == 0
        assert stats["deletes"] == 0
        assert cart.version == 3
        assert {ci.dish_id: ci.quantity for ci in live} == {"D001": 2, "D003": 1}

    def test_old_dish_not_in_cart_fails_safely(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal()
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
        naan = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D003", quantity=1)
        db, live, stats = _make_stateful_cart_session(cart=cart, items=[naan], restaurants=rests, dishes=dishes)

        with pytest.raises(ResourceNotFoundError):
            add_to_cart(db, p, AddCartItemRequest(dish_id="D002", replace_dish_id="D001"))

        assert stats["rollbacks"] == 1
        assert {ci.dish_id: ci.quantity for ci in live} == {"D003": 1}

    def test_cross_restaurant_replacement_rejected_without_replace_cart(self) -> None:
        rests, dishes = _seed_catalog()
        p = _principal()
        cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=4)
        paneer = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D001", quantity=2)
        db, live, stats = _make_stateful_cart_session(cart=cart, items=[paneer], restaurants=rests, dishes=dishes)

        with patch("backend.app.services.cart_service._persist_rejection_audit"):
            with pytest.raises(CartRestaurantConflictError):
                add_to_cart(db, p, AddCartItemRequest(dish_id="D006", replace_dish_id="D001", replace_cart=False))

        assert stats["rollbacks"] == 1
        assert cart.restaurant_id == "R001"
        assert {ci.dish_id: ci.quantity for ci in live} == {"D001": 2}


class TestAgentSanitizerAndPromptIntegration:
    def test_compaction_preserves_spice_level_on_cart_tools(self) -> None:
        cart_payload = {
            "version": 2,
            "restaurant": {"id": "R001", "name": "Spice Hub", "is_open": True},
            "items": [
                {
                    "dish_id": "D001",
                    "name": "Paneer Tikka Masala",
                    "veg_type": "veg",
                    "jain_friendly": False,
                    "spice_level": 3,
                    "allergens": ["dairy"],
                    "unit_price": 300,
                    "quantity": 1,
                    "line_total": 300,
                    "prep_minutes": 20,
                }
            ],
            "item_count": 1,
            "total_amount": 350,
            "warnings": [],
            "has_stale_safety_issues": False,
            "safety_issues": [],
        }
        for tool_name in ("add_to_cart", "view_cart"):
            compact = compact_tool_payload_for_llm(tool_name, cart_payload, ok=True)
            assert compact["items"][0]["spice_level"] == 3

    def test_trace_sanitizer_and_prompt_include_swap_workflow(self) -> None:
        safe = _sanitize_tool_args_for_trace(
            {"dish_id": "D002", "replace_dish_id": "D001", "replace_cart": False}
        )
        assert safe == {"dish_id": "D002", "replace_dish_id": "D001", "replace_cart": False}

        prompt = build_system_prompt(_principal())
        assert "replace_dish_id" in prompt
        assert "spice_level" in prompt
        assert "Never set `replace_cart=true` for a same-restaurant swap" in prompt

    def test_agent_swap_uses_mcp_and_blocks_autonomous_place_order(self) -> None:
        p = _principal()
        session_id = uuid.uuid4()
        called: list[tuple[str, dict]] = []

        class _FakeMcpClient:
            def __init__(self, *_a, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

            async def list_tools(self):
                return [
                    McpToolSpec(name="add_to_cart", description="add/replace", input_schema={"type": "object"}),
                    McpToolSpec(name="place_order", description="place", input_schema={"type": "object"}),
                ]

            async def call_tool(self, name, args):
                called.append((name, dict(args)))
                payload = {
                    "version": 3,
                    "restaurant": {"id": "R001", "name": "Spice Hub", "is_open": True},
                    "items": [
                        {
                            "dish_id": "D002",
                            "name": "Mild Dal Tadka",
                            "veg_type": "veg",
                            "jain_friendly": False,
                            "spice_level": 1,
                            "allergens": [],
                            "unit_price": 180,
                            "quantity": 1,
                            "line_total": 180,
                            "prep_minutes": 12,
                        }
                    ],
                    "item_count": 1,
                    "total_amount": 220,
                    "warnings": [],
                    "has_stale_safety_issues": False,
                    "safety_issues": [],
                }
                return McpCallOutcome(ok=True, data=payload, raw_text=json.dumps(payload))

        steps = [
            SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            role="model",
                            parts=[
                                SimpleNamespace(
                                    function_call=SimpleNamespace(
                                        name="add_to_cart",
                                        args={
                                            "dish_id": "D002",
                                            "replace_dish_id": "D001",
                                            "replace_cart": False,
                                        },
                                    ),
                                    text=None,
                                ),
                                SimpleNamespace(
                                    function_call=SimpleNamespace(
                                        name="place_order",
                                        args={"confirmation_id": "cfm_fake"},
                                    ),
                                    text=None,
                                ),
                            ],
                        )
                    )
                ],
                usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15),
            ),
            SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            role="model",
                            parts=[SimpleNamespace(function_call=None, text="Swapped paneer for Mild Dal Tadka (D002). Please confirm before ordering.")],
                        )
                    )
                ],
                usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15),
            ),
        ]

        class _FakeGemini:
            def __init__(self, _k: str) -> None:
                self.aio = SimpleNamespace(models=self)

            async def generate_content(self, **_kw):
                return steps.pop(0)

        fake_settings = SimpleNamespace(
            gemini_api_key="test-key",
            gemini_model="gemini-3.5-flash-lite",
            gemini_thinking_level="low",
            high_value_threshold_inr=2000,
            llm_turn_deadline_seconds=30.0,
            llm_timeout_seconds=10.0,
        )

        async def _run():
            events = []
            with (
                patch("backend.app.agent.orchestrator.McpAgentClient", _FakeMcpClient),
                patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
                patch(
                    "backend.app.agent.orchestrator._persist_user_and_load_history_sync",
                    return_value=[ChatMessage(id=uuid.uuid4(), session_id=session_id, role="user", content="Swap the paneer for something less spicy")],
                ),
                patch("backend.app.agent.orchestrator._persist_msg_sync", return_value=uuid.uuid4()),
                patch("backend.app.agent.orchestrator.scan_and_frame_tool_payload", side_effect=lambda _t, data, **_kw: (data, [])),
                patch("backend.app.agent.orchestrator.persist_isolated_audit_event") as audit_mock,
            ):
                async for ev in stream_agent_turn(
                    asgi_app=MagicMock(),
                    principal=p,
                    bearer_token="twg_test_token",
                    chat_session_id=session_id,
                    payload=SendChatMessageRequest(content="Swap the paneer for something less spicy"),
                    request_id="req-swap-1",
                    gemini_client_factory=_FakeGemini,
                ):
                    events.append(ev)
                return events, audit_mock

        events, audit_mock = asyncio.run(_run())
        assert called == [
            ("add_to_cart", {"dish_id": "D002", "replace_dish_id": "D001", "replace_cart": False})
        ]
        assert any("explicit user confirmation" in e for e in events)
        assert any("replace_dish_id" in e and "D001" in e for e in events)
        assert any(
            call.kwargs.get("event_type") == "AUTONOMOUS_ORDER_BLOCKED"
            for call in audit_mock.call_args_list
        )
        assert not any(name == "place_order" for name, _args in called)
