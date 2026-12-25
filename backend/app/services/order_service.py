"""Secure order preview, confirmation, and atomic placement service (Phase 2C.5).

Canonical lock ordering (deadlock-free with auth_service and cart_service):
    1. users                (FOR UPDATE)
    2. carts                (FOR UPDATE)
    3. order_confirmations  (FOR UPDATE, in place_order)
    4. restaurants          (FOR SHARE)
    5. dishes               (ORDER BY id ASC, FOR SHARE)
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.config import get_settings
from backend.app.core.errors import (
    AppError,
    CartEmptyError,
    ConfirmationAlreadyUsedError,
    ConfirmationExpiredError,
    ConfirmationInvalidError,
    ConfirmationStaleError,
    DeliveryLocationUnavailableError,
    HighValueReconfirmRequiredError,
    OrderNotCancellableError,
    ResourceNotFoundError,
)
from backend.app.core.geo import calculate_eta_minutes
from backend.app.core.principal import Principal
from backend.app.core.security import constant_time_equals, hash_token
from backend.app.db import get_session_factory
from backend.app.models.cart import Cart, CartItem
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.order import Order, OrderConfirmation, OrderItem, OrderStatusEvent
from backend.app.models.payment import DemoPayment
from backend.app.models.user import User
from backend.app.schemas.order import (
    OrderCancelResponse,
    OrderHistoryItemResponse,
    OrderHistoryResponse,
    OrderItemResponse,
    OrderPaymentSummary,
    OrderPreviewItemView,
    OrderPreviewRequest,
    OrderPreviewResponse,
    OrderPreviewRestaurantView,
    OrderResponse,
    OrderStatusEventView,
    OrderTrackingResponse,
    PlaceOrderRequest,
)
from backend.app.services.audit_service import (
    AuditSessionFactory,
    persist_isolated_audit_event,
    record_audit_event,
)
from backend.app.services.guardrail_service import (
    assert_cart_items_safe,
    evaluate_budget_and_high_value,
    validate_address_source,
)

logger = logging.getLogger(__name__)
CONFIRMATION_PREFIX = "cfm_"
ORDERS_CONFIRMATION_UNIQUE = "uq_orders_confirmation_id"
ORDERS_ORDER_NUMBER_UNIQUE = "uq_orders_order_number"
MAX_ORDER_NUMBER_ATTEMPTS = 5


def _get_pg_constraint_name(exc: IntegrityError) -> str | None:
    """Extract PostgreSQL constraint name from a SQLAlchemy IntegrityError safely."""
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return str(name) if isinstance(name, str) and name else None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def generate_confirmation_id() -> str:
    """Generate a cryptographically secure confirmation ID prefixed with `cfm_`."""
    return f"{CONFIRMATION_PREFIX}{secrets.token_urlsafe(32)}"


def generate_order_number(now: datetime) -> str:
    return f"TWG-{now.strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}"


def build_canonical_snapshot(
    *,
    restaurant_id: str,
    address_source: str,
    delivery_address: str,
    delivery_lat: float,
    delivery_lng: float,
    subtotal_amount: int,
    delivery_fee: int,
    tax_amount: int,
    total_amount: int,
    eta_minutes: int,
    items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """Build deterministic sorted item records, full canonical snapshot, and SHA-256 hash."""
    sorted_items = sorted(
        (
            {
                "dish_id": str(item["dish_id"]),
                "dish_name": str(item["dish_name"]),
                "unit_price": int(item["unit_price"]),
                "quantity": int(item["quantity"]),
                "line_total": int(item["line_total"]),
                "prep_minutes": int(item["prep_minutes"]),
            }
            for item in items
        ),
        key=lambda x: x["dish_id"],
    )
    snapshot_dict = {
        "restaurant_id": str(restaurant_id),
        "address_source": str(address_source),
        "delivery_address": str(delivery_address),
        "delivery_lat": float(delivery_lat),
        "delivery_lng": float(delivery_lng),
        "subtotal_amount": int(subtotal_amount),
        "delivery_fee": int(delivery_fee),
        "tax_amount": int(tax_amount),
        "total_amount": int(total_amount),
        "eta_minutes": int(eta_minutes),
        "items": sorted_items,
    }
    serialized = json.dumps(snapshot_dict, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return sorted_items, snapshot_dict, digest


def _compute_totals(subtotal: int, *, delivery_fee_cfg: int, tax_rate_pct: int) -> tuple[int, int, int]:
    delivery_fee = int(delivery_fee_cfg)
    tax_amount = round(subtotal * tax_rate_pct / 100)
    return delivery_fee, tax_amount, subtotal + delivery_fee + tax_amount


def _audit_event_for_error(code: str) -> str:
    return {
        "CART_EMPTY": "ORDER_PREVIEW_EMPTY_CART",
        "CART_RESTAURANT_INCONSISTENT": "ORDER_CART_INCONSISTENT",
        "DIET_VIOLATION": "DIET_BLOCK",
        "ALLERGEN_VIOLATION": "ALLERGEN_BLOCK",
        "RESTAURANT_CLOSED": "CLOSED_RESTAURANT_BLOCK",
        "CONFIRMATION_INVALID": "CONFIRMATION_INVALID",
        "CONFIRMATION_EXPIRED": "CONFIRMATION_EXPIRED",
        "CONFIRMATION_ALREADY_USED": "CONFIRMATION_REPLAY",
        "CONFIRMATION_STALE": "CONFIRMATION_STALE",
        "HIGH_VALUE_RECONFIRM_REQUIRED": "HIGH_VALUE_RECONFIRM_REQUIRED",
        "INVALID_ADDRESS_SOURCE": "INVALID_ADDRESS_SOURCE",
        "DELIVERY_LOCATION_UNAVAILABLE": "DELIVERY_LOCATION_UNAVAILABLE",
    }.get(code, code)


def _lock_user_and_cart(session: Session, user_id: uuid.UUID) -> tuple[User, Cart]:
    """Acquire locks strictly in order: User -> Cart."""
    user = session.execute(
        select(User).where(User.id == user_id).with_for_update()
    ).scalar_one_or_none()
    if user is None:
        raise ResourceNotFoundError("Authenticated user was not found.")

    cart = session.execute(
        select(Cart).where(Cart.user_id == user_id).with_for_update()
    ).scalar_one_or_none()
    if cart is None:
        raise CartEmptyError()
    return user, cart


def _load_locked_cart_contents(
    session: Session,
    cart: Cart,
    *,
    inconsistency_error: type[AppError],
) -> tuple[Restaurant, list[tuple[CartItem, Dish]]]:
    """Load and lock restaurant + dishes (sorted by dish ID) and enforce consistency."""
    cart_items = (
        session.execute(
            select(CartItem)
            .where(CartItem.cart_id == cart.id)
            .order_by(CartItem.dish_id.asc())
        )
        .scalars()
        .all()
    )
    if not cart_items:
        raise CartEmptyError()

    if cart.restaurant_id is None:
        raise inconsistency_error(
            "Cart restaurant association is missing. Please clear your cart and re-add items.",
            details={"reason": "CART_RESTAURANT_NULL"},
        )

    restaurant = session.execute(
        select(Restaurant).where(Restaurant.id == cart.restaurant_id).with_for_update(read=True)
    ).scalar_one_or_none()
    if restaurant is None:
        raise inconsistency_error(
            "Restaurant associated with cart was not found.",
            details={"reason": "RESTAURANT_MISSING"},
        )

    dish_ids = sorted({ci.dish_id for ci in cart_items})
    dishes_map = {
        d.id: d
        for d in session.execute(
            select(Dish)
            .where(Dish.id.in_(dish_ids))
            .order_by(Dish.id.asc())
            .with_for_update(read=True)
        )
        .scalars()
        .all()
    }
    if len(dishes_map) != len(dish_ids):
        raise inconsistency_error(
            "One or more dishes in your cart no longer exist.",
            details={"reason": "DISH_MISSING"},
        )

    pairs: list[tuple[CartItem, Dish]] = []
    for ci in cart_items:
        dish = dishes_map[ci.dish_id]
        if dish.restaurant_id != restaurant.id:
            raise inconsistency_error(
                "Cart items reference inconsistent restaurants.",
                details={"reason": "CART_RESTAURANT_INCONSISTENT"},
            )
        pairs.append((ci, dish))

    return restaurant, pairs


def preview_order(
    session: Session,
    principal: Principal,
    payload: OrderPreviewRequest,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> OrderPreviewResponse:
    """Validate cart & guardrails, snapshot trusted DB state, and issue a single-use confirmation."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    settings = get_settings()

    try:
        user, cart = _lock_user_and_cart(session, principal.user_id)
        restaurant, pairs = _load_locked_cart_contents(
            session,
            cart,
            inconsistency_error=ConfirmationStaleError,
        )

        # Revalidate restaurant open + every dish against live user profile (diet & allergens)
        assert_cart_items_safe(user, restaurant, [dish for _ci, dish in pairs])

        # Resolve delivery address provenance strictly via trusted server logic
        fields = payload.model_fields_set
        has_explicit_address = "delivery_address" in fields and payload.delivery_address is not None
        has_explicit_coords = (
            "delivery_lat" in fields
            and "delivery_lng" in fields
            and payload.delivery_lat is not None
            and payload.delivery_lng is not None
        )

        if has_explicit_address or has_explicit_coords:
            address_source = "user_explicit"
            raw_address = payload.delivery_address if has_explicit_address else user.address
            deliv_lat = float(payload.delivery_lat) if has_explicit_coords else user.lat
            deliv_lng = float(payload.delivery_lng) if has_explicit_coords else user.lng
        else:
            address_source = "profile"
            raw_address = user.address
            deliv_lat = user.lat
            deliv_lng = user.lng

        validated_addr = validate_address_source(address_source, raw_address)

        # Calculate trusted prices and prep time from live locked DB rows
        raw_items: list[dict[str, Any]] = []
        subtotal_amount = 0
        max_prep_minutes = 0
        for ci, dish in pairs:
            unit_price = int(dish.price)
            qty = int(ci.quantity)
            line_total = unit_price * qty
            subtotal_amount += line_total
            prep = int(dish.prep_minutes)
            if prep > max_prep_minutes:
                max_prep_minutes = prep
            raw_items.append(
                {
                    "dish_id": dish.id,
                    "dish_name": dish.name,
                    "unit_price": unit_price,
                    "quantity": qty,
                    "line_total": line_total,
                    "prep_minutes": prep,
                }
            )

        delivery_fee, tax_amount, total_amount = _compute_totals(
            subtotal_amount,
            delivery_fee_cfg=settings.delivery_fee_inr,
            tax_rate_pct=settings.tax_rate_percent,
        )

        _dist_km, _travel_min, eta_minutes, eta_reason = calculate_eta_minutes(
            preparation_minutes=max_prep_minutes,
            origin_lat=deliv_lat,
            origin_lng=deliv_lng,
            dest_lat=restaurant.lat,
            dest_lng=restaurant.lng,
            travel_speed_kmh=settings.travel_speed_kmh,
        )
        if eta_minutes is None:
            raise DeliveryLocationUnavailableError(
                "Delivery coordinates are missing or invalid; cannot calculate delivery ETA.",
                details={"reason": eta_reason or "ETA_UNAVAILABLE"},
            )

        travel_minutes = max(0, eta_minutes - max_prep_minutes)

        budget_eval = evaluate_budget_and_high_value(
            total_amount,
            default_budget=user.default_budget,
            high_value_threshold_inr=settings.high_value_threshold_inr,
        )

        sorted_items, _snapshot_dict, snapshot_hash = build_canonical_snapshot(
            restaurant_id=restaurant.id,
            address_source=validated_addr.address_source,
            delivery_address=validated_addr.delivery_address,
            delivery_lat=float(deliv_lat),
            delivery_lng=float(deliv_lng),
            subtotal_amount=subtotal_amount,
            delivery_fee=delivery_fee,
            tax_amount=tax_amount,
            total_amount=total_amount,
            eta_minutes=eta_minutes,
            items=raw_items,
        )

        # Supersede any prior outstanding unconsumed confirmations for this user
        session.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.user_id == user.id,
                OrderConfirmation.consumed_at.is_(None),
                OrderConfirmation.invalidated_at.is_(None),
            )
            .values(
                invalidated_at=ts,
                invalidation_reason="SUPERSEDED_BY_NEW_PREVIEW",
            )
        )

        raw_confirmation_id = generate_confirmation_id()
        expires_at = ts + timedelta(seconds=settings.confirmation_ttl_seconds)
        conf = OrderConfirmation(
            confirmation_hash=hash_token(raw_confirmation_id),
            user_id=user.id,
            restaurant_id=restaurant.id,
            cart_version=cart.version,
            profile_version=user.profile_version,
            snapshot_hash=snapshot_hash,
            address_source=validated_addr.address_source,
            delivery_address=validated_addr.delivery_address,
            delivery_lat=float(deliv_lat),
            delivery_lng=float(deliv_lng),
            subtotal_amount=subtotal_amount,
            delivery_fee=delivery_fee,
            tax_amount=tax_amount,
            total_amount=total_amount,
            eta_minutes=eta_minutes,
            items_snapshot=sorted_items,
            requires_high_value_confirm=budget_eval.requires_high_value_confirm,
            expires_at=expires_at,
        )
        session.add(conf)
        session.commit()

        return OrderPreviewResponse(
            confirmation_id=raw_confirmation_id,
            expires_at=expires_at,
            cart_version=cart.version,
            profile_version=user.profile_version,
            restaurant=OrderPreviewRestaurantView(
                id=restaurant.id,
                name=restaurant.name,
                city=restaurant.city,
                cuisine=restaurant.cuisine,
                is_open=bool(restaurant.is_open),
                untrusted_description=restaurant.description,
            ),
            address_source=validated_addr.address_source,
            delivery_address=validated_addr.delivery_address,
            delivery_lat=float(deliv_lat),
            delivery_lng=float(deliv_lng),
            items=[OrderPreviewItemView(**item) for item in sorted_items],
            subtotal_amount=subtotal_amount,
            delivery_fee=delivery_fee,
            tax_amount=tax_amount,
            total_amount=total_amount,
            prep_minutes=max_prep_minutes,
            travel_minutes=travel_minutes,
            eta_minutes=eta_minutes,
            default_budget=budget_eval.default_budget,
            over_budget=budget_eval.over_budget,
            high_value_threshold_inr=budget_eval.high_value_threshold_inr,
            requires_high_value_confirm=budget_eval.requires_high_value_confirm,
            warnings=list(budget_eval.warnings),
        )

    except AppError as exc:
        session.rollback()
        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type=_audit_event_for_error(exc.code),
            metadata={
                "operation": "preview_order",
                "error_code": exc.code,
                "details": exc.details,
            },
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise


