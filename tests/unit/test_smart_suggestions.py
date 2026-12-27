from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend.app.core.principal import Principal
from backend.app.main import app
from backend.app.models.catalog import Dish, Restaurant
from backend.app.schemas.suggestions import WeatherContext
from backend.app.services.suggestions_service import (
    classify_time_slot,
    classify_weather,
    clear_weather_cache,
    fetch_current_weather,
    get_smart_suggestions,
)


def _principal(
    *,
    diet: str = "veg",
    allergens: tuple[str, ...] = (),
    default_budget: int | None = 500,
    lat: float | None = 12.9715,
    lng: float | None = 77.5877,
) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Suggestion User",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=lat,
        lng=lng,
        diet=diet,
        allergens=allergens,
        default_budget=default_budget,
        profile_version=1,
        is_eval_user=True,
    )


def _rest(rid: str, name: str, cuisine: str = "South Indian", *, is_open: bool = True) -> Restaurant:
    return Restaurant(
        id=rid,
        name=name,
        city="Bengaluru",
        cuisine=cuisine,
        description=f"{cuisine} spot.",
        lat=12.973,
        lng=77.59,
        rating=Decimal("4.3"),
        open_hours="08:00-23:00",
        is_open=is_open,
        price_band=2,
    )


def _dish(
    did: str,
    rid: str,
    name: str,
    *,
    price: int = 180,
    veg_type: str = "veg",
    jain_friendly: bool = False,
    allergens: list[str] | None = None,
    prep_minutes: int = 15,
    rating: str = "4.2",
) -> Dish:
    return Dish(
        id=did,
        restaurant_id=rid,
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=2,
        allergens=list(allergens or []),
        price=price,
        prep_minutes=prep_minutes,
        rating=Decimal(rating),
    )


def _mock_db(pairs: list[tuple[Dish, Restaurant]]) -> MagicMock:
    db = MagicMock()
    res = MagicMock()
    res.all.return_value = pairs
    db.execute.return_value = res
    return db


def test_time_of_day_categories() -> None:
    assert classify_time_slot(7) == "morning"
    assert classify_time_slot(11) == "morning"
    assert classify_time_slot(13) == "afternoon"
    assert classify_time_slot(16) == "afternoon"
    assert classify_time_slot(18) == "evening"
    assert classify_time_slot(20) == "evening"
    assert classify_time_slot(22) == "night"
    assert classify_time_slot(2) == "night"

    r1 = _rest("R1", "Idli Spot", "South Indian")
    r2 = _rest("R2", "Chaat Corner", "Street Food")
    r3 = _rest("R3", "Biryani House", "Biryani")
    pairs = [
        (_dish("D1", "R1", "Idli Sambar", price=90), r1),
        (_dish("D2", "R2", "Pani Puri", price=80), r2),
        (_dish("D3", "R3", "Veg Dum Biryani", price=220), r3),
    ]
    no_weather = lambda *_a: WeatherContext(available=False, source="unavailable")

    morning = get_smart_suggestions(_mock_db(pairs), _principal(), local_hour=8, weather_provider=no_weather)
    assert morning.time_slot == "morning"
    assert morning.items[0].dish_id == "D1"
    assert "morning" in morning.heading.lower()
    assert morning.weather.available is False
    assert "weather unavailable" in morning.explanation.lower()

    evening = get_smart_suggestions(_mock_db(pairs), _principal(), local_hour=18, weather_provider=no_weather)
    assert evening.time_slot == "evening"
    assert evening.items[0].dish_id == "D2"

    night = get_smart_suggestions(_mock_db(pairs), _principal(), local_hour=22, weather_provider=no_weather)
    assert night.time_slot == "night"
    assert night.items[0].dish_id == "D3"


def test_weather_classification_and_weather_based_recommendations() -> None:
    assert classify_weather(61, 24.0)[0] == "rainy"
    assert classify_weather(0, 34.0)[0] == "hot"
    assert classify_weather(2, 16.0)[0] == "cool"
    assert classify_weather(1, 25.0)[0] == "pleasant"

    r1 = _rest("R1", "Street Hub", "Street Food")
    r2 = _rest("R2", "Fresh Bowl", "Healthy")
    pairs = [
        (_dish("D1", "R1", "Vada Pav", price=70), r1),
        (_dish("D2", "R2", "Quinoa Salad", price=210), r2),
    ]

    rainy = get_smart_suggestions(
        _mock_db(pairs),
        _principal(),
        local_hour=14,
        weather_provider=lambda *_a: WeatherContext(available=True, condition="rainy", temperature_c=23.0, label="Rainy · 23°C", source="open-meteo"),
    )
    assert rainy.items[0].dish_id == "D1"
    assert "rainy" in rainy.heading.lower()
    assert "Rainy-day favorite" in rainy.items[0].match_reasons

    hot = get_smart_suggestions(
        _mock_db(pairs),
        _principal(),
        local_hour=14,
        weather_provider=lambda *_a: WeatherContext(available=True, condition="hot", temperature_c=35.0, label="Warm & sunny · 35°C", source="open-meteo"),
    )
    assert hot.items[0].dish_id == "D2"
    assert "heat" in hot.heading.lower()


def test_weather_fallback_never_fabricates_when_api_fails_or_coords_missing() -> None:
    clear_weather_cache()
    assert fetch_current_weather(None, None).available is False

    with patch("backend.app.services.suggestions_service.httpx.get", side_effect=RuntimeError("network down")):
        res = fetch_current_weather(12.97, 77.59)
        assert res.available is False
        assert res.condition is None
        assert res.temperature_c is None


def test_enforces_diet_allergens_closed_restaurant_and_budget() -> None:
    r_open = _rest("R1", "Open Kitchen", "North Indian", is_open=True)
    r_closed = _rest("R2", "Closed Kitchen", "South Indian", is_open=False)
    pairs = [
        (_dish("D1", "R1", "Chicken Curry", price=180, veg_type="nonveg"), r_open),
        (_dish("D2", "R1", "Peanut Chaat", price=120, veg_type="veg", allergens=["peanut"]), r_open),
        (_dish("D3", "R1", "Expensive Paneer", price=800, veg_type="veg", jain_friendly=True), r_open),
        (_dish("D4", "R2", "Closed Idli", price=80, veg_type="veg", jain_friendly=True), r_closed),
        (_dish("D5", "R1", "Safe Jain Dal", price=200, veg_type="veg", jain_friendly=True, allergens=[]), r_open),
    ]
    res = get_smart_suggestions(
        _mock_db(pairs),
        _principal(diet="jain", allergens=("peanut",), default_budget=300),
        local_hour=13,
        weather_provider=lambda *_a: WeatherContext(available=False, source="unavailable"),
    )
    assert [i.dish_id for i in res.items] == ["D5"]
    assert res.budget_applied is True
    assert res.budget_limit == 300


def test_empty_recommendations_message() -> None:
    r = _rest("R1", "Only Nonveg", "Biryani", is_open=True)
    pairs = [(_dish("D1", "R1", "Mutton Biryani", price=350, veg_type="nonveg"), r)]
    res = get_smart_suggestions(
        _mock_db(pairs),
        _principal(diet="veg", default_budget=250),
        local_hour=20,
        weather_provider=lambda *_a: WeatherContext(available=False, source="unavailable"),
    )
    assert res.items == []
    assert res.empty_reason is not None
    assert "₹250" in res.empty_reason


def test_endpoint_requires_authentication() -> None:
    client = TestClient(app)
    resp = client.get("/api/suggestions")
    assert resp.status_code == 401
