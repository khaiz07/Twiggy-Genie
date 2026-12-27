from __future__ import annotations

import math
import re

from backend.app.core.errors import ValidationDomainError

EARTH_RADIUS_KM = 6371.0
DEFAULT_TRAVEL_SPEED_KMH = 25.0

# Verified dataset cities and deterministic city-center coordinates derived from
# the midpoints of twiggy_genie_v1/restaurants.json lat/lng bounds per city.
SUPPORTED_CITIES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9715, 77.5877),
    "Chennai": (13.0813, 80.2822),
    "Delhi": (28.6182, 77.2077),
    "Hyderabad": (17.3915, 78.4870),
    "Mumbai": (19.0707, 72.8796),
    "Pune": (18.5212, 73.8661),
}

_CITY_LOOKUP: dict[str, str] = {city.lower(): city for city in SUPPORTED_CITIES}

ALLOWED_DIETS: tuple[str, ...] = ("veg", "jain", "eggetarian", "nonveg")
ALLOWED_DIET_SET: frozenset[str] = frozenset(ALLOWED_DIETS)

# Explicit synonym/plural aliases mapped onto one or more canonical dataset allergen names.
# Unknown allergen strings are preserved verbatim after normalization so they are
# never silently dropped or treated as safe.
_ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "nuts": ("peanut", "tree_nut"),
    "wheat": ("gluten",),
    "eggs": ("egg",),
    "peanuts": ("peanut",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "soya": ("soy",),
    "tree_nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
}
_ALLERGEN_SEP_RE = re.compile(r"[\s\-_]+")


def normalize_city(city: str) -> str:
    """Validate and normalize a city name to its canonical dataset casing."""
    if not isinstance(city, str):
        raise ValidationDomainError("City must be a string.", details={"field": "city"})
    canonical = _CITY_LOOKUP.get(city.strip().lower())
    if canonical is None:
        raise ValidationDomainError(
            "Unsupported city. Choose one of the six supported cities.",
            details={"field": "city", "allowed_cities": sorted(SUPPORTED_CITIES.keys())},
        )
    return canonical


def get_city_centroid(city: str) -> tuple[float, float]:
    canonical = normalize_city(city)
    return SUPPORTED_CITIES[canonical]


def normalize_diet(diet: str) -> str:
    """Validate and normalize a user diet preference to lowercase."""
    if not isinstance(diet, str):
        raise ValidationDomainError("Diet must be a string.", details={"field": "diet"})
    normalized = diet.strip().lower()
    if normalized not in ALLOWED_DIET_SET:
        raise ValidationDomainError(
            "Unsupported diet value.",
            details={"field": "diet", "allowed_diets": list(ALLOWED_DIETS)},
        )
    return normalized


def normalize_allergens(allergens: list[str] | None) -> list[str]:
    """Normalize allergen strings to trimmed, lowercase, canonical, deduplicated order."""
    if allergens is None:
        return []
    if not isinstance(allergens, list):
        raise ValidationDomainError(
            "Allergens must be a list of strings.", details={"field": "allergens"}
        )
    if len(allergens) > 50:
        raise ValidationDomainError(
            "Too many allergen entries supplied.", details={"field": "allergens"}
        )
    seen: set[str] = set()
    normalized: list[str] = []
    for item in allergens:
        if not isinstance(item, str):
            raise ValidationDomainError(
                "Each allergen must be a string.", details={"field": "allergens"}
            )
        clean = _ALLERGEN_SEP_RE.sub("_", item.strip().lower()).strip("_")
        if not clean:
            continue
        if len(clean) > 64:
            raise ValidationDomainError(
                "Allergen entry exceeds maximum length.", details={"field": "allergens"}
            )
        mapped = _ALLERGEN_ALIASES.get(clean, (clean,))
        for canonical in mapped:
            if canonical not in seen:
                seen.add(canonical)
                normalized.append(canonical)
    return normalized