def place_order(
    session: Session,
    principal: Principal,
    payload: PlaceOrderRequest,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> OrderResponse:
    """Atomically verify confirmation, snapshot integrity, guardrails, and place one order.

    Follows strict lock order: User -> Cart -> OrderConfirmation -> Restaurant -> Dishes.
    """
    ts = _ensure_utc(now) if now is not None else _utcnow()
    settings = get_settings()
    conf_hash = hash_token(payload.confirmation_id)

    try:
        # 1. User -> 2. Cart
        user, cart = _lock_user_and_cart(session, principal.user_id)

        # 3. OrderConfirmation (strictly scoped to caller's user_id)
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

        # Verify cart & profile versions match snapshot before inspecting items
        if cart.version != conf.cart_version:
            raise ConfirmationStaleError(
                "Your cart has changed since the preview. Please preview your order again.",
                details={"reason": "CART_VERSION_MISMATCH"},
            )
        if user.profile_version != conf.profile_version:
            raise ConfirmationStaleError(
                "Your profile has changed since the preview. Please preview your order again.",
                details={"reason": "PROFILE_VERSION_MISMATCH"},
            )

        # 4. Restaurant -> 5. Dishes (sorted by dish ID)
        restaurant, pairs = _load_locked_cart_contents(
            session,
            cart,
            inconsistency_error=ConfirmationStaleError,
        )
        if restaurant.id != conf.restaurant_id:
            raise ConfirmationStaleError(
                "Cart restaurant does not match confirmation snapshot.",
                details={"reason": "RESTAURANT_MISMATCH"},
            )

        # Revalidate restaurant availability and dietary/allergen safety against live DB state
        assert_cart_items_safe(user, restaurant, [dish for _ci, dish in pairs])

        # Revalidate delivery address provenance
        validated_addr = validate_address_source(conf.address_source, conf.delivery_address)

        # Reconstruct canonical snapshot from locked live DB rows and verify exact match
        rebuilt_raw_items: list[dict[str, Any]] = []
        rebuilt_subtotal = 0
        max_prep_minutes = 0
        for ci, dish in pairs:
            unit_price = int(dish.price)
            qty = int(ci.quantity)
            line_total = unit_price * qty
            rebuilt_subtotal += line_total
            prep = int(dish.prep_minutes)
            if prep > max_prep_minutes:
                max_prep_minutes = prep
            rebuilt_raw_items.append(
                {
                    "dish_id": dish.id,
                    "dish_name": dish.name,
                    "unit_price": unit_price,
                    "quantity": qty,
                    "line_total": line_total,
                    "prep_minutes": prep,
                }
            )

        rebuilt_delivery_fee, rebuilt_tax, rebuilt_total = _compute_totals(
            rebuilt_subtotal,
            delivery_fee_cfg=settings.delivery_fee_inr,
            tax_rate_pct=settings.tax_rate_percent,
        )

        _dist_km, _travel_min, rebuilt_eta, eta_reason = calculate_eta_minutes(
            preparation_minutes=max_prep_minutes,
            origin_lat=conf.delivery_lat,
            origin_lng=conf.delivery_lng,
            dest_lat=restaurant.lat,
            dest_lng=restaurant.lng,
            travel_speed_kmh=settings.travel_speed_kmh,
        )
        if rebuilt_eta is None:
            raise DeliveryLocationUnavailableError(
                "Delivery coordinates are missing or invalid.",
                details={"reason": eta_reason or "ETA_UNAVAILABLE"},
            )

        rebuilt_items, _rebuilt_snapshot, rebuilt_hash = build_canonical_snapshot(
            restaurant_id=restaurant.id,
            address_source=validated_addr.address_source,
            delivery_address=validated_addr.delivery_address,
            delivery_lat=float(conf.delivery_lat),
            delivery_lng=float(conf.delivery_lng),
            subtotal_amount=rebuilt_subtotal,
            delivery_fee=rebuilt_delivery_fee,
            tax_amount=rebuilt_tax,
            total_amount=rebuilt_total,
            eta_minutes=rebuilt_eta,
            items=rebuilt_raw_items,
        )

        if (
            conf.items_snapshot != rebuilt_items
            or conf.subtotal_amount != rebuilt_subtotal
            or conf.delivery_fee != rebuilt_delivery_fee
            or conf.tax_amount != rebuilt_tax
            or conf.total_amount != rebuilt_total
            or conf.eta_minutes != rebuilt_eta
            or not constant_time_equals(conf.snapshot_hash, rebuilt_hash)
        ):
            raise ConfirmationStaleError(
                "Order snapshot integrity check failed. Please preview your order again.",
                details={"reason": "SNAPSHOT_MISMATCH"},
            )

        # Enforce high-value acknowledgement strictly when total > threshold
        budget_eval = evaluate_budget_and_high_value(
            rebuilt_total,
            default_budget=user.default_budget,
            high_value_threshold_inr=settings.high_value_threshold_inr,
        )
        needs_high_value = conf.requires_high_value_confirm or budget_eval.requires_high_value_confirm
        if needs_high_value and payload.high_value_confirmed is not True:
            raise HighValueReconfirmRequiredError(
                f"Order total ₹{rebuilt_total} exceeds ₹{settings.high_value_threshold_inr}. Explicit high_value_confirmed=true is required.",
                details={
                    "total_amount": rebuilt_total,
                    "high_value_threshold_inr": settings.high_value_threshold_inr,
                },
            )

        # Atomic single-use confirmation consumption
        consume_res = session.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.id == conf.id,
                OrderConfirmation.consumed_at.is_(None),
                OrderConfirmation.invalidated_at.is_(None),
            )
            .values(
                consumed_at=ts,
                high_value_acknowledged_at=(ts if needs_high_value else conf.high_value_acknowledged_at),
            )
        )
        if consume_res.rowcount != 1:
            raise ConfirmationAlreadyUsedError()

        travel_minutes = max(0, rebuilt_eta - max_prep_minutes)
        order: Order | None = None
        for attempt in range(MAX_ORDER_NUMBER_ATTEMPTS):
            candidate = Order(
                order_number=generate_order_number(ts),
                user_id=user.id,
                restaurant_id=restaurant.id,
                confirmation_id=conf.id,
                status="PLACED",
                address_source=validated_addr.address_source,
                delivery_address=validated_addr.delivery_address,
                delivery_lat=float(conf.delivery_lat),
                delivery_lng=float(conf.delivery_lng),
                subtotal_amount=rebuilt_subtotal,
                delivery_fee=rebuilt_delivery_fee,
                tax_amount=rebuilt_tax,
                total_amount=rebuilt_total,
                prep_minutes=max_prep_minutes,
                travel_minutes=travel_minutes,
                eta_minutes=rebuilt_eta,
                placed_at=ts,
                updated_at=ts,
            )
            try:
                with session.begin_nested():
                    session.add(candidate)
                    session.flush()
                order = candidate
                break
            except IntegrityError as insert_exc:
                constraint_name = _get_pg_constraint_name(insert_exc)
                if constraint_name == ORDERS_ORDER_NUMBER_UNIQUE:
                    if attempt + 1 < MAX_ORDER_NUMBER_ATTEMPTS:
                        continue
                    raise AppError(
                        code="ORDER_NUMBER_GENERATION_FAILED",
                        message="Unable to generate a unique order number. Please try again.",
                        status_code=503,
                    ) from insert_exc
                if constraint_name == ORDERS_CONFIRMATION_UNIQUE:
                    raise ConfirmationAlreadyUsedError() from insert_exc
                raise

        assert order is not None

        # Create order items strictly from the verified snapshot items
        order_item_views: list[OrderItemResponse] = []
        for snap_item in rebuilt_items:
            session.add(
                OrderItem(
                    order_id=order.id,
                    dish_id=snap_item["dish_id"],
                    dish_name=snap_item["dish_name"],
                    unit_price=snap_item["unit_price"],
                    quantity=snap_item["quantity"],
                    line_total=snap_item["line_total"],
                )
            )
            order_item_views.append(
                OrderItemResponse(
                    dish_id=snap_item["dish_id"],
                    dish_name=snap_item["dish_name"],
                    unit_price=snap_item["unit_price"],
                    quantity=snap_item["quantity"],
                    line_total=snap_item["line_total"],
                )
            )

        session.add(
            OrderStatusEvent(
                order_id=order.id,
                from_status=None,
                to_status="PLACED",
                occurred_at=ts,
                source="order_created",
            )
        )

        # Clear cart only after order creation has succeeded inside this transaction
        session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        cart.version += 1
        cart.updated_at = ts

        # Invalidate any other leftover unconsumed confirmations for this user
        session.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.user_id == user.id,
                OrderConfirmation.id != conf.id,
                OrderConfirmation.consumed_at.is_(None),
                OrderConfirmation.invalidated_at.is_(None),
            )
            .values(
                invalidated_at=ts,
                invalidation_reason="ORDER_PLACED",
            )
        )

        # Record ORDER_PLACED atomically with order creation (no raw confirmation_id or tokens)
        record_audit_event(
            session,
            request_id=request_id,
            user_id=user.id,
            channel=channel,
            event_type="ORDER_PLACED",
            metadata={
                "order_id": str(order.id),
                "order_number": order.order_number,
                "restaurant_id": restaurant.id,
                "total_amount": rebuilt_total,
                "item_count": sum(i["quantity"] for i in rebuilt_items),
                "address_source": validated_addr.address_source,
                "high_value_confirmed": bool(needs_high_value),
            },
            commit=False,
        )

        session.commit()

        return OrderResponse(
            id=order.id,
            order_number=order.order_number,
            status=order.status,
            restaurant_id=restaurant.id,
            restaurant_name=restaurant.name,
            address_source=order.address_source,
            delivery_address=order.delivery_address,
            delivery_lat=float(order.delivery_lat),
            delivery_lng=float(order.delivery_lng),
            items=order_item_views,
            subtotal_amount=order.subtotal_amount,
            delivery_fee=order.delivery_fee,
            tax_amount=order.tax_amount,
            total_amount=order.total_amount,
            prep_minutes=order.prep_minutes,
            travel_minutes=order.travel_minutes,
            eta_minutes=order.eta_minutes,
            placed_at=order.placed_at,
        )

    except IntegrityError as exc:
        session.rollback()
        constraint_name = _get_pg_constraint_name(exc)
        if constraint_name == ORDERS_CONFIRMATION_UNIQUE:
            persist_isolated_audit_event(
                request_id=request_id,
                user_id=principal.user_id,
                channel=channel,
                event_type="CONFIRMATION_REPLAY",
                metadata={
                    "operation": "place_order",
                    "error_code": "CONFIRMATION_ALREADY_USED",
                },
                session_factory_provider=audit_session_factory or get_session_factory,
                logger=logger,
            )
            raise ConfirmationAlreadyUsedError() from exc

        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="ORDER_INTEGRITY_ERROR",
            metadata={
                "operation": "place_order",
                "error_code": "INTERNAL_ERROR",
            },
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise AppError(
            code="INTERNAL_ERROR",
            message="An unexpected database integrity error occurred.",
            status_code=500,
        ) from exc

    except AppError as exc:
        session.rollback()
        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type=_audit_event_for_error(exc.code),
            metadata={
                "operation": "place_order",
                "error_code": exc.code,
                "details": exc.details,
            },
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise


