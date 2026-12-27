"""Strict typed Pydantic v2 input/output schemas for the 8 mandatory MCP tools.

All input schemas enforce `extra="forbid"` so client-supplied `user_id`,
`address_source`, prices, totals, or unknown fields are rejected deterministically.
Output schemas reuse existing domain response DTOs directly to prevent drift.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.schemas.cart import AddCartItemRequest, CartResponse
from backend.app.schemas.catalog import RestaurantMenuResponse, RestaurantSearchResponse
from backend.app.schemas.order import (
    OrderCancelResponse,
    OrderPreviewRequest,
    OrderPreviewResponse,
    OrderResponse,
    OrderTrackingResponse,
    PlaceOrderRequest,
)


class SearchRestaurantsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str | None = Field(default=None, min_length=1, max_length=64)
    cuisine: str | None = Field(default=None, min_length=1, max_length=64)
    veg_only: bool | None = None
    max_price: int | None = Field(default=None, ge=1, le=100000)
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0)
    max_eta: int | None = Field(default=None, ge=1, le=600)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)

    @field_validator("city", "cuisine", mode="before")
    @classmethod
    def _v_optional_str(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Value must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("Value must not be blank.")
        return clean

    @field_validator("veg_only", mode="before")
    @classmethod
    def _v_veg_only(cls, value: Any) -> bool | None:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError("veg_only must be a boolean.")
        return value

    @field_validator("max_price", "max_eta", "page", "page_size", mode="before")
    @classmethod
    def _v_strict_int(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Value must be an integer.")
        return value

    @field_validator("min_rating", mode="before")
    @classmethod
    def _v_min_rating(cls, value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("min_rating must be a finite number.")
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError("min_rating must be finite.")
        return fval


class GetMenuInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restaurant_id: str = Field(min_length=1, max_length=32)
    offset: int = Field(default=0, ge=0)
    limit: int | None = Field(default=None, ge=1, le=200)
    qualifying_only: bool = False

    @field_validator("restaurant_id", mode="before")
    @classmethod
    def _v_restaurant_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("restaurant_id must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("restaurant_id must not be blank.")
        return clean

    @field_validator("offset", "limit", mode="before")
    @classmethod
    def _v_menu_int(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Value must be an integer.")
        return value

    @field_validator("qualifying_only", mode="before")
    @classmethod
    def _v_qualifying_only(cls, value: Any) -> bool:
        if value is None:
            return False
        if not isinstance(value, bool):
            raise ValueError("qualifying_only must be a boolean.")
        return value


# Reuse existing strict domain input schemas directly (zero duplication).
AddToCartInput = AddCartItemRequest


class ViewCartInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


PreviewOrderInput = OrderPreviewRequest
PlaceOrderInput = PlaceOrderRequest


class TrackOrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=64)

    @field_validator("order_id", mode="before")
    @classmethod
    def _v_order_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("order_id must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("order_id must not be blank.")
        return clean


class CancelOrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("order_id", mode="before")
    @classmethod
    def _v_order_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("order_id must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("order_id must not be blank.")
        return clean

    @field_validator("reason", mode="before")
    @classmethod
    def _v_reason(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("reason must be a string.")
        clean = value.strip()
        return clean if clean else None


TOOL_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "search_restaurants": SearchRestaurantsInput,
    "get_menu": GetMenuInput,
    "add_to_cart": AddToCartInput,
    "view_cart": ViewCartInput,
    "preview_order": PreviewOrderInput,
    "place_order": PlaceOrderInput,
    "track_order": TrackOrderInput,
    "cancel_order": CancelOrderInput,
}

__all__ = [
    "AddToCartInput",
    "CancelOrderInput",
    "CartResponse",
    "GetMenuInput",
    "OrderCancelResponse",
    "OrderPreviewResponse",
    "OrderResponse",
    "OrderTrackingResponse",
    "PlaceOrderInput",
    "PreviewOrderInput",
    "RestaurantMenuResponse",
    "RestaurantSearchResponse",
    "SearchRestaurantsInput",
    "TOOL_INPUT_MODELS",
    "TrackOrderInput",
    "ViewCartInput",
]
