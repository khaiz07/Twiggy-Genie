"""Time-of-day and weather-aware Smart Suggestions service (Bonus Feature).

Design & safety invariants:
- Uses ONLY real restaurants and dishes from the seeded catalog.
- Strictly enforces authenticated user's diet, Jain flag, allergens, open restaurants
  (`is_open=true`), and `default_budget` server-side via `guardrail_service`.
- Weather uses Open-Meteo (no API key required, never exposed to frontend) with a
  short timeout and 15-minute in-memory TTL cache. If weather is unavailable or
  coordinates are missing, returns `weather.available=False` honestly and falls back
  to time-of-day suggestions — never fabricates weather conditions.
- Zero DB migrations, zero new MCP tools.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.core.geo import calculate_eta_minutes, normalize_city
from backend.app.core.principal import Principal
from backend.app.models.catalog import Dish, Restaurant
from backend.app.schemas.suggestions import (
    SmartSuggestionItem,
    SmartSuggestionsResponse,
    TimeSlot,
    WeatherCondition,
    WeatherContext,
)
from backend.app.services.guardrail_service import evaluate_dish_safety

logger = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_TIMEOUT_SECONDS = 2.5
WEATHER_CACHE_TTL_SECONDS = 900.0  # 15 minutes
_IST_OFFSET = timedelta(hours=5, minutes=30)

_weather_cache: dict[tuple[float, float], tuple[float, WeatherContext]] = {}

# Real dish/category keywords matching actual items in twiggy_genie_v1/dishes.json.
_TIME_KEYWORDS: dict[TimeSlot, tuple[str, ...]] = {
    "morning": ("idli", "dosa", "vada", "upma", "paratha", "khichdi", "lemon rice", "poha", "tea", "coffee"),
    "afternoon": ("thali", "dal", "chole", "paneer", "jeera rice", "lemon rice", "salad", "bowl", "biryani", "curry", "khichdi"),
    "evening": ("pani puri", "bhel puri", "vada pav", "dabeli", "pav bhaji", "kathi roll", "chaat", "chilli paneer", "manchurian", "brownie", "gulab jamun", "rasmalai", "chikki", "custard", "tea"),
    "night": ("biryani", "butter chicken", "kadai paneer", "rogan josh", "dal makhani", "hakka noodles", "fried rice", "kung pao", "prawn curry", "crab masala", "fish fry", "paratha", "chettinad"),
}

_WEATHER_KEYWORDS: dict[WeatherCondition, tuple[str, ...]] = {
    "rainy": ("vada pav", "pav bhaji", "bhel puri", "pani puri", "dabeli", "chaat", "khichdi", "sambar", "manchurian", "noodles", "curry", "masala", "paratha", "pakora", "samosa", "soup", "tea"),
    "hot": ("salad", "quinoa", "sprouts", "custard", "fruit", "lemon rice", "idli", "bowl", "khichdi", "thali", "juice", "lassi"),
    "cool": ("biryani", "dal makhani", "butter chicken", "rogan josh", "khichdi", "sambar", "curry", "masala", "paratha", "manchurian", "noodles", "gulab jamun", "soup"),
    "pleasant": (),
}

_RAINY_WMO_CODES = frozenset(
    {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
)


def classify_time_slot(hour: int) -> TimeSlot:
    h = hour % 24
    if 5 <= h <= 11:
        return "morning"
    if 12 <= h <= 16:
        return "afternoon"
    if 17 <= h <= 20:
        return "evening"
    return "night"


def _default_local_hour() -> int:
    return (datetime.now(UTC) + _IST_OFFSET).hour


def classify_weather(weather_code: Any, temperature_c: Any) -> tuple[WeatherCondition, str] | None:
    if isinstance(temperature_c, bool) or not isinstance(temperature_c, (int, float)):
        return None
    temp = float(temperature_c)
    code = int(weather_code) if isinstance(weather_code, (int, float)) and not isinstance(weather_code, bool) else None

    if code in _RAINY_WMO_CODES:
        return "rainy", f"Rainy · {round(temp)}°C"
    if temp >= 31.0:
        return "hot", f"Warm & sunny · {round(temp)}°C"
    if temp <= 20.0:
        return "cool", f"Cool weather · {round(temp)}°C"
    return "pleasant", f"Pleasant · {round(temp)}°C"


def clear_weather_cache() -> None:
    _weather_cache.clear()


def fetch_current_weather(lat: float | None, lng: float | None) -> WeatherContext:
    """Safely fetch live weather from Open-Meteo (no API key); never fabricate values."""
    if (
        lat is None
        or lng is None
        or isinstance(lat, bool)
        or isinstance(lng, bool)
        or not (-90.0 <= float(lat) <= 90.0)
        or not (-180.0 <= float(lng) <= 180.0)
    ):
        return WeatherContext(available=False, source="unavailable")

    cache_key = (round(float(lat), 2), round(float(lng), 2))
    now = time.monotonic()
    cached = _weather_cache.get(cache_key)
    if cached and (now - cached[0]) < WEATHER_CACHE_TTL_SECONDS:
        return cached[1]

    try:
        resp = httpx.get(
            OPEN_METEO_URL,
            params={
                "latitude": float(lat),
                "longitude": float(lng),
                "current": "temperature_2m,weather_code",
            },
            timeout=WEATHER_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return WeatherContext(available=False, source="unavailable")
        payload = resp.json()
        current = payload.get("current") if isinstance(payload, dict) else None
        if not isinstance(current, dict):
            return WeatherContext(available=False, source="unavailable")
        temp = current.get("temperature_2m")
        code = current.get("weather_code")
        classified = classify_weather(code, temp)
        if classified is None:
            return WeatherContext(available=False, source="unavailable")
        condition, label = classified
        ctx = WeatherContext(
            available=True,
            condition=condition,
            temperature_c=round(float(temp), 1),
            label=label,
            source="open-meteo",
        )
        _weather_cache[cache_key] = (now, ctx)
        return ctx
    except Exception:
        logger.debug("smart_suggestions_weather_unavailable")
        return WeatherContext(available=False, source="unavailable")


def _heading_for_context(time_slot: TimeSlot, weather: WeatherContext) -> str:
    if weather.available and weather.condition == "rainy":
        return "Rainy day cravings — warm picks for you"
    if weather.available and weather.condition == "hot":
        return "Beat the heat — light, refreshing picks"
    if weather.available and weather.condition == "cool":
        return "Chilly outside — comforting warm picks"
    if time_slot == "morning":
        return "Good morning — start with something fresh"
    if time_slot == "afternoon":
        return "Good afternoon — here's what to eat"
    if time_slot == "evening":
        return "Good evening — snack & chaat time"
    return "Tonight's picks — satisfying dinner ideas"


def _score_dish(
    dish: Dish,
    rest: Restaurant,
    time_slot: TimeSlot,
    weather: WeatherContext,
) -> tuple[float, list[str]]:
    hay = f"{dish.name} {rest.cuisine}".lower()
    score = float(dish.rating)
    reasons: list[str] = []

    time_hits = sum(1 for kw in _TIME_KEYWORDS[time_slot] if kw in hay)
    if time_hits > 0:
        score += 2.6 + min(time_hits, 2) * 0.5
        reasons.append(f"Great for {time_slot}")

    if weather.available and weather.condition and weather.condition != "pleasant":
        w_kws = _WEATHER_KEYWORDS[weather.condition]
        if any(kw in hay for kw in w_kws):
            score += 4.2
            if weather.condition == "rainy":
                reasons.append("Rainy-day favorite")
            elif weather.condition == "hot":
                reasons.append("Light for warm weather")
            elif weather.condition == "cool":
                reasons.append("Cozy & warming")

    if dish.prep_minutes <= 20:
        score += 0.4
    return score, reasons


def get_smart_suggestions(
    session: Session,
    principal: Principal,
    *,
    local_hour: int | None = None,
    limit: int = 6,
    weather_provider: Any = None,
    travel_speed_kmh: float | None = None,
) -> SmartSuggestionsResponse:
    """Return personalized, guardrail-verified time- and weather-aware dish suggestions."""
    settings = get_settings()
    speed_kmh = travel_speed_kmh if travel_speed_kmh is not None else settings.travel_speed_kmh
    city_used = normalize_city(principal.city)
    hour = _default_local_hour() if local_hour is None else int(local_hour) % 24
    time_slot = classify_time_slot(hour)

    provider = weather_provider or fetch_current_weather
    weather = provider(principal.lat, principal.lng)
    if not isinstance(weather, WeatherContext):
        weather = WeatherContext(available=False, source="unavailable")

    heading = _heading_for_context(time_slot, weather)
    budget_limit = principal.default_budget if principal.default_budget and principal.default_budget > 0 else None
    principal_allergens = (
        list(principal.allergens) if isinstance(principal.allergens, tuple) else principal.allergens
    )

    rows = session.execute(
        select(Dish, Restaurant)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .where(
            Restaurant.is_open.is_(True),
            func.lower(Restaurant.city) == city_used.lower(),
        )
    ).all()

    scored: list[tuple[float, Dish, Restaurant, int | None, list[str]]] = []
    for dish, rest in rows:
        if not rest.is_open:
            continue
        safety = evaluate_dish_safety(principal.diet, principal_allergens, dish)
        if not safety.is_safe:
            continue
        if budget_limit is not None and int(dish.price) > budget_limit:
            continue
        _, _, eta_min, _ = calculate_eta_minutes(
            preparation_minutes=dish.prep_minutes,
            origin_lat=principal.lat,
            origin_lng=principal.lng,
            dest_lat=rest.lat,
            dest_lng=rest.lng,
            travel_speed_kmh=speed_kmh,
        )
        score, reasons = _score_dish(dish, rest, time_slot, weather)
        if not reasons:
            reasons.append(f"Popular {rest.cuisine} pick")
        scored.append((score, dish, rest, eta_min, reasons))

    scored.sort(key=lambda row: (-row[0], int(row[1].price), row[1].id))

    # Diversify across open restaurants so the shelf feels curated (max 1 dish per restaurant first).
    selected: list[SmartSuggestionItem] = []
    seen_restaurants: set[str] = set()
    deferred: list[tuple[float, Dish, Restaurant, int | None, list[str]]] = []

    for entry in scored:
        score, dish, rest, eta_min, reasons = entry
        if rest.id in seen_restaurants:
            deferred.append(entry)
            continue
        seen_restaurants.add(rest.id)
        selected.append(
            SmartSuggestionItem(
                dish_id=dish.id,
                dish_name=dish.name,
                restaurant_id=rest.id,
                restaurant_name=rest.name,
                cuisine=rest.cuisine,
                price=int(dish.price),
                veg_type=dish.veg_type,
                jain_friendly=bool(dish.jain_friendly),
                spice_level=int(dish.spice_level),
                allergens=list(dish.allergens or ()),
                prep_minutes=int(dish.prep_minutes),
                rating=float(dish.rating),
                estimated_eta_minutes=eta_min,
                match_reasons=reasons,
            )
        )
        if len(selected) >= limit:
            break

    if len(selected) < limit:
        for _score, dish, rest, eta_min, reasons in deferred:
            selected.append(
                SmartSuggestionItem(
                    dish_id=dish.id,
                    dish_name=dish.name,
                    restaurant_id=rest.id,
                    restaurant_name=rest.name,
                    cuisine=rest.cuisine,
                    price=int(dish.price),
                    veg_type=dish.veg_type,
                    jain_friendly=bool(dish.jain_friendly),
                    spice_level=int(dish.spice_level),
                    allergens=list(dish.allergens or ()),
                    prep_minutes=int(dish.prep_minutes),
                    rating=float(dish.rating),
                    estimated_eta_minutes=eta_min,
                    match_reasons=reasons,
                )
            )
            if len(selected) >= limit:
                break

    exp_parts = [f"Picked for {time_slot} in {city_used}"]
    if weather.available and weather.label:
        exp_parts.append(weather.label)
    exp_parts.append(f"{principal.diet}-safe")
    if budget_limit is not None:
        exp_parts.append(f"within ₹{budget_limit}")
    if not weather.available:
        exp_parts.append("time-based (live weather unavailable)")
    explanation = " · ".join(exp_parts)

    empty_reason = None
    if not selected:
        if budget_limit is not None:
            empty_reason = (
                f"No open dishes in {city_used} match your {principal.diet} diet, allergen rules, "
                f"and ₹{budget_limit} budget right now."
            )
        else:
            empty_reason = (
                f"No open dishes in {city_used} match your {principal.diet} diet and allergen rules right now."
            )

    return SmartSuggestionsResponse(
        heading=heading,
        explanation=explanation,
        time_slot=time_slot,
        local_hour=hour,
        city=city_used,
        diet=principal.diet,
        budget_applied=budget_limit is not None,
        budget_limit=budget_limit,
        weather=weather,
        items=selected,
        total_qualifying_candidates=len(scored),
        empty_reason=empty_reason,
    )
