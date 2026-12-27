from __future__ import annotations

import math

from sqlalchemy import Integer, case, cast, func, not_, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.core.errors import ResourceNotFoundError, ValidationDomainError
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
from backend.app.services.guardrail_service import (
    UserSafetyFilter,
    evaluate_dish_safety,
    resolve_user_safety_filter,
)


def _dish_sort_key(dish_id: str) -> tuple[int, int, str]:
    """Deterministic ascending natural sort key for canonical dish IDs (e.g. D2401 < D2425)."""
    clean = (dish_id or "").strip()
    digits = "".join(ch for ch in clean if ch.isdigit())
    if digits:
        return (0, int(digits), clean)
    return (1, 0, clean)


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
    offset: int = 0,
    limit: int | None = None,
    qualifying_only: bool = False,
) -> RestaurantMenuResponse:
    """Retrieve a restaurant's menu ordered deterministically by dish ID (no name deduplication).

    Evaluates every dish against the authenticated user's diet and allergen rules via
    `guardrail_service.evaluate_dish_safety` so callers receive accurate counts distinguishing
    total items, qualifying items, filtered-out items, unavailable items (closed restaurant),
    and pagination continuation (`has_more`, `next_offset`).

    Default (`offset=0, limit=None, qualifying_only=False`) preserves full backward
    compatibility by returning every dish on the menu. Closed restaurants return HTTP 200
    with `is_open=false`, `orderable=false`, `unavailable_count=total_dishes`, and a clear
    `status_note`. Unknown restaurant IDs raise 404 RESOURCE_NOT_FOUND.
    """
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValidationDomainError(
            "offset must be a non-negative integer.",
            details={"field": "offset"},
        )
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise ValidationDomainError(
            "limit must be a positive integer when provided.",
            details={"field": "limit"},
        )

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

    dishes = sorted(
        session.execute(
            select(Dish)
            .where(Dish.restaurant_id == restaurant.id)
            .order_by(Dish.id.asc())
        )
        .scalars()
        .all(),
        key=lambda d: _dish_sort_key(d.id),
    )

    distance_km, travel_minutes, _sample_eta, eta_reason = calculate_eta_minutes(
        preparation_minutes=0,
        origin_lat=principal.lat,
        origin_lng=principal.lng,
        dest_lat=restaurant.lat,
        dest_lng=restaurant.lng,
        travel_speed_kmh=speed_kmh,
    )

    principal_allergens = (
        list(principal.allergens)
        if isinstance(principal.allergens, tuple)
        else principal.allergens
    )
    is_open = bool(restaurant.is_open)

    all_dish_items: list[DishSummary] = []
    qualifying_count = 0
    for dish in dishes:
        _, _, dish_eta, dish_eta_reason = calculate_eta_minutes(
            preparation_minutes=dish.prep_minutes,
            origin_lat=principal.lat,
            origin_lng=principal.lng,
            dest_lat=restaurant.lat,
            dest_lng=restaurant.lng,
            travel_speed_kmh=speed_kmh,
        )
        safety_result = evaluate_dish_safety(
            principal.diet,
            principal_allergens,
            dish,
        )
        if safety_result.is_safe:
            qualifying_count += 1

        all_dish_items.append(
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
                available=is_open,
                qualifies_for_profile=bool(safety_result.is_safe),
                filter_reasons=list(safety_result.blocked_reasons),
            )
        )

    total_dishes = len(all_dish_items)
    filtered_out_count = total_dishes - qualifying_count
    unavailable_count = 0 if is_open else total_dishes

    pool = (
        [item for item in all_dish_items if item.qualifies_for_profile is True]
        if qualifying_only
        else all_dish_items
    )
    pool_total = len(pool)

    if offset >= pool_total:
        page_items: list[DishSummary] = []
    elif limit is None:
        page_items = pool[offset:]
    else:
        page_items = pool[offset : offset + limit]

    returned_count = len(page_items)
    has_more = (offset + returned_count) < pool_total
    next_offset = (offset + returned_count) if has_more else None

    note_parts = [
        f"{total_dishes} total menu item(s)",
        f"{qualifying_count} match your {principal.diet}/allergen profile",
    ]
    if filtered_out_count > 0:
        note_parts.append(f"{filtered_out_count} filtered out by your profile")
    if unavailable_count > 0:
        note_parts.append(f"{unavailable_count} currently unavailable because restaurant is closed")
    if has_more and next_offset is not None:
        remaining = pool_total - next_offset
        scope_label = "qualifying" if qualifying_only else "menu"
        note_parts.append(
            f"showing {offset + 1}-{offset + returned_count} of {pool_total} {scope_label} item(s); "
            f"{remaining} not yet displayed (next_offset={next_offset})"
        )
    elif pool_total > 0 and returned_count > 0:
        scope_label = "qualifying" if qualifying_only else "menu"
        note_parts.append(
            f"showing {offset + 1}-{offset + returned_count} of {pool_total} {scope_label} item(s)"
        )
    available_filter_note = "; ".join(note_parts) + "."

    status_note = None if is_open else "This restaurant is currently closed and cannot accept orders."
    return RestaurantMenuResponse(
        restaurant=MenuRestaurantInfo(
            id=restaurant.id,
            name=restaurant.name,
            city=restaurant.city,
            cuisine=restaurant.cuisine,
            untrusted_description=restaurant.description,
            rating=float(restaurant.rating),
            open_hours=restaurant.open_hours,
            is_open=is_open,
            orderable=is_open,
            status_note=status_note,
            price_band=int(restaurant.price_band),
            distance_km=distance_km,
            estimated_travel_minutes=travel_minutes,
            eta_unavailable_reason=eta_reason,
        ),
        dishes=page_items,
        total_dishes=total_dishes,
        qualifying_dish_count=qualifying_count,
        filtered_out_count=filtered_out_count,
        unavailable_count=unavailable_count,
        returned_count=returned_count,
        offset=offset,
        limit=limit,
        qualifying_only=bool(qualifying_only),
        has_more=has_more,
        next_offset=next_offset,
        available_filter_note=available_filter_note,
        travel_speed_kmh=speed_kmh,
    )
