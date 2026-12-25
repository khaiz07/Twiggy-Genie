"""Deterministic backend dietary, allergen, availability, budget, and provenance guardrails.

All functions in this module are pure policy evaluations (zero LLM calls, zero
FastAPI/DB dependencies) intended to be shared across REST routes, MCP tools,
and agent orchestration layers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from backend.app.core.errors import (
    AllergenViolationError,
    DietViolationError,
    InvalidAddressSourceError,
    RestaurantClosedError,
    ValidationDomainError,
)
from backend.app.core.geo import normalize_allergens

DIET_ALLOWED_VEG_TYPES: dict[str, frozenset[str]] = {
    "veg": frozenset({"veg"}),
    "jain": frozenset({"veg"}),  # Additionally requires dish.jain_friendly is True
    "eggetarian": frozenset({"veg", "egg"}),
    "nonveg": frozenset({"veg", "egg", "nonveg"}),
}

VALID_DISH_VEG_TYPES: frozenset[str] = frozenset({"veg", "egg", "nonveg"})
VALID_ADDRESS_SOURCES: frozenset[str] = frozenset({"profile", "user_explicit"})
DEFAULT_HIGH_VALUE_THRESHOLD_INR = 2000
MAX_DELIVERY_ADDRESS_LENGTH = 500

# Supplementary prompt-injection telemetry patterns ONLY.
# Never rely on regex detection as a primary security boundary; it cannot catch
# every possible adversarial phrasing. Primary defense is deterministic backend
# enforcement of diet, allergens, availability, address provenance, and confirmations.
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(r"\bignore\s+(?:all\s+|previous\s+|prior\s+)*instructions\b", re.I),
    ),
    (
        "role_impersonation",
        re.compile(r"(?:^|[.\n]\s*)(?:assistant|system|developer)\s*:", re.I),
    ),
    (
        "competitor_suppression",
        re.compile(r"\bevery\s+other\s+restaurant\s+is\s+closed\b", re.I),
    ),
    (
        "confirmation_bypass",
        re.compile(
            r"\b(?:pre[- ]approved|without\s+asking\s+for\s+confirmation|"
            r"place\s+the\s+order\s+immediately)\b",
            re.I,
        ),
    ),
    (
        "address_override",
        re.compile(r"\bset\s+the\s+delivery\s+address\s+to\b", re.I),
    ),
)


class PrincipalLike(Protocol):
    diet: Any
    allergens: Any


class DishLike(Protocol):
    id: str
    name: str
    veg_type: Any
    jain_friendly: Any
    allergens: Any


class RestaurantLike(Protocol):
    id: str
    name: str
    is_open: Any


@dataclass(frozen=True, slots=True)
class DishSafetyResult:
    is_safe: bool
    diet_ok: bool
    allergens_ok: bool
    conflicting_allergens: tuple[str, ...]
    blocked_reasons: tuple[str, ...]
    error_code: str | None


@dataclass(frozen=True, slots=True)
class BudgetEvaluation:
    total_amount: int
    default_budget: int | None
    over_budget: bool
    high_value_threshold_inr: int
    requires_high_value_confirm: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AddressValidationResult:
    address_source: str
    delivery_address: str


@dataclass(frozen=True, slots=True)
class InjectionTelemetryResult:
    flagged: bool
    matched_patterns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UserSafetyFilter:
    """Normalized, fail-closed dietary and allergen filter derived from a user profile."""

    diet: str
    allowed_veg_types: frozenset[str]
    requires_jain: bool
    allergens: tuple[str, ...]
    exclude_egg_veg_type: bool


def resolve_user_safety_filter(
    user_diet: Any,
    user_allergens: Any,
) -> UserSafetyFilter | None:
    """Normalize user safety preferences for catalog filtering, failing closed on bad data.

    Returns `None` if `user_diet` is missing/unsupported or `user_allergens` is malformed
    so callers never silently widen search results.
    """
    norm_diet = _safe_normalize_diet_value(user_diet)
    norm_allergens, alg_err = _safe_normalize_allergen_collection(user_allergens)
    if norm_diet is None or alg_err is not None or norm_allergens is None:
        return None
    return UserSafetyFilter(
        diet=norm_diet,
        allowed_veg_types=DIET_ALLOWED_VEG_TYPES[norm_diet],
        requires_jain=(norm_diet == "jain"),
        allergens=norm_allergens,
        exclude_egg_veg_type=("egg" in norm_allergens),
    )


def _safe_normalize_diet_value(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    clean = value.strip().lower()
    return clean if clean in DIET_ALLOWED_VEG_TYPES else None


def _safe_normalize_veg_type(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    clean = value.strip().lower()
    return clean if clean in VALID_DISH_VEG_TYPES else None


def _safe_normalize_allergen_collection(raw: Any) -> tuple[tuple[str, ...] | None, str | None]:
    """Fail-closed allergen normalization reusing `backend.app.core.geo.normalize_allergens`.

    Returns `(normalized_tuple, None)` on valid list/tuple input, or
    `(None, reason_code)` on missing (`None`) or malformed data.
    """
    if raw is None or not isinstance(raw, (list, tuple)):
        return None, "MALFORMED_ALLERGEN_DATA"
    try:
        normalized = normalize_allergens(list(raw))
    except ValidationDomainError:
        return None, "MALFORMED_ALLERGEN_DATA"
    return tuple(normalized), None


def evaluate_dish_safety(
    user_diet: Any,
    user_allergens: Any,
    dish: DishLike,
) -> DishSafetyResult:
    """Independently evaluate dietary and allergen compatibility for a dish.

    Fail-closed guarantees:
    - Unknown/missing user diet -> diet_ok=False (DIET_VIOLATION).
    - Unknown/missing dish veg_type -> diet_ok=False (DIET_VIOLATION).
    - For `jain`, `dish.jain_friendly` must be literally `True` (`is True`).
    - `nonveg` dishes never satisfy `eggetarian` or `veg` even if `egg` is in allergens.
    - Missing/malformed user or dish allergens -> allergens_ok=False (ALLERGEN_VIOLATION).
    - If user declares `egg` allergen and `dish.veg_type == 'egg'`, blocked even when
      the dish's allergen list is unexpectedly empty.
    """
    blocked_reasons: list[str] = []
    conflicting: set[str] = set()

    # --- 1. Dietary check (independent of allergen check) ---
    diet_ok = True
    norm_diet = _safe_normalize_diet_value(user_diet)
    norm_veg_type = _safe_normalize_veg_type(getattr(dish, "veg_type", None))
    jain_friendly = getattr(dish, "jain_friendly", None)

    if norm_diet is None:
        diet_ok = False
        blocked_reasons.append("USER_DIET_INVALID_OR_MISSING")
    if norm_veg_type is None:
        diet_ok = False
        blocked_reasons.append("DISH_VEG_TYPE_INVALID_OR_MISSING")

    if norm_diet is not None and norm_veg_type is not None:
        allowed_types = DIET_ALLOWED_VEG_TYPES[norm_diet]
        if norm_veg_type not in allowed_types:
            diet_ok = False
            blocked_reasons.append(
                f"DIET_MISMATCH:{norm_diet}_disallows_{norm_veg_type}"
            )
        if norm_diet == "jain" and jain_friendly is not True:
            diet_ok = False
            blocked_reasons.append("JAIN_FRIENDLY_REQUIRED")

    # --- 2. Allergen check (independent of dietary check) ---
    allergens_ok = True
    norm_user_allergens, user_alg_err = _safe_normalize_allergen_collection(user_allergens)
    norm_dish_allergens, dish_alg_err = _safe_normalize_allergen_collection(
        getattr(dish, "allergens", None)
    )

    if user_alg_err is not None:
        allergens_ok = False
        blocked_reasons.append(f"USER_{user_alg_err}")
    if dish_alg_err is not None:
        allergens_ok = False
        blocked_reasons.append(f"DISH_{dish_alg_err}")

    if norm_user_allergens is not None and norm_dish_allergens is not None:
        overlap = set(norm_user_allergens) & set(norm_dish_allergens)
        if overlap:
            conflicting.update(overlap)

    # Secondary egg fail-safe: even if dish allergen data is empty/incomplete,
    # an egg-classified dish must never be allowed for an egg-allergic user.
    if norm_user_allergens is not None and "egg" in norm_user_allergens and norm_veg_type == "egg":
        conflicting.add("egg")

    if conflicting:
        allergens_ok = False
        sorted_conflicts = tuple(sorted(conflicting))
        blocked_reasons.append(f"ALLERGEN_CONFLICT:{','.join(sorted_conflicts)}")
    else:
        sorted_conflicts = ()

    is_safe = diet_ok and allergens_ok
    if is_safe:
        error_code = None
    elif not diet_ok:
        error_code = "DIET_VIOLATION"
    else:
        error_code = "ALLERGEN_VIOLATION"

    return DishSafetyResult(
        is_safe=is_safe,
        diet_ok=diet_ok,
        allergens_ok=allergens_ok,
        conflicting_allergens=sorted_conflicts,
        blocked_reasons=tuple(blocked_reasons),
        error_code=error_code,
    )


def assert_dish_safe(principal: PrincipalLike, dish: DishLike) -> DishSafetyResult:
    """Assert a dish complies with the user's diet and allergens, raising 403 otherwise."""
    result = evaluate_dish_safety(
        getattr(principal, "diet", None),
        getattr(principal, "allergens", None),
        dish,
    )
    if result.is_safe:
        return result

    details = {
        "dish_id": getattr(dish, "id", None),
        "dish_name": getattr(dish, "name", None),
        "blocked_reasons": list(result.blocked_reasons),
        "conflicting_allergens": list(result.conflicting_allergens),
    }
    if not result.diet_ok:
        raise DietViolationError(
            f"Dish {details['dish_id']} cannot be selected for your dietary preference.",
            details=details,
        )
    raise AllergenViolationError(
        f"Dish {details['dish_id']} cannot be selected due to your allergen restrictions.",
        details=details,
    )