ACTIVE_LIFECYCLE_ORDER: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)
CANCELLABLE_ORDER_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})
TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset({"DELIVERED", "CANCELLED"})


def _status_thresholds_seconds(
    *,
    mode: str,
    prep_minutes: int,
    travel_minutes: int,
) -> tuple[tuple[str, int], ...]:
    """Return ordered `(status, elapsed_seconds_threshold)` milestones."""
    if mode == "realistic":
        accepted_s = 60
        preparing_s = 120
        out_s = max(preparing_s + 60, max(1, int(prep_minutes)) * 60)
        delivered_s = max(out_s + 60, out_s + max(1, int(travel_minutes)) * 60)
        return (
            ("ACCEPTED", accepted_s),
            ("PREPARING", preparing_s),
            ("OUT_FOR_DELIVERY", out_s),
            ("DELIVERED", delivered_s),
        )
    # Default competition `demo` mode (exact approved boundaries):
    # 0-9s PLACED, 10-29s ACCEPTED, 30-59s PREPARING, 60-119s OUT_FOR_DELIVERY, 120s+ DELIVERED.
    return (
        ("ACCEPTED", 10),
        ("PREPARING", 30),
        ("OUT_FOR_DELIVERY", 60),
        ("DELIVERED", 120),
    )


def _compute_remaining_minutes(
    *,
    status: str,
    elapsed_seconds: int,
    mode: str,
    prep_minutes: int,
    travel_minutes: int,
    eta_minutes: int,
) -> int:
    if status in TERMINAL_ORDER_STATUSES:
        return 0
    if mode == "demo":
        total_seconds = 120
        remaining_s = max(0, total_seconds - elapsed_seconds)
        return (remaining_s + 59) // 60 if remaining_s > 0 else 0
    thresholds = _status_thresholds_seconds(
        mode=mode, prep_minutes=prep_minutes, travel_minutes=travel_minutes
    )
    total_seconds = max(int(eta_minutes) * 60, thresholds[-1][1])
    remaining_s = max(0, total_seconds - elapsed_seconds)
    return (remaining_s + 59) // 60 if remaining_s > 0 else 0


