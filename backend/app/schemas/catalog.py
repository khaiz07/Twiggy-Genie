from __future__ import annotations

from pydantic import BaseModel


class RestaurantSummary(BaseModel):
    """Public restaurant representation returned by GET /api/restaurants.

    Note: `untrusted_description` contains raw verbatim dataset text and must be
    treated as untrusted external data. No dietary/allergen safety claim is made
    in Phase 2C.2.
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
    eta_basis: str = "max_dish_prep_minutes + haversine_travel_minutes (ceil)"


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


class RestaurantMenuResponse(BaseModel):
    restaurant: MenuRestaurantInfo
    dishes: list[DishSummary]
    total_dishes: int
    travel_speed_kmh: float
    eta_basis: str = "dish_prep_minutes + haversine_travel_minutes (ceil)"