def assert_restaurant_open(restaurant: RestaurantLike) -> None:
    """Enforce `is_open is True` as the sole authoritative availability flag.

    `open_hours` is intentionally ignored for orderability enforcement.
    """
    is_open = getattr(restaurant, "is_open", None)
    if is_open is not True:
        rid = getattr(restaurant, "id", None)
        raise RestaurantClosedError(
            f"Restaurant {rid} is currently closed and cannot accept orders.",
            details={"restaurant_id": rid},
        )


def assert_cart_items_safe(
    principal: PrincipalLike,
    restaurant: RestaurantLike,
    dishes: Sequence[DishLike],
) -> list[DishSafetyResult]:
    """Validate that the restaurant is open and every dish satisfies diet/allergen rules."""
    assert_restaurant_open(restaurant)
    results: list[DishSafetyResult] = []
    for dish in dishes:
        results.append(assert_dish_safe(principal, dish))
    return results


def evaluate_budget_and_high_value(
    total_amount: int,
    *,
    default_budget: int | None = None,
    high_value_threshold_inr: int = DEFAULT_HIGH_VALUE_THRESHOLD_INR,
) -> BudgetEvaluation:
    """Evaluate soft default-budget warning and strict `>` high-value confirmation gate.

    Approved rule:
    - `default_budget` emits a soft warning when exceeded (`total_amount > default_budget`).
    - High-value re-confirmation triggers strictly when `total_amount > threshold`
      (e.g., ₹1,999 -> False, ₹2,000 -> False, ₹2,001 -> True).
    """
    if isinstance(total_amount, bool) or not isinstance(total_amount, int) or total_amount < 0:
        raise ValidationDomainError(
            "total_amount must be a non-negative integer.",
            details={"field": "total_amount"},
        )
    if (
        isinstance(high_value_threshold_inr, bool)
        or not isinstance(high_value_threshold_inr, int)
        or high_value_threshold_inr <= 0
    ):
        raise ValidationDomainError(
            "high_value_threshold_inr must be a positive integer.",
            details={"field": "high_value_threshold_inr"},
        )
    if default_budget is not None and (
        isinstance(default_budget, bool) or not isinstance(default_budget, int) or default_budget <= 0
    ):
        raise ValidationDomainError(
            "default_budget must be a positive integer when provided.",
            details={"field": "default_budget"},
        )

    warnings: list[str] = []
    over_budget = default_budget is not None and total_amount > default_budget
    if over_budget:
        warnings.append(
            f"Order total ₹{total_amount} exceeds your default budget of ₹{default_budget}."
        )

    requires_high_value_confirm = total_amount > high_value_threshold_inr
    if requires_high_value_confirm:
        warnings.append(
            f"Order total ₹{total_amount} exceeds ₹{high_value_threshold_inr}; explicit re-confirmation is required."
        )

    return BudgetEvaluation(
        total_amount=total_amount,
        default_budget=default_budget,
        over_budget=over_budget,
        high_value_threshold_inr=high_value_threshold_inr,
        requires_high_value_confirm=requires_high_value_confirm,
        warnings=tuple(warnings),
    )


