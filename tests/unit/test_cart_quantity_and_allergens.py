"""Targeted regression tests for:
- Bug 1: Allergen synonym normalization (milk/lactose->dairy, nuts->peanut+tree_nut, wheat->gluten, etc.)
- Bug 2: add_to_cart quantity semantics (mode='increment' vs mode='set', 'make it two' vs 'add one more')
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from backend.app.agent.orchestrator import sanitize_json_schema_for_gemini
from backend.app.agent.prompts import build_system_prompt
from backend.app.core.errors import AllergenViolationError, ValidationDomainError
from backend.app.core.principal import Principal
from backend.app.mcp_server.schemas import AddToCartInput
from backend.app.mcp_server.tools import MANDATORY_TOOL_NAMES, register_tools
from backend.app.models.cart import Cart, CartItem
from backend.app.models.catalog import Dish, Restaurant
from backend.app.schemas.cart import AddCartItemRequest
from backend.app.services.cart_service import _build_cart_response, add_to_cart
from backend.app.services.catalog_service import get_restaurant_menu
from backend.app.services.guardrail_service import resolve_user_safety_filter
from tests.unit.test_restaurant_switch import _make_fake_cart_session


def _principal(*, allergens: tuple[str, ...] = (), diet: str = "veg") -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Test User",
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


def _rest(rid: str = "R001", name: str = "Chaat Hub 1") -> Restaurant:
    return Restaurant(
        id=rid,
        name=name,
        city="Bengaluru",
        cuisine="Indian",
        description="Plain description.",
        lat=12.972,
        lng=77.59,
        rating=Decimal("4.3"),
        open_hours="10:00-23:00",
        is_open=True,
        price_band=2,
    )


def _dish(did: str, name: str, *, allergens: list[str] | None = None, price: int = 200) -> Dish:
    return Dish(
        id=did,
        restaurant_id="R001",
        name=name,
        veg_type="veg",
        jain_friendly=False,
        spice_level=2,
        allergens=list(allergens or []),
        price=price,
        prep_minutes=15,
        rating=Decimal("4.2"),
    )


# ---------------------------------------------------------------------------
# Bug 1 — Allergen synonym protection across search, menu, cart & validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_allergens,expected_expanded",
    [
        (["milk"], ("dairy",)),
        (["lactose"], ("dairy",)),
        (["nuts"], ("peanut", "tree_nut")),
        (["wheat"], ("gluten",)),
        (["eggs"], ("egg",)),
        (["peanuts"], ("peanut",)),
        (["soya"], ("soy",)),
        (["dairy", "peanut", "egg"], ("dairy", "peanut", "egg")),
    ],
)
def test_safety_filter_expands_allergen_synonyms_for_search(
    raw_allergens: list[str], expected_expanded: tuple[str, ...]
) -> None:
    sf = resolve_user_safety_filter("veg", raw_allergens)
    assert sf is not None
    assert sf.allergens == expected_expanded
    assert sf.exclude_egg_veg_type == ("egg" in expected_expanded)


def test_safety_filter_still_fails_closed_on_malformed_allergens() -> None:
    assert resolve_user_safety_filter("veg", ["milk", 123]) is None
    assert resolve_user_safety_filter("veg", "milk") is None


@pytest.mark.parametrize(
    "user_allergen,dish_allergens",
    [
        ("milk", ["dairy"]),
        ("lactose", ["dairy"]),
        ("nuts", ["peanut"]),
        ("nuts", ["tree_nut"]),
        ("wheat", ["gluten"]),
        ("dairy", ["dairy"]),
        ("peanut", ["peanut"]),
        ("egg", ["egg"]),
    ],
)
def test_allergen_synonyms_block_add_to_cart_and_flag_stale_cart_validation(
    user_allergen: str, dish_allergens: list[str]
) -> None:
    rest = _rest()
    dish = _dish("D0001", "Test Dish", allergens=dish_allergens)
    user = _principal(allergens=(user_allergen,))
    cart = Cart(id=uuid.uuid4(), user_id=user.user_id, restaurant_id=None, version=1)
    items: list[tuple[CartItem, str]] = []
    sess = _make_fake_cart_session(
        cart=cart,
        items=items,
        restaurants={"R001": rest},
        dishes={"D0001": dish},
    )

    with patch("backend.app.services.cart_service._persist_rejection_audit"):
        with pytest.raises(AllergenViolationError):
            add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=1))
    assert items == []

    # Simulate dish already in cart before user updated profile allergy -> stale safety issue flagged!
    cart.restaurant_id = "R001"
    stale_sess = _make_fake_cart_session(
        cart=cart,
        items=[(CartItem(cart_id=cart.id, dish_id="D0001", quantity=1), "R001")],
        restaurants={"R001": rest},
        dishes={"D0001": dish},
    )
    view = _build_cart_response(stale_sess, user, cart)
    assert view.has_stale_safety_issues is True
    assert any(issue.code == "ALLERGEN_VIOLATION" for issue in view.safety_issues)


def test_menu_filtering_blocks_all_synonym_allergens() -> None:
    from unittest.mock import MagicMock

    rest = _rest()
    dishes = [
        _dish("D0001", "Safe Dish", allergens=[]),
        _dish("D0002", "Dairy Dish", allergens=["dairy"]),
        _dish("D0003", "Peanut Dish", allergens=["peanut"]),
        _dish("D0004", "Tree Nut Dish", allergens=["tree_nut"]),
        _dish("D0005", "Gluten Dish", allergens=["gluten"]),
    ]

    class _FakeMenuSession:
        def execute(self, stmt):
            sql = str(stmt).lower()
            res = MagicMock()
            if "from restaurants" in sql:
                res.scalar_one_or_none.return_value = rest
            else:
                res.scalars.return_value.all.return_value = dishes
            return res

    for user_alg, expected_ids in (
        (("milk",), ["D0001", "D0003", "D0004", "D0005"]),
        (("lactose",), ["D0001", "D0003", "D0004", "D0005"]),
        (("nuts",), ["D0001", "D0002", "D0005"]),
        (("wheat",), ["D0001", "D0002", "D0003", "D0004"]),
    ):
        menu = get_restaurant_menu(
            _FakeMenuSession(),
            _principal(allergens=user_alg),
            "R001",
            qualifying_only=True,
        )
        assert [d.id for d in menu.dishes] == expected_ids


# ---------------------------------------------------------------------------
# Bug 2 — add_to_cart quantity semantics: increment (default) vs set
# ---------------------------------------------------------------------------


def _setup_cart_fixture():
    rest = _rest()
    dish = _dish("D0001", "Mysore Masala Dosa", price=343)
    user = _principal()
    cart = Cart(id=uuid.uuid4(), user_id=user.user_id, restaurant_id=None, version=1)
    items: list[tuple[CartItem, str]] = []
    sess = _make_fake_cart_session(
        cart=cart,
        items=items,
        restaurants={"R001": rest},
        dishes={"D0001": dish},
    )
    return sess, user, cart, items


def test_quantity_semantics_increment_and_set_and_backward_compat() -> None:
    sess, user, cart, items = _setup_cart_fixture()

    # 1. Empty cart -> add 1 portion -> qty 1 (default mode='increment')
    r1 = add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=1))
    assert r1.items[0].quantity == 1
    assert r1.version == 2

    # 2. Existing qty 1 -> "make it two" (mode='set', quantity=2) -> qty 2 (NOT 3!)
    r2 = add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=2, mode="set"))
    assert r2.items[0].quantity == 2
    assert r2.version == 3

    # 3. Existing qty 2 -> backward-compatible caller omitting mode -> increments by 1 -> qty 3
    r3 = add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=1))
    assert r3.items[0].quantity == 3
    assert r3.version == 4

    # 4. Existing qty 3 -> "make it two" (mode='set', quantity=2) -> qty 2 (reduces cleanly!)
    r4 = add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=2, mode="set"))
    assert r4.items[0].quantity == 2
    assert r4.version == 5

    # 5. Existing qty 2 -> "add one more" (mode='increment', quantity=1) -> qty 3
    r5 = add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=1, mode="increment"))
    assert r5.items[0].quantity == 3
    assert r5.version == 6

    # 6. Increment beyond MAX_CART_ITEM_QUANTITY (50) is still rejected without altering qty.
    from backend.app.services.cart_service import get_cart

    with pytest.raises(ValidationDomainError):
        add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=48, mode="increment"))
    assert get_cart(sess, user).items[0].quantity == 3

    # 7. Set to 50 succeeds (within limit), and >50 fails Pydantic validation.
    r6 = add_to_cart(sess, user, AddCartItemRequest(dish_id="D0001", quantity=50, mode="set"))
    assert r6.items[0].quantity == 50
    with pytest.raises(ValidationError):
        AddCartItemRequest(dish_id="D0001", quantity=51, mode="set")


def test_mcp_keeps_exact_eight_tools_and_exposes_mode_option() -> None:
    import asyncio
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(name="Test")
    register_tools(mcp)
    tools = asyncio.run(mcp.list_tools())
    assert tuple(t.name for t in tools) == MANDATORY_TOOL_NAMES
    assert len(tools) == 8

    add_tool = next(t for t in tools if t.name == "add_to_cart")
    cleaned = sanitize_json_schema_for_gemini(add_tool.inputSchema)
    assert "mode" in cleaned["properties"]
    assert cleaned["properties"]["mode"]["enum"] == ["increment", "set"]
    assert cleaned["properties"]["mode"]["default"] == "increment"
    assert "mode" not in (cleaned.get("required") or [])

    assert AddToCartInput(dish_id="D0001", quantity=2).mode == "increment"
    assert AddToCartInput(dish_id="D0001", quantity=2, mode="set").mode == "set"

    prompt = build_system_prompt(_principal())
    assert 'mode="set"' in prompt
    assert 'mode="increment"' in prompt
    assert "make it two" in prompt.lower()


@pytest.mark.parametrize(
    "user_allergen,dish_allergens",
    [
        ("milk", ["dairy"]),
        ("lactose", ["dairy"]),
        ("nuts", ["peanut"]),
        ("nuts", ["tree_nut"]),
        ("wheat", ["gluten"]),
    ],
)
def test_order_preview_and_placement_guard_blocks_synonym_allergens(
    user_allergen: str, dish_allergens: list[str]
) -> None:
    from backend.app.services.guardrail_service import assert_cart_items_safe

    rest = _rest()
    dish = _dish("D0001", "Unsafe Dish", allergens=dish_allergens)
    user = _principal(allergens=(user_allergen,))
    with pytest.raises(AllergenViolationError):
        assert_cart_items_safe(user, rest, [dish])