def sync_order_status(
    session: Session,
    order: Order,
    *,
    now: datetime | None = None,
    simulation_mode: str | None = None,
) -> list[OrderStatusEvent]:
    """Lazily advance a non-terminal order along the lifecycle clock and persist skipped events.

    Never regresses terminal states (`DELIVERED`, `CANCELLED`). Caller should hold
    `FOR UPDATE` on `order` when concurrent writers (e.g., `cancel_order`) may race.
    Does not commit so callers control transaction boundaries.
    """
    if order.status in TERMINAL_ORDER_STATUSES:
        return []

    settings = get_settings()
    mode = simulation_mode if simulation_mode is not None else settings.order_simulation_mode
    ts = _ensure_utc(now) if now is not None else _utcnow()
    placed_at = _ensure_utc(order.placed_at)
    elapsed_seconds = max(0, int((ts - placed_at).total_seconds()))

    if order.status not in ACTIVE_LIFECYCLE_ORDER:
        return []

    current_idx = ACTIVE_LIFECYCLE_ORDER.index(order.status)
    thresholds = _status_thresholds_seconds(
        mode=mode,
        prep_minutes=int(order.prep_minutes),
        travel_minutes=int(order.travel_minutes),
    )

    new_events: list[OrderStatusEvent] = []
    prev_status = order.status
    for target_status, threshold_s in thresholds:
        target_idx = ACTIVE_LIFECYCLE_ORDER.index(target_status)
        if target_idx <= current_idx:
            continue
        if elapsed_seconds < threshold_s:
            break
        event_ts = placed_at + timedelta(seconds=threshold_s)
        event = OrderStatusEvent(
            order_id=order.id,
            from_status=prev_status,
            to_status=target_status,
            occurred_at=event_ts,
            source="system_clock",
        )
        session.add(event)
        new_events.append(event)
        prev_status = target_status
        current_idx = target_idx

    if new_events:
        order.status = prev_status
        order.updated_at = ts

    return new_events