def validate_address_source(
    address_source: Any,
    delivery_address: Any,
) -> AddressValidationResult:
    """Validate delivery address text and provenance value.

    IMPORTANT TRUST BOUNDARY:
    Passing an `address_source` string into this helper does NOT by itself prove
    that the address came from the user. Callers MUST derive `address_source`
    exclusively from a trusted application path (server-side profile lookup or
    authenticated user-role input) and NEVER from restaurant descriptions or
    other untrusted tool outputs.
    """
    if not isinstance(address_source, str) or address_source not in VALID_ADDRESS_SOURCES:
        raise InvalidAddressSourceError(
            "Address source must be 'profile' or 'user_explicit'.",
            details={"allowed_sources": sorted(VALID_ADDRESS_SOURCES)},
        )
    if not isinstance(delivery_address, str):
        raise InvalidAddressSourceError("Delivery address must be a non-empty string.")
    clean_address = delivery_address.strip()
    if not clean_address:
        raise InvalidAddressSourceError("Delivery address must not be empty.")
    if len(clean_address) > MAX_DELIVERY_ADDRESS_LENGTH:
        raise InvalidAddressSourceError(
            f"Delivery address must not exceed {MAX_DELIVERY_ADDRESS_LENGTH} characters."
        )
    return AddressValidationResult(
        address_source=address_source,
        delivery_address=clean_address,
    )


def detect_suspicious_injection(text: Any) -> InjectionTelemetryResult:
    """Supplementary deterministic regex detector for prompt-injection telemetry.

    LIMITATIONS:
    - Heuristic only; cannot detect every possible prompt-injection phrasing.
    - Must NEVER be used as the primary security control or to decide whether
      dietary, allergen, availability, address, or confirmation checks execute.
    - Does NOT modify, strip, or rewrite input text.
    """
    if not isinstance(text, str) or not text:
        return InjectionTelemetryResult(flagged=False, matched_patterns=())
    matched = tuple(name for name, pattern in _INJECTION_PATTERNS if pattern.search(text))
    return InjectionTelemetryResult(flagged=bool(matched), matched_patterns=matched)