def normalize_email(email: str) -> str:
    if not isinstance(email, str):
        raise ValidationDomainError("Email must be a string.", details={"field": "email"})
    clean = email.strip().lower()
    if not clean or "@" not in clean or "." not in clean.split("@", 1)[-1] or len(clean) > 254:
        raise ValidationDomainError("Invalid email address.", details={"field": "email"})
    local, _, domain = clean.partition("@")
    if not local or not domain or any(ch.isspace() for ch in clean):
        raise ValidationDomainError("Invalid email address.", details={"field": "email"})
    return clean


def _is_finite_real(value: object) -> bool:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _has_valid_coords(lat: object, lng: object) -> bool:
    if not _is_finite_real(lat) or not _is_finite_real(lng):
        return False
    flat = float(lat)  # type: ignore[arg-type]
    flng = float(lng)  # type: ignore[arg-type]
    return -90.0 <= flat <= 90.0 and -180.0 <= flng <= 180.0


def haversine_distance_km(
    origin_lat: float | None,
    origin_lng: float | None,
    dest_lat: float | None,
    dest_lng: float | None,
) -> float | None:
    """Return great-circle distance in km via Haversine, or None if coordinates are missing/invalid."""
    if not _has_valid_coords(origin_lat, origin_lng) or not _has_valid_coords(dest_lat, dest_lng):
        return None
    lat1 = math.radians(float(origin_lat))  # type: ignore[arg-type]
    lng1 = math.radians(float(origin_lng))  # type: ignore[arg-type]
    lat2 = math.radians(float(dest_lat))  # type: ignore[arg-type]
    lng2 = math.radians(float(dest_lng))  # type: ignore[arg-type]

    dlat = lat2 - lat1
    dlng = lng2 - lng1
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2.0) ** 2
    )
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return EARTH_RADIUS_KM * c


def calculate_travel_minutes(
    distance_km: float | None,
    *,
    travel_speed_kmh: float = DEFAULT_TRAVEL_SPEED_KMH,
) -> float | None:
    """Compute floating-point travel time in minutes from distance and speed."""
    if not _is_finite_real(distance_km) or float(distance_km) < 0:  # type: ignore[arg-type]
        return None
    if not _is_finite_real(travel_speed_kmh) or float(travel_speed_kmh) <= 0:  # type: ignore[arg-type]
        return None
    return (float(distance_km) / float(travel_speed_kmh)) * 60.0  # type: ignore[arg-type]


def calculate_eta_minutes(
    *,
    preparation_minutes: int | float | None,
    origin_lat: float | None,
    origin_lng: float | None,
    dest_lat: float | None,
    dest_lng: float | None,
    travel_speed_kmh: float = DEFAULT_TRAVEL_SPEED_KMH,
) -> tuple[float | None, float | None, int | None, str | None]:
    """Compute `(distance_km, travel_minutes, eta_minutes, unavailable_reason)`.

    Formula:
        travel_minutes = distance_km / travel_speed_kmh * 60
        eta_minutes    = ceil(preparation_minutes + travel_minutes)

    Returns `(None, None, None, reason)` when coordinates, speed, or preparation
    time are missing/invalid — never fabricates a location or ETA.
    """
    if not _is_finite_real(preparation_minutes) or float(preparation_minutes) < 0:  # type: ignore[arg-type]
        return None, None, None, "PREPARATION_TIME_UNAVAILABLE"

    if not _is_finite_real(travel_speed_kmh) or float(travel_speed_kmh) <= 0:  # type: ignore[arg-type]
        return None, None, None, "INVALID_ETA_INPUT"

    if not _has_valid_coords(origin_lat, origin_lng):
        return None, None, None, "USER_COORDINATES_MISSING"

    if not _has_valid_coords(dest_lat, dest_lng):
        return None, None, None, "RESTAURANT_COORDINATES_MISSING"

    distance_km = haversine_distance_km(origin_lat, origin_lng, dest_lat, dest_lng)
    travel_minutes = calculate_travel_minutes(distance_km, travel_speed_kmh=travel_speed_kmh)
    if distance_km is None or travel_minutes is None:
        return None, None, None, "INVALID_ETA_INPUT"

    eta_minutes = math.ceil(float(preparation_minutes) + travel_minutes)
    return round(distance_km, 2), round(travel_minutes, 2), eta_minutes, None
