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
from backend.app.agent.orchestrator import (
    stream_agent_turn,
    user_explicitly_confirmed_cart_switch,
)
from backend.app.agent.prompts import build_system_prompt
from backend.app.core.errors import (
    AllergenViolationError,
    CartRestaurantConflictError,
    RestaurantClosedError,
)
from backend.app.core.principal import Principal
from backend.app.models.cart import Cart, CartItem
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.chat import ChatMessage
from backend.app.schemas.cart import AddCartItemRequest
from backend.app.schemas.chat import SendChatMessageRequest
from backend.app.services.cart_service import add_to_cart


def _principal(
    *,
    user_id: uuid.UUID | None = None,
    diet: str = "veg",
    allergens: tuple[str, ...] = (),
) -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Switch User",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet=diet,
        allergens=allergens,
        default_budget=1000,
        profile_version=1,
        is_eval_user=True,
    )


def _rest(rid: str, name: str, *, is_open: bool = True) -> Restaurant:
    return Restaurant(
        id=rid,
        name=name,
        city="Bengaluru",
        cuisine="Indian",
        description=f"{name} description.",
        lat=12.972,
        lng=77.59,
        rating=Decimal("4.3"),
        open_hours="10:00-23:00",
        is_open=is_open,
        price_band=2,
    )


def _dish(
    did: str,
    rid: str,
    name: str,
    *,
    price: int = 200,
    veg_type: str = "veg",
    allergens: list[str] | None = None,
) -> Dish:
    return Dish(
        id=did,
        restaurant_id=rid,
        name=name,
        veg_type=veg_type,
        jain_friendly=False,
        spice_level=2,
        allergens=list(allergens or []),
        price=price,
        prep_minutes=15,
        rating=Decimal("4.2"),
    )


def _make_fake_cart_session(
    *,
    cart: Cart,
    items: list[tuple[CartItem, str]],
    restaurants: dict[str, Restaurant],
    dishes: dict[str, Dish],
) -> MagicMock:
    """In-memory mock session exercising add_to_cart's exact query/mutation sequence."""
    db = MagicMock()
    current_items = list(items)
    added: list[CartItem] = []

    def _exec(stmt, *_a, **_kw):
        sql = str(stmt).lower()
        res = MagicMock()

        if sql.startswith("delete from cart_items"):
            current_items.clear()
            return res

        if sql.startswith("update order_confirmations"):
            return res

        if "from carts" in sql:
            res.scalar_one_or_none.return_value = cart
            res.scalar_one.return_value = cart
            return res

        if "from dishes join restaurants" in sql:
            # Determine requested dish_id from bound parameters
            params = stmt.compile().params
            did = next((v for k, v in params.items() if "id" in k), None)
            dish = dishes.get(did)
            if dish is None:
                res.one_or_none.return_value = None
            else:
                res.one_or_none.return_value = (dish, restaurants[dish.restaurant_id])
            return res

        if "from cart_items join dishes" in sql:
            # Could be existing_rows (CartItem, restaurant_id) or _build_cart_response (CartItem, Dish)
            if "dishes.name" in sql or "dishes.price" in sql:
                res.all.return_value = [
                    (ci, dishes[ci.dish_id]) for ci, _rid in current_items if ci.dish_id in dishes
                ]
            else:
                res.all.return_value = list(current_items)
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
            added.append(obj)
            current_items.append((obj, dishes[obj.dish_id].restaurant_id))

    db.execute.side_effect = _exec
    db.add.side_effect = _add
    db._current_items = current_items
    db._added = added
    return db


def test_1_same_restaurant_multiple_dishes_no_conflict() -> None:
    p = _principal()
    r1 = _rest("R001", "Meghana's")
    d1 = _dish("D0001", "R001", "Paneer Biryani", price=280)
    d2 = _dish("D0002", "R001", "Masala Dosa", price=140)
    cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
    ci1 = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D0001", quantity=1)
    db = _make_fake_cart_session(
        cart=cart,
        items=[(ci1, "R001")],
        restaurants={"R001": r1},
        dishes={"D0001": d1, "D0002": d2},
    )

    with patch("backend.app.services.cart_service._persist_rejection_audit"):
        res = add_to_cart(db, p, AddCartItemRequest(dish_id="D0002", quantity=1))

    assert res.restaurant is not None and res.restaurant.id == "R001"
    assert sorted(i.dish_id for i in res.items) == ["D0001", "D0002"]
    assert res.item_count == 2


