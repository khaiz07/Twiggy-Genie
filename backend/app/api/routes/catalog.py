from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from backend.app.api.deps import get_current_principal
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.schemas.catalog import RestaurantMenuResponse, RestaurantSearchResponse
from backend.app.services.catalog_service import get_restaurant_menu, search_restaurants

router = APIRouter(prefix="/api/restaurants", tags=["Catalog"])


@router.get(
    "",
    response_model=RestaurantSearchResponse,
    status_code=status.HTTP_200_OK,
    summary="Search open restaurants with filters and calculated delivery ETA",
)
def list_restaurants(
    city: str | None = Query(default=None, min_length=1, max_length=64),
    cuisine: str | None = Query(default=None, min_length=1, max_length=64),
    veg_only: bool | None = Query(default=None),
    max_price: int | None = Query(default=None, ge=1, le=100000),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta: int | None = Query(default=None, ge=1, le=600),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> RestaurantSearchResponse:
    return search_restaurants(
        db,
        principal,
        city=city,
        cuisine=cuisine,
        veg_only=veg_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta=max_eta,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{restaurant_id}/menu",
    response_model=RestaurantMenuResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve full menu for a restaurant with per-dish ETA",
)
def fetch_restaurant_menu(
    restaurant_id: str = Path(min_length=1, max_length=32),
    offset: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1, le=200),
    qualifying_only: bool = Query(default=False),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> RestaurantMenuResponse:
    return get_restaurant_menu(
        db,
        principal,
        restaurant_id,
        offset=offset,
        limit=limit,
        qualifying_only=qualifying_only,
    )
