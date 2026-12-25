from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _validate_coord(value: Any, *, name: str, min_val: float, max_val: float) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a valid number.")
    fval = float(value)
    if not math.isfinite(fval) or not (min_val <= fval <= max_val):
        raise ValueError(f"{name} must be between {min_val} and {max_val}.")
    return fval


class OrderPreviewRequest(BaseModel):
    """Strict preview request. Address provenance is NEVER accepted from the client."""

    model_config = ConfigDict(extra="forbid")

    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_lat: float | None = None
    delivery_lng: float | None = None

    @field_validator("delivery_address", mode="before")
    @classmethod
    def _v_address(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("delivery_address must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("delivery_address must not be empty.")
        return clean

    @field_validator("delivery_lat", mode="before")
    @classmethod
    def _v_lat(cls, value: Any) -> float | None:
        return _validate_coord(value, name="delivery_lat", min_val=-90.0, max_val=90.0)

    @field_validator("delivery_lng", mode="before")
    @classmethod
    def _v_lng(cls, value: Any) -> float | None:
        return _validate_coord(value, name="delivery_lng", min_val=-180.0, max_val=180.0)

    @model_validator(mode="after")
    def _v_coord_pair(self) -> OrderPreviewRequest:
        has_lat = "delivery_lat" in self.model_fields_set
        has_lng = "delivery_lng" in self.model_fields_set
        if has_lat != has_lng or (has_lat and (self.delivery_lat is None or self.delivery_lng is None)):
            raise ValueError("Both non-null delivery_lat and delivery_lng must be provided together.")
        return self


class PlaceOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(min_length=1, max_length=256)
    high_value_confirmed: bool = False

    @field_validator("confirmation_id", mode="before")
    @classmethod
    def _v_confirmation_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("confirmation_id must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("confirmation_id must not be blank.")
        if not clean.startswith("cfm_"):
            raise ValueError("confirmation_id must start with 'cfm_'.")
        if len(clean) <= 4:
            raise ValueError("confirmation_id must include a token value after 'cfm_'.")
        return clean

    @field_validator("high_value_confirmed", mode="before")
    @classmethod
    def _v_high_value_confirmed(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("high_value_confirmed must be a boolean.")
        return value


class OrderPreviewRestaurantView(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    is_open: bool
    untrusted_description: str


class OrderPreviewItemView(BaseModel):
    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int
    line_total: int
    prep_minutes: int


class OrderPreviewResponse(BaseModel):
    confirmation_id: str
    expires_at: datetime
    cart_version: int
    profile_version: int
    restaurant: OrderPreviewRestaurantView
    address_source: str
    delivery_address: str
    delivery_lat: float
    delivery_lng: float
    items: list[OrderPreviewItemView]
    subtotal_amount: int
    delivery_fee: int
    tax_amount: int
    total_amount: int
    prep_minutes: int
    travel_minutes: int
    eta_minutes: int
    default_budget: int | None
    over_budget: bool
    high_value_threshold_inr: int
    requires_high_value_confirm: bool
    warnings: list[str]


class OrderItemResponse(BaseModel):
    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int
    line_total: int


class OrderResponse(BaseModel):
    id: uuid.UUID
    order_number: str
    status: str
    restaurant_id: str
    restaurant_name: str
    address_source: str
    delivery_address: str
    delivery_lat: float
    delivery_lng: float
    items: list[OrderItemResponse]
    subtotal_amount: int
    delivery_fee: int
    tax_amount: int
    total_amount: int
    prep_minutes: int
    travel_minutes: int
    eta_minutes: int
    placed_at: datetime


class OrderStatusEventView(BaseModel):
    from_status: str | None
    to_status: str
    occurred_at: datetime
    source: str


class OrderTrackingResponse(BaseModel):
    order_id: uuid.UUID
    order_number: str
    status: str
    simulation_mode: str
    restaurant_id: str
    restaurant_name: str
    address_source: str
    delivery_address: str
    total_amount: int
    prep_minutes: int
    travel_minutes: int
    eta_minutes: int
    elapsed_seconds: int
    estimated_minutes_remaining: int
    placed_at: datetime
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    timeline: list[OrderStatusEventView]


class CancelOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def _v_reason(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("reason must be a string.")
        clean = value.strip()
        return clean if clean else None


class OrderCancelResponse(BaseModel):
    order_id: uuid.UUID
    order_number: str
    status: str
    cancelled_at: datetime
    reason: str | None = None
    refund_amount: int
    timeline: list[OrderStatusEventView]


class OrderPaymentSummary(BaseModel):
    payment_id: uuid.UUID
    method: str
    provider_label: str
    status: str
    amount: int
    currency: str
    transaction_ref: str | None = None
    completed_at: datetime | None = None


class OrderHistoryItemResponse(BaseModel):
    id: uuid.UUID
    order_number: str
    status: str
    restaurant_id: str
    restaurant_name: str
    restaurant_cuisine: str | None = None
    restaurant_city: str | None = None
    address_source: str
    delivery_address: str
    items: list[OrderItemResponse]
    item_count: int
    subtotal_amount: int
    delivery_fee: int
    tax_amount: int
    total_amount: int
    prep_minutes: int
    travel_minutes: int
    eta_minutes: int
    placed_at: datetime
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    updated_at: datetime
    payment: OrderPaymentSummary | None = None


class OrderHistoryResponse(BaseModel):
    orders: list[OrderHistoryItemResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_more: bool
