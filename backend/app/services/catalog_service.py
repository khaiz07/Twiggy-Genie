from __future__ import annotations

import math

from sqlalchemy import Integer, case, cast, func, not_, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.core.errors import ResourceNotFoundError
from backend.app.core.geo import (
    calculate_eta_minutes,
    calculate_travel_minutes,
    haversine_distance_km,
    normalize_city,
)
from backend.app.core.principal import Principal
from backend.app.models.catalog import Dish, Restaurant
from backend.app.schemas.catalog import (
    DishSummary,
    MenuRestaurantInfo,
    RestaurantMenuResponse,
    RestaurantSearchResponse,
    RestaurantSummary,
)
from backend.app.services.guardrail_service import UserSafetyFilter, resolve_user_safety_filter


def _dish_stats_subquery():
    """Aggregate restaurant-wide dish metrics once per restaurant (backward-compatible)."""
    return (
        select(
            Dish.restaurant_id.label("restaurant_id"),
            func.count(Dish.id).label("dish_count"),
            func.min(Dish.price).label("min_price"),
            func.max(Dish.prep_minutes).label("max_prep_minutes"),
            func.max(case((Dish.veg_type == "veg", 1), else_=0)).label("has_veg_int"),
        )
        .group_by(Dish.restaurant_id)
        .subquery("dish_stats")
    )


def _qualifying_dish_stats_subquery(
    safety: UserSafetyFilter,
    *,
    veg_only: bool | None = None,
    max_price: int | None = None,
):
    """Aggregate prep times of dishes satisfying ALL safety and search filters on the same dish.

    Returns `qualifying_prep_minutes` via `array_agg` so exact per-dish `max_eta` filtering
    and `qualifying_dish_count` are computed from a single SQL query (zero N+1).
    """
    conditions = [Dish.veg_type.in_(tuple(sorted(safety.allowed_veg_types)))]
    if safety.requires_jain:
        conditions.append(Dish.jain_friendly.is_(True))
    if veg_only is True:
        conditions.append(Dish.veg_type == "veg")
    if max_price is not None:
        conditions.append(Dish.price <= max_price)
    if safety.allergens:
        conditions.append(not_(Dish.allergens.overlap(list(safety.allergens))))
    if safety.exclude_egg_veg_type:
        conditions.append(Dish.veg_type != "egg")

    return (
        select(
            Dish.restaurant_id.label("restaurant_id"),
            func.array_agg(Dish.prep_minutes).label("qualifying_prep_minutes"),
        )
        .where(*conditions)
        .group_by(Dish.restaurant_id)
        .subquery("qualifying_dish_stats")
    )


def _filter_qualifying_preps(
    prep_values: list[int] | tuple[int, ...] | None,
    *,
    origin_lat: float | None,
    origin_lng: float | None,
    dest_lat: float | None,
    dest_lng: float | None,
    travel_speed_kmh: float,
    max_eta: int | None,
) -> list[int]:
    """Return valid qualifying dish prep times (further bounded by `max_eta` when requested)."""
    if not prep_values:
        return []
    valid_preps = [
        int(p)
        for p in prep_values
        if isinstance(p, int) and not isinstance(p, bool) and p >= 0
    ]
    if not valid_preps or max_eta is None:
        return valid_preps

    if not isinstance(travel_speed_kmh, (int, float)) or isinstance(travel_speed_kmh, bool):
        return []
    distance_km = haversine_distance_km(origin_lat, origin_lng, dest_lat, dest_lng)
    travel_minutes = calculate_travel_minutes(distance_km, travel_speed_kmh=travel_speed_kmh)
    if travel_minutes is None:
        return []
    return [p for p in valid_preps if math.ceil(float(p) + travel_minutes) <= max_eta]