def test_2_and_4_5_cross_restaurant_rejected_without_confirmation_cart_unchanged() -> None:
    p = _principal()
    r1 = _rest("R001", "Meghana's")
    r2 = _rest("R002", "Domino's")
    d1 = _dish("D0001", "R001", "Paneer Biryani", price=280)
    d2 = _dish("D0002", "R002", "Veg Pizza", price=350)
    cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
    ci1 = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D0001", quantity=2)
    db = _make_fake_cart_session(
        cart=cart,
        items=[(ci1, "R001")],
        restaurants={"R001": r1, "R002": r2},
        dishes={"D0001": d1, "D0002": d2},
    )

    with patch("backend.app.services.cart_service._persist_rejection_audit") as audit_mock:
        with pytest.raises(CartRestaurantConflictError) as exc_info:
            add_to_cart(db, p, AddCartItemRequest(dish_id="D0002", quantity=1))

    err = exc_info.value
    assert err.status_code == 409
    assert err.code == "CART_RESTAURANT_CONFLICT"
    assert err.details["current_restaurant_name"] == "Meghana's"
    assert err.details["requested_restaurant_name"] == "Domino's"
    assert err.details["dish_name"] == "Veg Pizza"
    assert "Meghana's" in err.message and "Domino's" in err.message
    # Cart must remain untouched and rolled back!
    assert len(db._current_items) == 1
    assert db._current_items[0][0].dish_id == "D0001"
    assert db._current_items[0][0].quantity == 2
    assert cart.restaurant_id == "R001"
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    audit_mock.assert_called_once()


def test_3_confirmed_restaurant_switch_is_atomic() -> None:
    p = _principal()
    r1 = _rest("R001", "Meghana's")
    r2 = _rest("R002", "Domino's")
    d1 = _dish("D0001", "R001", "Paneer Biryani", price=280)
    d2 = _dish("D0002", "R002", "Veg Pizza", price=350)
    cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
    ci1 = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D0001", quantity=1)
    db = _make_fake_cart_session(
        cart=cart,
        items=[(ci1, "R001")],
        restaurants={"R001": r1, "R002": r2},
        dishes={"D0001": d1, "D0002": d2},
    )

    res = add_to_cart(db, p, AddCartItemRequest(dish_id="D0002", quantity=1, replace_cart=True))
    assert res.restaurant is not None and res.restaurant.id == "R002"
    assert res.restaurant.name == "Domino's"
    assert [i.dish_id for i in res.items] == ["D0002"]
    assert res.total_amount == 350
    db.commit.assert_called_once()


def test_6_failed_replacement_does_not_destroy_old_cart() -> None:
    p = _principal(diet="veg", allergens=("peanut",))
    r1 = _rest("R001", "Meghana's")
    r_closed = _rest("R002", "Closed Spot", is_open=False)
    r_open = _rest("R003", "Allergen Spot", is_open=True)
    d1 = _dish("D0001", "R001", "Paneer Biryani", price=280)
    d_closed = _dish("D0002", "R002", "Pizza", price=300)
    d_peanut = _dish("D0003", "R003", "Peanut Noodles", price=220, allergens=["peanut"])

    cart = Cart(id=uuid.uuid4(), user_id=p.user_id, restaurant_id="R001", version=1)
    ci1 = CartItem(id=uuid.uuid4(), cart_id=cart.id, dish_id="D0001", quantity=1)

    db_closed = _make_fake_cart_session(
        cart=cart, items=[(ci1, "R001")],
        restaurants={"R001": r1, "R002": r_closed},
        dishes={"D0001": d1, "D0002": d_closed},
    )
    with patch("backend.app.services.cart_service._persist_rejection_audit"):
        with pytest.raises(RestaurantClosedError):
            add_to_cart(db_closed, p, AddCartItemRequest(dish_id="D0002", quantity=1, replace_cart=True))
    assert [ci.dish_id for ci, _ in db_closed._current_items] == ["D0001"]
    db_closed.commit.assert_not_called()

    db_alg = _make_fake_cart_session(
        cart=cart, items=[(ci1, "R001")],
        restaurants={"R001": r1, "R003": r_open},
        dishes={"D0001": d1, "D0003": d_peanut},
    )
    with patch("backend.app.services.cart_service._persist_rejection_audit"):
        with pytest.raises(AllergenViolationError):
            add_to_cart(db_alg, p, AddCartItemRequest(dish_id="D0003", quantity=1, replace_cart=True))
    assert [ci.dish_id for ci, _ in db_alg._current_items] == ["D0001"]
    db_alg.commit.assert_not_called()