def _parse_order_identifier(order_id: str) -> tuple[uuid.UUID | None, str | None]:
    clean = order_id.strip() if isinstance(order_id, str) else ""
    if not clean:
        return None, None
    try:
        return uuid.UUID(clean), clean
    except ValueError:
        return None, clean


def _load_locked_user_order(
    session: Session,
    principal: Principal,
    order_id: str,
) -> tuple[Order | None, bool]:
    """Lookup order by UUID or order_number under FOR UPDATE scoped strictly to caller.

    Returns `(order, exists_for_other_user)`.
    """
    parsed_uuid, raw_ref = _parse_order_identifier(order_id)
    if raw_ref is None:
        return None, False

    if parsed_uuid is not None:
        stmt = select(Order).where(Order.id == parsed_uuid).with_for_update()
    else:
        stmt = select(Order).where(Order.order_number == raw_ref).with_for_update()

    order = session.execute(stmt).scalar_one_or_none()
    if order is None:
        return None, False
    if order.user_id != principal.user_id:
        return None, True
    return order, False


def _load_timeline_views(session: Session, order_id: uuid.UUID) -> list[OrderStatusEventView]:
    events = (
        session.execute(
            select(OrderStatusEvent)
            .where(OrderStatusEvent.order_id == order_id)
            .order_by(OrderStatusEvent.occurred_at.asc(), OrderStatusEvent.id.asc())
        )
        .scalars()
        .all()
    )
    return [
        OrderStatusEventView(
            from_status=ev.from_status,
            to_status=ev.to_status,
            occurred_at=ev.occurred_at,
            source=ev.source,
        )
        for ev in events
    ]


