from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from backend.app.api.deps import get_current_principal, get_request_id
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.schemas.order import (
    OrderHistoryResponse,
    OrderPreviewRequest,
    OrderPreviewResponse,
    OrderResponse,
    PlaceOrderRequest,
)
from backend.app.services.order_service import list_user_orders, place_order, preview_order

router = APIRouter(prefix="/api/orders", tags=["Orders"])

OrderStatusFilter = Literal[
    "ALL",
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
]


@router.get(
    "",
    response_model=OrderHistoryResponse,
    status_code=status.HTTP_200_OK,
    summary="List paginated previous order history for the authenticated user (newest first)",
)
def list_orders_endpoint(
    status_filter: OrderStatusFilter | None = Query(
        default=None,
        alias="status",
        description="Optional filter: ALL, DELIVERED, CANCELLED, or active order status.",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> OrderHistoryResponse:
    return list_user_orders(
        db,
        principal,
        status_filter=status_filter,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/preview",
    response_model=OrderPreviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Revalidate cart, calculate trusted totals and ETA, and issue a single-use confirmation ID",
)
def preview_order_endpoint(
    payload: OrderPreviewRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> OrderPreviewResponse:
    return preview_order(
        db,
        principal,
        payload,
        request_id=get_request_id(request),
        channel="rest",
    )


@router.post(
    "/place",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically place an order using a valid unexpired single-use confirmation ID",
)
def place_order_endpoint(
    payload: PlaceOrderRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> OrderResponse:
    return place_order(
        db,
        principal,
        payload,
        request_id=get_request_id(request),
        channel="rest",
    )
