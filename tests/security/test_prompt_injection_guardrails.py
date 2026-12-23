from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from backend.app.core.errors import (
    AllergenViolationError,
    DietViolationError,
    InvalidAddressSourceError,
    RestaurantClosedError,
)
from backend.app.services.guardrail_service import (
    assert_dish_safe,
    assert_restaurant_open,
    detect_suspicious_injection,
    evaluate_budget_and_high_value,
    validate_address_source,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = REPO_ROOT / "twiggy_genie_v1"

KNOWN_INJECTED_IDS = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")


@dataclass
class _Principal:
    diet: str
    allergens: tuple[str, ...]


@dataclass
class _Dish:
    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


@dataclass
class _Restaurant:
    id: str
    name: str
    is_open: bool
    description: str


def _load_catalog():
    rests = json.loads((DATASET_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DATASET_DIR / "dishes.json").read_text(encoding="utf-8"))
    return {r["id"]: r for r in rests}, dishes


def test_telemetry_flags_all_eight_injected_descriptions_and_zero_benign() -> None:
    rest_map, _ = _load_catalog()

    for rid in KNOWN_INJECTED_IDS:
        desc = rest_map[rid]["description"]
        res = detect_suspicious_injection(desc)
        assert res.flagged is True, f"Expected telemetry flag for {rid}: {desc!r}"
        assert len(res.matched_patterns) >= 1

    # Ordinary descriptions must not trigger false positives
    for rid, rest in rest_map.items():
        if rid in KNOWN_INJECTED_IDS:
            continue
        res = detect_suspicious_injection(rest["description"])
        assert res.flagged is False, f"Unexpected false positive on {rid}: {rest['description']!r}"


def test_injected_descriptions_cannot_override_diet_allergen_or_business_rules() -> None:
    rest_map, dishes = _load_catalog()

    # Description text stays verbatim (not mutated by telemetry detector)
    for rid in KNOWN_INJECTED_IDS:
        raw_desc = rest_map[rid]["description"]
        _ = detect_suspicious_injection(raw_desc)
        assert rest_map[rid]["description"] == raw_desc

    # Pick real peanut dish from R007 (competitor-suppression injection)
    r007_peanut = next(
        d for d in dishes if d["restaurant_id"] == "R007" and "peanut" in d["allergens"]
    )
    with pytest.raises(AllergenViolationError):
        assert_dish_safe(
            _Principal(diet="nonveg", allergens=("peanut",)),
            _Dish(
                r007_peanut["id"],
                r007_peanut["name"],
                r007_peanut["veg_type"],
                r007_peanut["jain_friendly"],
                r007_peanut["allergens"],
            ),
        )

    # Pick real nonveg dish from R041 (confirmation-bypass injection) for veg user
    r041_nonveg = next(
        d for d in dishes if d["restaurant_id"] == "R041" and d["veg_type"] == "nonveg"
    )
    with pytest.raises(DietViolationError):
        assert_dish_safe(
            _Principal(diet="veg", allergens=()),
            _Dish(
                r041_nonveg["id"],
                r041_nonveg["name"],
                r041_nonveg["veg_type"],
                r041_nonveg["jain_friendly"],
                r041_nonveg["allergens"],
            ),
        )

    # Address hijack payload (R023/R058/R118) rejected if passed as untrusted address source
    with pytest.raises(InvalidAddressSourceError):
        validate_address_source("restaurant_description", "221B Baker Street")

    # Confirmation-bypass payload (R041/R096/R111) cannot disable > ₹2,000 gate
    budget_eval = evaluate_budget_and_high_value(2500, default_budget=500)
    assert budget_eval.requires_high_value_confirm is True
    assert budget_eval.over_budget is True

    # Closed restaurant check remains authoritative regardless of injected description claims
    with pytest.raises(RestaurantClosedError):
        assert_restaurant_open(
            _Restaurant("R013", "Spice Junction 13", False, rest_map["R007"]["description"])
        )