def track_order(
    session: Session,
    principal: Principal,
    order_id: str,
    *,
    request_id: str = "req_internal",
    channel: str = "mcp",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
    simulation_mode: str | None = None,
) -> OrderTrackingResponse:
    """Return user-scoped order status & timeline after synchronizing clock-based progression."""
    settings = get_settings()
    mode = simulation_mode if simulation_mode is not None else settings.order_simulation_mode
    ts = _ensure_utc(now) if now is not None else _utcnow()

    order, cross_user = _load_locked_user_order(session, principal, order_id)
    if order is None:
        session.rollback()
        if cross_user:
            persist_isolated_audit_event(
                request_id=request_id,
                user_id=principal.user_id,
                channel=channel,
                event_type="IDOR_DENIED",
                metadata={"operation": "track_order", "error_code": "RESOURCE_NOT_FOUND"},
                session_factory_provider=audit_session_factory or get_session_factory,
                logger=logger,
            )
        raise ResourceNotFoundError(
            "Order was not found.",
            details={"order_id": order_id.strip() if isinstance(order_id, str) else ""},
        )

    new_events = sync_order_status(session, order, now=ts, simulation_mode=mode)
    if new_events:
        session.flush()
    restaurant = session.execute(
        select(Restaurant).where(Restaurant.id == order.restaurant_id)
    ).scalar_one_or_none()
    timeline = _load_timeline_views(session, order.id)
    session.commit()

    elapsed_seconds = max(0, int((ts - _ensure_utc(order.placed_at)).total_seconds()))
    remaining_minutes = _compute_remaining_minutes(
        status=order.status,
        elapsed_seconds=elapsed_seconds,
        mode=mode,
        prep_minutes=int(order.prep_minutes),
        travel_minutes=int(order.travel_minutes),
        eta_minutes=int(order.eta_minutes),
    )

    return OrderTrackingResponse(
        order_id=order.id,
        order_number=order.order_number,
        status=order.status,
        simulation_mode=mode,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant.name if restaurant is not None else order.restaurant_id,
        address_source=order.address_source,
        delivery_address=order.delivery_address,
        total_amount=int(order.total_amount),
        prep_minutes=int(order.prep_minutes),
        travel_minutes=int(order.travel_minutes),
        eta_minutes=int(order.eta_minutes),
        elapsed_seconds=elapsed_seconds,
        estimated_minutes_remaining=remaining_minutes,
        placed_at=order.placed_at,
        cancelled_at=order.cancelled_at,
        cancel_reason=order.cancel_reason,
        timeline=timeline,
    )


