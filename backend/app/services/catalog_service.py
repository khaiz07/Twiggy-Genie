from __future__ import annotations

import math

from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.core.errors import ResourceNotFoundError
from backend.app.core.geo import calculate_eta_minutes, normalize_city
from backend.app.core.principal import Principal
from backend.app.models.catalog import Dish, Restaurant
from backend.app.schemas.catalog import (
    DishSummary,
    MenuRestaurantInfo,
    RestaurantMenuResponse,
    RestaurantSearchResponse,
    RestaurantSummary,
)


def _dish_stats_subquery():
    """Aggregate dish metrics once per restaurant to avoid N+1 queries and duplicate rows."""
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
    """Search open restaurants using DB-side aggregation and reusable Haversine ETA math.

    - Closed restaurants (`is_open = false`) are always excluded from orderable search.
    - `veg_only = true` matches restaurants with at least one `veg_type = 'veg'` dish.
    - `max_price` matches restaurants with at least one dish priced `<= max_price`.
    - Representative search ETA uses `max(dish.prep_minutes) + travel_minutes` (rounded up).
    - `max_eta` filters only rows where a valid ETA could be calculated (never fabricates ETA).
    """
    settings = get_settings()
    speed_kmh = travel_speed_kmh if travel_speed_kmh is not None else settings.travel_speed_kmh
    city_used = normalize_city(city) if city is not None else normalize_city(principal.city)

    dish_stats = _dish_stats_subquery()
    stmt = (
        select(
            Restaurant,
            dish_stats.c.dish_count,
            dish_stats.c.min_price,
            dish_stats.c.max_prep_minutes,
            cast(dish_stats.c.has_veg_int, Integer).label("has_veg_int"),
        )
        .join(dish_stats, dish_stats.c.restaurant_id == Restaurant.id)
        .where(
            Restaurant.is_open.is_(True),
            func.lower(Restaurant.city) == city_used.lower(),
        )
    )

    if cuisine is not None and cuisine.strip():
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.strip().lower())

    if veg_only is True:
        stmt = stmt.where(dish_stats.c.has_veg_int == 1)

    if max_price is not None:
        stmt = stmt.where(dish_stats.c.min_price <= max_price)

    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)

    stmt = stmt.order_by(Restaurant.rating.desc(), Restaurant.id.asc())

    rows = session.execute(stmt).all()

    matched: list[RestaurantSummary] = []
    for rest, dish_count, min_price, max_prep_minutes, has_veg_int in rows:
        distance_km, travel_minutes, eta_minutes, eta_reason = calculate_eta_minutes(
            preparation_minutes=max_prep_minutes,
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