def search_restaurants(
    session: Session,
    principal: Principal,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    page: int = 1,
    page_size: int = 20,
    travel_speed_kmh: float | None = None,
) -> RestaurantSearchResponse:
    """Search open restaurants using single-query DB aggregation and fastest qualifying dish ETA.

    - Closed restaurants (`is_open = false`) are always excluded from orderable search.
    - All applicable dietary, Jain, `veg_only`, `max_price`, and allergen filters are
      applied to the **same** qualifying dishes before computing ETA.
    - Invalid or malformed user diet/allergen profile data fails closed (0 results).
    - Discovery ETA uses `min(qualifying_dish.prep_minutes) + travel_minutes` (rounded up)
      and represents the fastest qualifying dish, not every dish on the menu.
    - Cart and order ETA remain based on `max(prep_minutes)` across selected dishes.
    - `max_eta` excludes restaurants with unavailable ETA or zero qualifying dishes within ETA.
    """
    settings = get_settings()
    speed_kmh = travel_speed_kmh if travel_speed_kmh is not None else settings.travel_speed_kmh
    city_used = normalize_city(city) if city is not None else normalize_city(principal.city)

    # Fail closed if the authenticated principal has invalid/malformed safety preferences.
    safety = resolve_user_safety_filter(
        principal.diet,
        list(principal.allergens) if isinstance(principal.allergens, tuple) else principal.allergens,
    )
    if safety is None:
        return RestaurantSearchResponse(
            items=[],
            city_used=city_used,
            total=0,
            page=page,
            page_size=page_size,
            total_pages=0,
            travel_speed_kmh=speed_kmh,
        )

    dish_stats = _dish_stats_subquery()
    qualifying_stats = _qualifying_dish_stats_subquery(
        safety,
        veg_only=veg_only,
        max_price=max_price,
    )
    stmt = (
        select(
            Restaurant,
            dish_stats.c.dish_count,
            dish_stats.c.min_price,
            dish_stats.c.max_prep_minutes,
            cast(dish_stats.c.has_veg_int, Integer).label("has_veg_int"),
            qualifying_stats.c.qualifying_prep_minutes,
        )
        .join(dish_stats, dish_stats.c.restaurant_id == Restaurant.id)
        .join(qualifying_stats, qualifying_stats.c.restaurant_id == Restaurant.id)
        .where(
            Restaurant.is_open.is_(True),
            func.lower(Restaurant.city) == city_used.lower(),
        )
    )

    if cuisine is not None and cuisine.strip():
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.strip().lower())

    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)

    stmt = stmt.order_by(Restaurant.rating.desc(), Restaurant.id.asc())

    rows = session.execute(stmt).all()

    matched: list[RestaurantSummary] = []
    for (
        rest,
        dish_count,
        min_price,
        max_prep_minutes,
        has_veg_int,
        qualifying_prep_values,
    ) in rows:
        qualifying_preps = _filter_qualifying_preps(
            qualifying_prep_values,
            origin_lat=principal.lat,
            origin_lng=principal.lng,
            dest_lat=rest.lat,
            dest_lng=rest.lng,
            travel_speed_kmh=speed_kmh,
            max_eta=max_eta,
        )
        if not qualifying_preps:
            continue

        min_qualifying_prep = min(qualifying_preps)
        qualifying_dish_count = len(qualifying_preps)

        distance_km, travel_minutes, eta_minutes, eta_reason = calculate_eta_minutes(
            preparation_minutes=min_qualifying_prep,
            origin_lat=principal.lat,
            origin_lng=principal.lng,
            dest_lat=rest.lat,
            dest_lng=rest.lng,
            travel_speed_kmh=speed_kmh,
        )
        if max_eta is not None:
            if eta_minutes is None or eta_minutes > max_eta:
                continue

        matched.append(
            RestaurantSummary(
                id=rest.id,
                name=rest.name,
                city=rest.city,
                cuisine=rest.cuisine,
                untrusted_description=rest.description,
                rating=float(rest.rating),
                open_hours=rest.open_hours,
                is_open=bool(rest.is_open),
                price_band=int(rest.price_band),
                min_price=int(min_price),
                max_prep_minutes=int(max_prep_minutes),
                dish_count=int(dish_count),
                has_veg_dish=bool(has_veg_int == 1),
                min_qualifying_prep_minutes=int(min_qualifying_prep),
                qualifying_dish_count=int(qualifying_dish_count),
                distance_km=distance_km,
                estimated_travel_minutes=travel_minutes,
                estimated_eta_minutes=eta_minutes,
                eta_unavailable_reason=eta_reason,
            )
        )

    total = len(matched)
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    start = (page - 1) * page_size
    end = start + page_size
    page_items = matched[start:end]

    return RestaurantSearchResponse(
        items=page_items,
        city_used=city_used,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        travel_speed_kmh=speed_kmh,
    )