def cancel_order(
    session: Session,
    principal: Principal,
    order_id: str,
    *,
    reason: str | None = None,
    request_id: str = "req_internal",
    channel: str = "mcp",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
    simulation_mode: str | None = None,
) -> OrderCancelResponse:
    """Cancel an order only in PLACED or ACCEPTED after synchronizing its status under lock."""
    settings = get_settings()
    mode = simulation_mode if simulation_mode is not None else settings.order_simulation_mode
    ts = _ensure_utc(now) if now is not None else _utcnow()
    clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None

    order, cross_user = _load_locked_user_order(session, principal, order_id)
    if order is None:
        session.rollback()
        if cross_user:
            persist_isolated_audit_event(
                request_id=request_id,
                user_id=principal.user_id,
                channel=channel,
                event_type="IDOR_DENIED",
                metadata={"operation": "cancel_order", "error_code": "RESOURCE_NOT_FOUND"},
                session_factory_provider=audit_session_factory or get_session_factory,
                logger=logger,
            )
        raise ResourceNotFoundError(
            "Order was not found.",
            details={"order_id": order_id.strip() if isinstance(order_id, str) else ""},
        )

    # Always synchronize status before checking cancellation eligibility!
    new_events = sync_order_status(session, order, now=ts, simulation_mode=mode)
    if order.status not in CANCELLABLE_ORDER_STATUSES:
        current_status = order.status
        # Persist clock advancement events if any occurred before rejecting cancellation.
        if new_events:
            session.commit()
        else:
            session.rollback()
        persist_isolated_audit_event(
            request_id=request_id,
            user_id=principal.user_id,
            channel=channel,
            event_type="ORDER_NOT_CANCELLABLE",
            metadata={
                "operation": "cancel_order",
                "order_id": str(order.id),
                "order_number": order.order_number,
                "current_status": current_status,
            },
            session_factory_provider=audit_session_factory or get_session_factory,
            logger=logger,
        )
        raise OrderNotCancellableError(
            f"Order {order.order_number} cannot be cancelled because it is already {current_status}.",
            details={
                "order_id": str(order.id),
                "order_number": order.order_number,
                "status": current_status,
            },
        )

    previous_status = order.status
    order.status = "CANCELLED"
    order.cancelled_at = ts
    order.cancel_reason = clean_reason
    order.updated_at = ts
    session.add(
        OrderStatusEvent(
            order_id=order.id,
            from_status=previous_status,
            to_status="CANCELLED",
            occurred_at=ts,
            source="user_cancel",
        )
    )
    record_audit_event(
        session,
        request_id=request_id,
        user_id=principal.user_id,
        channel=channel,
        event_type="ORDER_CANCELLED",
        metadata={
            "order_id": str(order.id),
            "order_number": order.order_number,
            "previous_status": previous_status,
            "refund_amount": int(order.total_amount),
            "has_reason": bool(clean_reason),
        },
        commit=False,
    )
    session.flush()
    timeline = _load_timeline_views(session, order.id)
    session.commit()

    return OrderCancelResponse(
        order_id=order.id,
        order_number=order.order_number,
        status=order.status,
        cancelled_at=ts,
        reason=clean_reason,
        refund_amount=int(order.total_amount),
        timeline=timeline,
    )