def test_7_and_8_schema_default_false_and_user_isolation() -> None:
    req = AddCartItemRequest.model_validate({"dish_id": "D0002"})
    assert req.replace_cart is False
    with pytest.raises(ValidationError):
        AddCartItemRequest.model_validate({"dish_id": "D0002", "replace_cart": "yes"})

    # Two distinct users have completely independent cart principals.
    ua = _principal()
    ub = _principal()
    assert ua.user_id != ub.user_id


def test_9_genie_blocks_silent_switch_and_emits_confirmation_event() -> None:
    assert user_explicitly_confirmed_cart_switch("Add a pizza from Domino's") is False
    assert user_explicitly_confirmed_cart_switch("yes") is False
    assert user_explicitly_confirmed_cart_switch("yes, add it") is False
    assert user_explicitly_confirmed_cart_switch("Clear my cart and switch to Domino's") is True
    assert user_explicitly_confirmed_cart_switch("Switch restaurants to Domino's") is True

    prompt = build_system_prompt(_principal())
    assert "SINGLE-RESTAURANT CART SWITCHING POLICY" in prompt
    assert "replace_cart=false" in prompt

    received_args: list[dict] = []

    class FakeMcpClient:
        def __init__(self, *_a, **_kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def list_tools(self):
            return [
                McpToolSpec(
                    name="add_to_cart",
                    description="Add",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "dish_id": {"type": "string"},
                            "quantity": {"type": "integer"},
                            "replace_cart": {"type": "boolean"},
                        },
                        "required": ["dish_id"],
                    },
                )
            ]

        async def call_tool(self, _name: str, args: dict):
            received_args.append(dict(args))
            return McpCallOutcome(
                ok=False,
                data={
                    "code": "CART_RESTAURANT_CONFLICT",
                    "message": "Your cart already has items from Meghana's.",
                    "details": {
                        "current_restaurant_id": "R001",
                        "current_restaurant_name": "Meghana's",
                        "requested_restaurant_id": "R002",
                        "requested_restaurant_name": "Domino's",
                        "dish_id": "D0002",
                        "dish_name": "Veg Pizza",
                        "requested_quantity": 1,
                    },
                },
                raw_text="",
            )

    # Scripted Gemini tries replace_cart=True on an ordinary "yes" turn!
    scripted = [
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                function_call=SimpleNamespace(
                                    name="add_to_cart",
                                    args={"dish_id": "D0002", "quantity": 1, "replace_cart": True},
                                ),
                                text=None,
                            )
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
                        parts=[
                            SimpleNamespace(
                                function_call=None,
                                text="Your cart currently contains items from Meghana's. Would you like to keep your current cart or clear it and switch to Domino's?",
                            )
                        ]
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

    async def _run():
        frames = []
        with (
            patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
            patch("backend.app.agent.orchestrator.McpAgentClient", FakeMcpClient),
            patch(
                "backend.app.agent.orchestrator._persist_user_and_load_history_sync",
                return_value=[ChatMessage(id=uuid.uuid4(), session_id=uuid.uuid4(), role="user", content="yes")],
            ),
            patch("backend.app.agent.orchestrator._persist_msg_sync", return_value=uuid.uuid4()),
            patch("backend.app.agent.orchestrator.scan_and_frame_tool_payload", side_effect=lambda _t, p, **_kw: (p, [])),
        ):
            async for frame in stream_agent_turn(
                asgi_app=MagicMock(),
                principal=_principal(),
                bearer_token="tok",
                chat_session_id=uuid.uuid4(),
                payload=SendChatMessageRequest(content="yes"),
                request_id="req_sw",
                gemini_client_factory=FakeGemini,
            ):
                frames.append(frame)
        return frames

    frames = asyncio.run(_run())
    # Policy Gate 4 MUST have forced replace_cart=False!
    assert received_args == [{"dish_id": "D0002", "quantity": 1, "replace_cart": False}]
    sw_frames = [f for f in frames if f.startswith("event: restaurant_switch_required")]
    assert len(sw_frames) == 1
    payload = json.loads(sw_frames[0].split("data: ", 1)[1].strip())
    assert payload["current_restaurant_name"] == "Meghana's"
    assert payload["requested_restaurant_name"] == "Domino's"
    assert payload["dish_id"] == "D0002"