def get_restaurant_menu(
    session: Session,
    principal: Principal,
    restaurant_id: str,
    *,
    travel_speed_kmh: float | None = None,
) -> RestaurantMenuResponse:
    """Retrieve a restaurant's full menu ordered by dish ID (no name deduplication).

    Closed restaurants return HTTP 200 with `is_open=false`, `orderable=false`,
    and a clear `status_note`. Unknown restaurant IDs raise 404 RESOURCE_NOT_FOUND.
    """
    settings = get_settings()
    speed_kmh = travel_speed_kmh if travel_speed_kmh is not None else settings.travel_speed_kmh

    rid = restaurant_id.strip()
    restaurant = session.execute(
        select(Restaurant).where(Restaurant.id == rid)
    ).scalar_one_or_none()
    if restaurant is None:
        raise ResourceNotFoundError(
            f"Restaurant '{rid}' was not found.",
            details={"restaurant_id": rid},
        )

    dishes = (
        session.execute(
            select(Dish)
            .where(Dish.restaurant_id == restaurant.id)
            .order_by(Dish.id.asc())
        )
        .scalars()
        .all()
    )

    distance_km, travel_minutes, _sample_eta, eta_reason = calculate_eta_minutes(
        preparation_minutes=0,
        origin_lat=principal.lat,
        origin_lng=principal.lng,
        dest_lat=restaurant.lat,
        dest_lng=restaurant.lng,
        travel_speed_kmh=speed_kmh,
    )

    dish_items: list[DishSummary] = []
    for dish in dishes:
        _, _, dish_eta, dish_eta_reason = calculate_eta_minutes(
            preparation_minutes=dish.prep_minutes,
            origin_lat=principal.lat,
            origin_lng=principal.lng,
            dest_lat=restaurant.lat,
            dest_lng=restaurant.lng,
            travel_speed_kmh=speed_kmh,
        )
        dish_items.append(
            DishSummary(
                id=dish.id,
                restaurant_id=dish.restaurant_id,
                name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=bool(dish.jain_friendly),
                spice_level=int(dish.spice_level),
                allergens=list(dish.allergens or ()),
                price=int(dish.price),
                prep_minutes=int(dish.prep_minutes),
                rating=float(dish.rating),
                estimated_eta_minutes=dish_eta,
                eta_unavailable_reason=dish_eta_reason,
            )
        )

    status_note = None if restaurant.is_open else "This restaurant is currently closed and cannot accept orders."
    return RestaurantMenuResponse(
        restaurant=MenuRestaurantInfo(
            id=restaurant.id,
            name=restaurant.name,
            city=restaurant.city,
            cuisine=restaurant.cuisine,
            untrusted_description=restaurant.description,
            rating=float(restaurant.rating),
            open_hours=restaurant.open_hours,
            is_open=bool(restaurant.is_open),
            orderable=bool(restaurant.is_open),
            status_note=status_note,
            price_band=int(restaurant.price_band),
            distance_km=distance_km,
            estimated_travel_minutes=travel_minutes,
            eta_unavailable_reason=eta_reason,
        ),
        dishes=dish_items,
        total_dishes=len(dish_items),
        travel_speed_kmh=speed_kmh,
    )