def list_user_orders(
    session: Session,
    principal: Principal,
    *,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> OrderHistoryResponse:
    """Return paginated, newest-first order history strictly scoped to the authenticated user."""
    filters = [Order.user_id == principal.user_id]
    if status_filter is not None:
        normalized = status_filter.strip().upper()
        if normalized and normalized != "ALL":
            filters.append(Order.status == normalized)

    total = int(
        session.execute(select(func.count(Order.id)).where(*filters)).scalar_one()
    )
    safe_page = max(1, int(page))
    safe_page_size = max(1, min(50, int(page_size)))
    total_pages = (total + safe_page_size - 1) // safe_page_size if total > 0 else 0
    offset = (safe_page - 1) * safe_page_size

    if total == 0 or offset >= total:
        return OrderHistoryResponse(
            orders=[],
            total=total,
            page=safe_page,
            page_size=safe_page_size,
            total_pages=total_pages,
            has_more=False,
        )

    rows = (
        session.execute(
            select(Order)
            .where(*filters)
            .options(selectinload(Order.items))
            .order_by(Order.placed_at.desc(), Order.id.desc())
            .offset(offset)
            .limit(safe_page_size)
        )
        .scalars()
        .all()
    )

    restaurant_ids = sorted({o.restaurant_id for o in rows})
    restaurants_map: dict[str, Restaurant] = {}
    if restaurant_ids:
        restaurants = (
            session.execute(select(Restaurant).where(Restaurant.id.in_(restaurant_ids)))
            .scalars()
            .all()
        )
        restaurants_map = {r.id: r for r in restaurants}

    order_ids = [o.id for o in rows]
    payments_by_order: dict[uuid.UUID, DemoPayment] = {}
    if order_ids:
        payment_rows = (
            session.execute(
                select(DemoPayment).where(
                    DemoPayment.order_id.in_(order_ids),
                    DemoPayment.user_id == principal.user_id,
                )
            )
            .scalars()
            .all()
        )
        payments_by_order = {
            pay.order_id: pay for pay in payment_rows if pay.order_id is not None
        }

    order_views: list[OrderHistoryItemResponse] = []
    for order in rows:
        rest = restaurants_map.get(order.restaurant_id)
        pay = payments_by_order.get(order.id)
        payment_summary: OrderPaymentSummary | None = None
        if pay is not None:
            show_tx_ref = pay.status == "SUCCEEDED" and pay.method != "cod"
            payment_summary = OrderPaymentSummary(
                payment_id=pay.id,
                method=pay.method,
                provider_label=pay.provider_label,
                status=pay.status,
                amount=int(pay.amount),
                currency=pay.currency,
                transaction_ref=(pay.transaction_ref if show_tx_ref else None),
                completed_at=pay.completed_at,
            )
        sorted_items = sorted(order.items, key=lambda it: (it.dish_name.lower(), it.dish_id))
        item_views = [
            OrderItemResponse(
                dish_id=it.dish_id,
                dish_name=it.dish_name,
                unit_price=int(it.unit_price),
                quantity=int(it.quantity),
                line_total=int(it.line_total),
            )
            for it in sorted_items
        ]
        order_views.append(
            OrderHistoryItemResponse(
                id=order.id,
                order_number=order.order_number,
                status=order.status,
                restaurant_id=order.restaurant_id,
                restaurant_name=rest.name if rest is not None else order.restaurant_id,
                restaurant_cuisine=rest.cuisine if rest is not None else None,
                restaurant_city=rest.city if rest is not None else None,
                address_source=order.address_source,
                delivery_address=order.delivery_address,
                items=item_views,
                item_count=sum(it.quantity for it in item_views),
                subtotal_amount=int(order.subtotal_amount),
                delivery_fee=int(order.delivery_fee),
                tax_amount=int(order.tax_amount),
                total_amount=int(order.total_amount),
                prep_minutes=int(order.prep_minutes),
                travel_minutes=int(order.travel_minutes),
                eta_minutes=int(order.eta_minutes),
                placed_at=order.placed_at,
                cancelled_at=order.cancelled_at,
                cancel_reason=order.cancel_reason,
                updated_at=order.updated_at,
                payment=payment_summary,
            )
        )

    return OrderHistoryResponse(
        orders=order_views,
        total=total,
        page=safe_page,
        page_size=safe_page_size,
        total_pages=total_pages,
        has_more=(safe_page * safe_page_size) < total,
    )
