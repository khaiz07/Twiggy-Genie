from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TimeSlot = Literal["morning", "afternoon", "evening", "night"]
WeatherCondition = Literal["rainy", "hot", "cool", "pleasant"]


class WeatherContext(BaseModel):
    available: bool
    condition: WeatherCondition | None = None
    temperature_c: float | None = None
    label: str | None = None
    source: str = "unavailable"


class SmartSuggestionItem(BaseModel):
    dish_id: str
    dish_name: str
    restaurant_id: str
    restaurant_name: str
    cuisine: str
    price: int
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str] = Field(default_factory=list)
    prep_minutes: int
    rating: float
    estimated_eta_minutes: int | None = None
    match_reasons: list[str] = Field(default_factory=list)


class SmartSuggestionsResponse(BaseModel):
    heading: str
    explanation: str
    time_slot: TimeSlot
    local_hour: int
    city: str
    diet: str
    budget_applied: bool = False
    budget_limit: int | None = None
    weather: WeatherContext
    items: list[SmartSuggestionItem] = Field(default_factory=list)
    total_qualifying_candidates: int = 0
    empty_reason: str | None = None
