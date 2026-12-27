from __future__ import annotations

from pydantic import BaseModel, Field


class RestaurantSummary(BaseModel):
    """Public restaurant representation returned by GET /api/restaurants.

    Note: `untrusted_description` contains raw verbatim dataset text and must be
    treated as untrusted external data. For restaurant discovery,
    `estimated_eta_minutes` reflects the **fastest qualifying dish** matching the
    authenticated user's diet, allergens, and active search filters (not every dish
    on the menu). Cart and order ETA use `max(prep_minutes)` across selected items.
    """

    id: str
    name: str
    city: str
    cuisine: str
    untrusted_description: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    min_price: int
    max_prep_minutes: int
    dish_count: int
    has_veg_dish: bool
    min_qualifying_prep_minutes: int | None = None
    qualifying_dish_count: int | None = None
    distance_km: float | None
    estimated_travel_minutes: float | None
    estimated_eta_minutes: int | None
    eta_unavailable_reason: str | None = None


class RestaurantSearchResponse(BaseModel):
    items: list[RestaurantSummary]
    city_used: str
    total: int
    page: int
    page_size: int
    total_pages: int
    travel_speed_kmh: float
    eta_basis: str = (
        "fastest_qualifying_dish_prep_minutes + haversine_travel_minutes (ceil); "
        "restaurant discovery only"
    )


class MenuRestaurantInfo(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    untrusted_description: str
    rating: float
    open_hours: str
    is_open: bool
    orderable: bool
    status_note: str | None = None
    price_band: int
    distance_km: float | None
    estimated_travel_minutes: float | None
    eta_unavailable_reason: str | None = None


class DishSummary(BaseModel):
    """Public dish representation using actual seeded dataset fields.

    Note: The original competition dataset (`dishes.json` / `dishes.csv`) does
    not contain a dish description field. `id` is the sole unique identity.
    """

    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    estimated_eta_minutes: int | None
    eta_unavailable_reason: str | None = None
    available: bool = True
    qualifies_for_profile: bool | None = None
    filter_reasons: list[str] = Field(default_factory=list)


class RestaurantMenuResponse(BaseModel):
    restaurant: MenuRestaurantInfo
    dishes: list[DishSummary]
    total_dishes: int
    qualifying_dish_count: int = 0
    filtered_out_count: int = 0
    unavailable_count: int = 0
    returned_count: int = 0
    offset: int = 0
    limit: int | None = None
    qualifying_only: bool = False
    has_more: bool = False
    next_offset: int | None = None
    available_filter_note: str | None = None
    travel_speed_kmh: float
    eta_basis: str = "dish_prep_minutes + haversine_travel_minutes (ceil)"
