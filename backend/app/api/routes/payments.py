from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from backend.app.api.deps import get_current_principal, get_request_id
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.schemas.payment import (
    ConfirmDemoPaymentRequest,
    ConfirmDemoPaymentResponse,
    DemoPaymentResponse,
    InitiateDemoPaymentRequest,
)
from backend.app.services.payment_service import (
    cancel_demo_payment,
    confirm_demo_payment,
    get_demo_payment,
    initiate_demo_payment,
)

router = APIRouter(prefix="/api/payments/demo", tags=["Demo Payments"])


@router.post(
    "/initiate",
    response_model=DemoPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Initiate a simulated demo payment derived strictly from the server order preview",
)
def initiate_demo_payment_endpoint(
    payload: InitiateDemoPaymentRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> DemoPaymentResponse:
    return initiate_demo_payment(
        db,
        principal,
        payload,
        request_id=get_request_id(request),
        channel="rest",
    )


@router.post(
    "/{payment_id}/confirm",
    response_model=ConfirmDemoPaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Confirm a pending simulated demo payment and place the order atomically on success",
)
def confirm_demo_payment_endpoint(
    payment_id: uuid.UUID,
    payload: ConfirmDemoPaymentRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> ConfirmDemoPaymentResponse:
    return confirm_demo_payment(
        db,
        principal,
        payment_id,
        payload,
        request_id=get_request_id(request),
        channel="rest",
    )


@router.post(
    "/{payment_id}/cancel",
    response_model=DemoPaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel a pending simulated demo payment without placing an order",
)
def cancel_demo_payment_endpoint(
    payment_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> DemoPaymentResponse:
    return cancel_demo_payment(
        db,
        principal,
        payment_id,
        request_id=get_request_id(request),
        channel="rest",
    )


@router.get(
    "/{payment_id}",
    response_model=DemoPaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a simulated demo payment belonging to the authenticated user",
)
def get_demo_payment_endpoint(
    payment_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> DemoPaymentResponse:
    return get_demo_payment(
        db,
        principal,
        payment_id,
        request_id=get_request_id(request),
        channel="rest",
    )
