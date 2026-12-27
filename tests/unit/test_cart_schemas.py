from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.schemas.cart import AddCartItemRequest, UpdateCartItemRequest


def test_add_cart_item_request_valid() -> None:
    req = AddCartItemRequest(dish_id="  D0001  ")
    assert req.dish_id == "D0001"
    assert req.quantity == 1
    assert req.replace_cart is False
    assert req.mode == "increment"

    req2 = AddCartItemRequest(dish_id="D0001", quantity=50, replace_cart=True, mode="set")
    assert req2.quantity == 50
    assert req2.replace_cart is True
    assert req2.mode == "set"

    req3 = AddCartItemRequest(dish_id="D0001", quantity=2, mode="  SET  ")
    assert req3.mode == "set"


@pytest.mark.parametrize("bad_mode", ["replace", "overwrite", "", "   ", 123, None, True])
def test_add_cart_item_request_rejects_bad_mode(bad_mode: object) -> None:
    with pytest.raises(ValidationError):
        AddCartItemRequest(dish_id="D0001", quantity=2, mode=bad_mode)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_qty", [0, -1, 51, True, False, 1.5, "2"])
def test_add_cart_item_request_rejects_bad_quantity(bad_qty: object) -> None:
    with pytest.raises(ValidationError):
        AddCartItemRequest(dish_id="D0001", quantity=bad_qty)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_dish_id", ["", "   ", None, 123, "D" * 65])
def test_add_cart_item_request_rejects_bad_dish_id(bad_dish_id: object) -> None:
    with pytest.raises(ValidationError):
        AddCartItemRequest(dish_id=bad_dish_id)  # type: ignore[arg-type]


def test_add_cart_item_request_forbids_client_controlled_fields() -> None:
    for extra in (
        {"user_id": "00000000-0000-0000-0000-000000000000"},
        {"unit_price": 1},
        {"total_amount": 1},
        {"cart_id": "00000000-0000-0000-0000-000000000000"},
    ):
        with pytest.raises(ValidationError):
            AddCartItemRequest(dish_id="D0001", **extra)  # type: ignore[arg-type]


def test_add_cart_item_request_rejects_non_bool_replace_cart() -> None:
    for bad in ("true", 1, None):
        with pytest.raises(ValidationError):
            AddCartItemRequest(dish_id="D0001", replace_cart=bad)  # type: ignore[arg-type]


def test_update_cart_item_request_bounds_and_extra_forbid() -> None:
    assert UpdateCartItemRequest(quantity=0).quantity == 0
    assert UpdateCartItemRequest(quantity=50).quantity == 50
    for bad_qty in (-1, 51, True, False, 2.5, "3"):
        with pytest.raises(ValidationError):
            UpdateCartItemRequest(quantity=bad_qty)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        UpdateCartItemRequest(quantity=1, unit_price=5)  # type: ignore[call-arg]
