from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_CART_ITEM_QUANTITY = 50
AddCartMode = Literal["increment", "set"]


def _validate_int_range(value: Any, *, field_name: str, min_val: int, max_val: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer.")
    if not (min_val <= value <= max_val):
        raise ValueError(f"{field_name} must be between {min_val} and {max_val}.")
    return value


class AddCartItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(min_length=1, max_length=64)
    quantity: int | None = None
    replace_cart: bool = False
    mode: AddCartMode = "increment"
    replace_dish_id: str | None = Field(default=None, max_length=64)

    @field_validator("dish_id", mode="before")
    @classmethod
    def _v_dish_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("dish_id must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("dish_id must not be blank.")
        return clean

    @field_validator("replace_dish_id", mode="before")
    @classmethod
    def _v_replace_dish_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("replace_dish_id must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("replace_dish_id must not be blank.")
        return clean

    @field_validator("quantity", mode="before")
    @classmethod
    def _v_quantity(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _validate_int_range(value, field_name="quantity", min_val=1, max_val=MAX_CART_ITEM_QUANTITY)

    @field_validator("replace_cart", mode="before")
    @classmethod
    def _v_replace_cart(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("replace_cart must be a boolean.")
        return value

    @field_validator("mode", mode="before")
    @classmethod
    def _v_mode(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("mode must be 'increment' or 'set'.")
        clean = value.strip().lower()
        if clean not in ("increment", "set"):
            raise ValueError("mode must be 'increment' or 'set'.")
        return clean

    @model_validator(mode="after")
    def _default_quantity_when_not_replacing(self) -> AddCartItemRequest:
        if self.replace_dish_id is None and self.quantity is None:
            self.quantity = 1
        return self


class UpdateCartItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int

    @field_validator("quantity", mode="before")
    @classmethod
    def _v_quantity(cls, value: Any) -> int:
        return _validate_int_range(value, field_name="quantity", min_val=0, max_val=MAX_CART_ITEM_QUANTITY)


class CartRestaurantView(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    is_open: bool
    open_hours: str
    untrusted_description: str


class CartItemView(BaseModel):
    dish_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    unit_price: int
    quantity: int
    line_total: int
    prep_minutes: int


class CartSafetyIssue(BaseModel):
    code: str
    dish_id: str | None = None
    dish_name: str | None = None
    reasons: list[str] = Field(default_factory=list)
    conflicting_allergens: list[str] = Field(default_factory=list)
    message: str


class CartResponse(BaseModel):
    cart_id: uuid.UUID
    version: int
    restaurant: CartRestaurantView | None
    items: list[CartItemView]
    item_count: int
    subtotal_amount: int
    delivery_fee: int
    tax_amount: int
    total_amount: int
    max_prep_minutes: int | None
    distance_km: float | None
    estimated_travel_minutes: float | None
    estimated_eta_minutes: int | None
    eta_unavailable_reason: str | None = None
    default_budget: int | None
    over_budget: bool
    high_value_threshold_inr: int
    requires_high_value_confirm: bool
    warnings: list[str]
    has_stale_safety_issues: bool
    safety_issues: list[CartSafetyIssue]
