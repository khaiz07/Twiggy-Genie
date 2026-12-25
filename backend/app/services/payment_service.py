"""Simulated demo payment gateway service.

Security invariants:
- NEVER connects to any real payment provider or stores real banking credentials.
- Payable amount is derived strictly from the locked server `OrderConfirmation`.
- Client-supplied amounts are rejected at schema validation (`extra="forbid"`).
- Strict user isolation on every payment read/confirm/cancel operation.
- Idempotent confirmation prevents duplicate payments and duplicate order placement.
- Failed or cancelled payments leave the confirmation unconsumed and cart intact.
- Existing REST/MCP `place_order` flow remains untouched and fully compatible.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.core.errors import (
    AppError,
    ConfirmationAlreadyUsedError,
    ConfirmationExpiredError,
    ConfirmationInvalidError,
    ConfirmationStaleError,
    HighValueReconfirmRequiredError,
    PaymentAlreadyProcessedError,
    PaymentOrderFailedError,
    ResourceNotFoundError,
)
from backend.app.core.principal import Principal
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.models.cart import Cart
from backend.app.models.catalog import Restaurant
from backend.app.models.order import Order, OrderConfirmation, OrderItem
from backend.app.models.payment import DemoPayment
from backend.app.models.user import User
from backend.app.schemas.order import OrderItemResponse, OrderResponse, PlaceOrderRequest
from backend.app.schemas.payment import (
    ConfirmDemoPaymentRequest,
    ConfirmDemoPaymentResponse,
    DemoPaymentResponse,
    InitiateDemoPaymentRequest,
)
from backend.app.services.audit_service import (
    AuditSessionFactory,
    persist_isolated_audit_event,
    record_audit_event,
)
from backend.app.services.order_service import place_order

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def generate_transaction_ref(now: datetime) -> str:
    """Generate a unique clearly-marked demo transaction reference."""
    return f"DMOPAY-{now.strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}"


def _to_payment_response(payment: DemoPayment) -> DemoPaymentResponse:
    return DemoPaymentResponse(
        id=payment.id,
        transaction_ref=payment.transaction_ref,
        method=payment.method,
        provider_label=payment.provider_label,
        amount=int(payment.amount),
        currency=payment.currency,
        status=payment.status,
        order_id=payment.order_id,
        failure_reason=payment.failure_reason,
        demo_mode=True,
        created_at=payment.created_at,
        completed_at=payment.completed_at,
    )


def _load_order_response(session: Session, order_id: uuid.UUID) -> OrderResponse | None:
    order = session.execute(select(Order).where(Order.id == order_id)).scalar_one_or_none()
    if order is None:
        return None
    restaurant = session.execute(
        select(Restaurant).where(Restaurant.id == order.restaurant_id)
    ).scalar_one_or_none()
    items = (
        session.execute(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.dish_id.asc())
        )
        .scalars()
        .all()
    )
    return OrderResponse(
        id=order.id,
        order_number=order.order_number,
        status=order.status,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant.name if restaurant is not None else order.restaurant_id,
        address_source=order.address_source,
        delivery_address=order.delivery_address,
        delivery_lat=float(order.delivery_lat),
        delivery_lng=float(order.delivery_lng),
        items=[
            OrderItemResponse(
                dish_id=it.dish_id,
                dish_name=it.dish_name,
                unit_price=int(it.unit_price),
                quantity=int(it.quantity),
                line_total=int(it.line_total),
            )
            for it in items
        ],
        subtotal_amount=int(order.subtotal_amount),
        delivery_fee=int(order.delivery_fee),
        tax_amount=int(order.tax_amount),
        total_amount=int(order.total_amount),
        prep_minutes=int(order.prep_minutes),
        travel_minutes=int(order.travel_minutes),
        eta_minutes=int(order.eta_minutes),
        placed_at=order.placed_at,
    )


def _load_locked_user_payment(
    session: Session,
    principal: Principal,
    payment_id: uuid.UUID,
    *,
    operation: str,
    request_id: str,
    channel: str,
    audit_session_factory: AuditSessionFactory | None,
) -> DemoPayment:
    payment = session.execute(
        select(DemoPayment).where(DemoPayment.id == payment_id).with_for_update()
    ).scalar_one_or_none()
    if payment is None:
        session.rollback()
        raise ResourceNotFoundError("Demo payment record was not found.")
    if payment.user_id != principal.user_id:
        session.rollback()
        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="IDOR_DENIED",
            metadata={"operation": operation, "error_code": "RESOURCE_NOT_FOUND"},
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise ResourceNotFoundError("Demo payment record was not found.")
    return payment


def initiate_demo_payment(
    session: Session,
    principal: Principal,
    payload: InitiateDemoPaymentRequest,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> DemoPaymentResponse:
    """Create (or reuse pending) demo payment derived strictly from server OrderConfirmation."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    settings = get_settings()
    conf_hash = hash_token(payload.confirmation_id)
    provider_label = payload.resolved_provider_label()

    user = session.execute(
        select(User).where(User.id == principal.user_id).with_for_update()
    ).scalar_one_or_none()
    if user is None:
        raise ResourceNotFoundError("Authenticated user was not found.")

    cart = session.execute(
        select(Cart).where(Cart.user_id == principal.user_id).with_for_update()
    ).scalar_one_or_none()

    conf = session.execute(
        select(OrderConfirmation)
        .where(
            OrderConfirmation.confirmation_hash == conf_hash,
            OrderConfirmation.user_id == user.id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if conf is None:
        raise ConfirmationInvalidError()

    if conf.consumed_at is not None:
        raise ConfirmationAlreadyUsedError()

    if conf.invalidated_at is not None:
        raise ConfirmationStaleError(
            "Order confirmation has been invalidated. Please preview your order again.",
            details={"reason": conf.invalidation_reason or "INVALIDATED"},
        )

    if _ensure_utc(conf.expires_at) <= ts:
        raise ConfirmationExpiredError()

    if cart is None or cart.version != conf.cart_version:
        raise ConfirmationStaleError(
            "Your cart has changed since the preview. Please preview your order again.",
            details={"reason": "CART_VERSION_MISMATCH"},
        )

    if user.profile_version != conf.profile_version:
        raise ConfirmationStaleError(
            "Your profile has changed since the preview. Please preview your order again.",
            details={"reason": "PROFILE_VERSION_MISMATCH"},
        )

    if conf.requires_high_value_confirm and payload.high_value_confirmed is not True:
        raise HighValueReconfirmRequiredError(
            f"Order total ₹{conf.total_amount} exceeds ₹{settings.high_value_threshold_inr}. Explicit confirmation is required before payment.",
            details={
                "total_amount": int(conf.total_amount),
                "high_value_threshold_inr": settings.high_value_threshold_inr,
            },
        )

    # Guard against duplicate successful payments for the same confirmation.
    existing_succeeded = session.execute(
        select(DemoPayment).where(
            DemoPayment.confirmation_id == conf.id,
            DemoPayment.user_id == user.id,
            DemoPayment.status == "SUCCEEDED",
        )
    ).scalar_one_or_none()
    if existing_succeeded is not None:
        raise PaymentAlreadyProcessedError(
            "A successful demo payment has already been recorded for this order preview.",
            details={
                "payment_id": str(existing_succeeded.id),
                "transaction_ref": existing_succeeded.transaction_ref,
                "order_id": str(existing_succeeded.order_id) if existing_succeeded.order_id else None,
            },
        )

    # Reuse an active unlinked PENDING payment for the same confirmation instead of creating duplicates.
    existing_pending = session.execute(
        select(DemoPayment)
        .where(
            DemoPayment.confirmation_id == conf.id,
            DemoPayment.user_id == user.id,
            DemoPayment.status == "PENDING",
        )
        .with_for_update()
    ).scalar_one_or_none()
    if existing_pending is not None:
        if existing_pending.order_id is not None:
            raise PaymentAlreadyProcessedError(
                "An order has already been confirmed for this preview.",
                details={
                    "payment_id": str(existing_pending.id),
                    "transaction_ref": existing_pending.transaction_ref,
                    "order_id": str(existing_pending.order_id),
                },
            )
        existing_pending.method = payload.method
        existing_pending.provider_label = provider_label
        existing_pending.amount = int(conf.total_amount)
        existing_pending.high_value_confirmed = bool(payload.high_value_confirmed)
        existing_pending.updated_at = ts
        session.commit()
        session.refresh(existing_pending)
        return _to_payment_response(existing_pending)

    payment = DemoPayment(
        transaction_ref=generate_transaction_ref(ts),
        user_id=user.id,
        confirmation_id=conf.id,
        order_id=None,
        method=payload.method,
        provider_label=provider_label,
        amount=int(conf.total_amount),
        currency="INR",
        status="PENDING",
        high_value_confirmed=bool(payload.high_value_confirmed),
        created_at=ts,
        updated_at=ts,
    )
    session.add(payment)
    session.flush()
    record_audit_event(
        session,
        request_id=request_id,
        user_id=user.id,
        channel=channel,
        event_type="DEMO_PAYMENT_INITIATED",
        metadata={
            "payment_id": str(payment.id),
            "transaction_ref": payment.transaction_ref,
            "method": payment.method,
            "amount": int(payment.amount),
            "demo_mode": True,
        },
        commit=False,
    )
    session.commit()
    session.refresh(payment)
    return _to_payment_response(payment)


def confirm_demo_payment(
    session: Session,
    principal: Principal,
    payment_id: uuid.UUID,
    payload: ConfirmDemoPaymentRequest,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> ConfirmDemoPaymentResponse:
    """Finalize a pending demo payment and, only on success, place the order via `place_order`."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    payment = _load_locked_user_payment(
        session,
        principal,
        payment_id,
        operation="confirm_demo_payment",
        request_id=request_id,
        channel=channel,
        audit_session_factory=audit_session_factory,
    )

    # Idempotent replay handling when this payment is already linked to a confirmed order
    # (covers both SUCCEEDED online payments and PENDING Cash on Delivery orders).
    if payment.order_id is not None:
        existing_order = _load_order_response(session, payment.order_id)
        payment_view = _to_payment_response(payment)
        session.commit()
        return ConfirmDemoPaymentResponse(
            payment=payment_view,
            order=existing_order,
            already_processed=True,
            demo_mode=True,
        )

    if payment.status == "SUCCEEDED" and payment.order_id is None:
        payment_view = _to_payment_response(payment)
        session.rollback()
        raise PaymentOrderFailedError(
            payment.failure_reason
            or "Demo payment succeeded previously, but order placement did not complete. No order was confirmed.",
            details={
                "payment": payment_view.model_dump(mode="json"),
            },
        )

    if payment.status in ("FAILED", "CANCELLED"):
        status_label = payment.status.lower()
        session.rollback()
        raise PaymentAlreadyProcessedError(
            f"This demo payment has already been {status_label}. Please start a new payment attempt.",
            details={
                "payment_id": str(payment.id),
                "status": payment.status,
            },
        )

    # Verify caller presented the exact matching confirmation token for this payment.
    conf = session.execute(
        select(OrderConfirmation).where(
            OrderConfirmation.id == payment.confirmation_id,
            OrderConfirmation.user_id == principal.user_id,
        )
    ).scalar_one_or_none()
    if conf is None or conf.confirmation_hash != hash_token(payload.confirmation_id):
        session.rollback()
        raise ConfirmationInvalidError("Confirmation token does not match this payment.")

    # Cash on Delivery: NEVER mark Paid/SUCCEEDED at checkout and NEVER require online credentials.
    if payment.method == "cod":
        if conf.consumed_at is not None:
            payment.status = "FAILED"
            payment.failure_reason = "Order confirmation was already used."
            payment.completed_at = ts
            payment.updated_at = ts
            session.commit()
            raise ConfirmationAlreadyUsedError()
        if conf.invalidated_at is not None:
            payment.status = "FAILED"
            payment.failure_reason = "Order preview was invalidated because your cart or profile changed."
            payment.completed_at = ts
            payment.updated_at = ts
            session.commit()
            raise ConfirmationStaleError(
                "Order confirmation has been invalidated. Please preview your order again.",
                details={"reason": conf.invalidation_reason or "INVALIDATED"},
            )
        if _ensure_utc(conf.expires_at) <= ts:
            payment.status = "FAILED"
            payment.failure_reason = "Order preview expired before COD confirmation completed."
            payment.completed_at = ts
            payment.updated_at = ts
            session.commit()
            raise ConfirmationExpiredError()

        try:
            placed_order = place_order(
                session,
                principal,
                PlaceOrderRequest(
                    confirmation_id=payload.confirmation_id,
                    high_value_confirmed=bool(payment.high_value_confirmed),
                ),
                request_id=request_id,
                channel=channel,
                audit_session_factory=audit_session_factory,
                now=ts,
            )
        except AppError as exc:
            p_fail = session.execute(
                select(DemoPayment)
                .where(DemoPayment.id == payment_id, DemoPayment.user_id == principal.user_id)
                .with_for_update()
            ).scalar_one()
            p_fail.status = "FAILED"
            p_fail.failure_reason = f"COD order could not be confirmed ({exc.code}: {exc.message})."
            p_fail.completed_at = ts
            p_fail.updated_at = ts
            record_audit_event(
                session,
                request_id=request_id,
                user_id=principal.user_id,
                channel=channel,
                event_type="DEMO_COD_ORDER_FAILED",
                metadata={
                    "payment_id": str(p_fail.id),
                    "transaction_ref": p_fail.transaction_ref,
                    "order_error_code": exc.code,
                    "demo_mode": True,
                },
                commit=False,
            )
            session.commit()
            raise

        p_cod = session.execute(
            select(DemoPayment)
            .where(DemoPayment.id == payment_id, DemoPayment.user_id == principal.user_id)
            .with_for_update()
        ).scalar_one()
        p_cod.order_id = placed_order.id
        # Explicitly remain PENDING until cash is collected on delivery.
        p_cod.status = "PENDING"
        p_cod.completed_at = None
        p_cod.failure_reason = None
        p_cod.updated_at = ts
        record_audit_event(
            session,
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="DEMO_COD_ORDER_CONFIRMED",
            metadata={
                "payment_id": str(p_cod.id),
                "transaction_ref": p_cod.transaction_ref,
                "order_id": str(placed_order.id),
                "amount": int(p_cod.amount),
                "status": "PENDING",
                "demo_mode": True,
            },
            commit=False,
        )
        session.commit()
        session.refresh(p_cod)
        return ConfirmDemoPaymentResponse(
            payment=_to_payment_response(p_cod),
            order=placed_order,
            already_processed=False,
            demo_mode=True,
        )

    # Handle simulated failure — leave confirmation unconsumed & cart intact.
    if payload.simulate_failure:
        payment.status = "FAILED"
        payment.failure_reason = "Simulated payment decline (demo mode). No money was charged and your cart is unchanged."
        payment.completed_at = ts
        payment.updated_at = ts
        record_audit_event(
            session,
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="DEMO_PAYMENT_FAILED",
            metadata={
                "payment_id": str(payment.id),
                "transaction_ref": payment.transaction_ref,
                "method": payment.method,
                "amount": int(payment.amount),
                "demo_mode": True,
            },
            commit=False,
        )
        session.commit()
        session.refresh(payment)
        return ConfirmDemoPaymentResponse(
            payment=_to_payment_response(payment),
            order=None,
            already_processed=False,
            demo_mode=True,
        )

    # Re-check confirmation validity before marking payment SUCCEEDED.
    if conf.consumed_at is not None:
        payment.status = "FAILED"
        payment.failure_reason = "Order confirmation was already used before payment completed."
        payment.completed_at = ts
        payment.updated_at = ts
        session.commit()
        raise ConfirmationAlreadyUsedError()
    if conf.invalidated_at is not None:
        payment.status = "FAILED"
        payment.failure_reason = "Order preview was invalidated because your cart or profile changed."
        payment.completed_at = ts
        payment.updated_at = ts
        session.commit()
        raise ConfirmationStaleError(
            "Order confirmation has been invalidated. Please preview your order again.",
            details={"reason": conf.invalidation_reason or "INVALIDATED"},
        )
    if _ensure_utc(conf.expires_at) <= ts:
        payment.status = "FAILED"
        payment.failure_reason = "Order preview expired before payment completed."
        payment.completed_at = ts
        payment.updated_at = ts
        session.commit()
        raise ConfirmationExpiredError()

    # Persist SUCCEEDED demo payment durably before invoking order placement.
    payment.status = "SUCCEEDED"
    payment.completed_at = ts
    payment.updated_at = ts
    payment.failure_reason = None
    record_audit_event(
        session,
        request_id=request_id,
        user_id=principal.user_id,
        channel=channel,
        event_type="DEMO_PAYMENT_SUCCEEDED",
        metadata={
            "payment_id": str(payment.id),
            "transaction_ref": payment.transaction_ref,
            "method": payment.method,
            "amount": int(payment.amount),
            "demo_mode": True,
        },
        commit=False,
    )
    session.commit()

    # Now run the existing validated atomic order-placement lifecycle.
    try:
        placed_order = place_order(
            session,
            principal,
            PlaceOrderRequest(
                confirmation_id=payload.confirmation_id,
                high_value_confirmed=bool(payment.high_value_confirmed),
            ),
            request_id=request_id,
            channel=channel,
            audit_session_factory=audit_session_factory,
            now=ts,
        )
    except AppError as exc:
        # Payment succeeded (demo), but order could NOT be placed. Record cleanly without lying!
        p_reload = session.execute(
            select(DemoPayment)
            .where(DemoPayment.id == payment_id, DemoPayment.user_id == principal.user_id)
            .with_for_update()
        ).scalar_one()
        p_reload.failure_reason = (
            f"Order could not be confirmed ({exc.code}: {exc.message}). "
            "Demo payment is flagged for automatic reversal — no real money was charged."
        )
        p_reload.updated_at = ts
        record_audit_event(
            session,
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="DEMO_PAYMENT_ORDER_FAILED",
            metadata={
                "payment_id": str(p_reload.id),
                "transaction_ref": p_reload.transaction_ref,
                "order_error_code": exc.code,
                "demo_mode": True,
            },
            commit=False,
        )
        session.commit()
        session.refresh(p_reload)
        raise PaymentOrderFailedError(
            p_reload.failure_reason,
            details={
                "payment": _to_payment_response(p_reload).model_dump(mode="json"),
                "order_error_code": exc.code,
                "order_error_message": exc.message,
            },
        ) from exc

    # Link confirmed order ID to the succeeded demo payment record.
    p_link = session.execute(
        select(DemoPayment)
        .where(DemoPayment.id == payment_id, DemoPayment.user_id == principal.user_id)
        .with_for_update()
    ).scalar_one()
    p_link.order_id = placed_order.id
    p_link.updated_at = ts
    session.commit()
    session.refresh(p_link)

    return ConfirmDemoPaymentResponse(
        payment=_to_payment_response(p_link),
        order=placed_order,
        already_processed=False,
        demo_mode=True,
    )


def cancel_demo_payment(
    session: Session,
    principal: Principal,
    payment_id: uuid.UUID,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> DemoPaymentResponse:
    """Cancel a pending demo payment without touching the confirmation or cart."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    payment = _load_locked_user_payment(
        session,
        principal,
        payment_id,
        operation="cancel_demo_payment",
        request_id=request_id,
        channel=channel,
        audit_session_factory=audit_session_factory,
    )

    if payment.status == "CANCELLED":
        view = _to_payment_response(payment)
        session.commit()
        return view

    if payment.order_id is not None:
        session.rollback()
        raise PaymentAlreadyProcessedError(
            "Cannot cancel a payment record for an already confirmed order.",
            details={
                "payment_id": str(payment.id),
                "order_id": str(payment.order_id),
                "status": payment.status,
            },
        )

    if payment.status in ("SUCCEEDED", "FAILED"):
        status_label = payment.status.lower()
        session.rollback()
        raise PaymentAlreadyProcessedError(
            f"Cannot cancel a demo payment that has already {status_label}.",
            details={"payment_id": str(payment.id), "status": payment.status},
        )

    payment.status = "CANCELLED"
    payment.failure_reason = "Cancelled by user before payment completion."
    payment.completed_at = ts
    payment.updated_at = ts
    record_audit_event(
        session,
        request_id=request_id,
        user_id=principal.user_id,
        channel=channel,
        event_type="DEMO_PAYMENT_CANCELLED",
        metadata={
            "payment_id": str(payment.id),
            "transaction_ref": payment.transaction_ref,
            "method": payment.method,
            "amount": int(payment.amount),
            "demo_mode": True,
        },
        commit=False,
    )
    session.commit()
    session.refresh(payment)
    return _to_payment_response(payment)


def get_demo_payment(
    session: Session,
    principal: Principal,
    payment_id: uuid.UUID,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
) -> DemoPaymentResponse:
    payment = session.execute(
        select(DemoPayment).where(DemoPayment.id == payment_id)
    ).scalar_one_or_none()
    if payment is None:
        raise ResourceNotFoundError("Demo payment record was not found.")
    if payment.user_id != principal.user_id:
        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="IDOR_DENIED",
            metadata={"operation": "get_demo_payment", "error_code": "RESOURCE_NOT_FOUND"},
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise ResourceNotFoundError("Demo payment record was not found.")
    return _to_payment_response(payment)
