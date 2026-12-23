from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Request, status
from sqlalchemy.orm import Session

from backend.app.api.deps import get_current_principal, get_request_id
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.schemas.cart import AddCartItemRequest, CartResponse, UpdateCartItemRequest
from backend.app.services.cart_service import (
    add_to_cart,
    clear_cart,
    get_cart,
    remove_cart_item,
    update_cart_item,
)

router = APIRouter(prefix="/api/cart", tags=["Cart"])


@router.get(
    "",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="View the authenticated user's cart with live totals, ETA, and stale safety warnings",
)
def view_cart_endpoint(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> CartResponse:
    return get_cart(db, principal)


@router.post(
    "/items",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Add a dish to the authenticated user's cart",
)
def add_cart_item_endpoint(
    payload: AddCartItemRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> CartResponse:
    return add_to_cart(
        db,
        principal,
        payload,
        request_id=get_request_id(request),
        channel="rest",
    )


@router.patch(
    "/items/{dish_id}",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Update quantity for a dish in the authenticated user's cart (0 removes)",
)
def update_cart_item_endpoint(
    payload: UpdateCartItemRequest,
    request: Request,
    dish_id: str = Path(min_length=1, max_length=64),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> CartResponse:
    return update_cart_item(
        db,
        principal,
        dish_id,
        payload,
        request_id=get_request_id(request),
        channel="rest",
    )


@router.delete(
    "/items/{dish_id}",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove a dish from the authenticated user's cart",
)
def remove_cart_item_endpoint(
    dish_id: str = Path(min_length=1, max_length=64),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> CartResponse:
    return remove_cart_item(db, principal, dish_id)


@router.delete(
    "",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Clear all items from the authenticated user's cart",
)
def clear_cart_endpoint(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> CartResponse:
    return clear_cart(db, principal)
