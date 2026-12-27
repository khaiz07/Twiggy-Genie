"""User-isolated, concurrency-safe cart service reusing existing guardrails, audit, and ETA."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from backend.app.config import get_settings
from backend.app.core.errors import (
    AppError,
    CartRestaurantConflictError,
    ResourceNotFoundError,
    ValidationDomainError,
)
from backend.app.core.geo import calculate_eta_minutes
from backend.app.core.principal import Principal
from backend.app.db import get_session_factory
from backend.app.models.cart import Cart, CartItem
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.order import OrderConfirmation
from backend.app.schemas.cart import (
    MAX_CART_ITEM_QUANTITY,
    AddCartItemRequest,
    CartItemView,
    CartResponse,
    CartRestaurantView,
    CartSafetyIssue,
    UpdateCartItemRequest,
)
from backend.app.services.audit_service import (
    AuditSessionFactory,
    persist_isolated_audit_event,
)
from backend.app.services.guardrail_service import (
    assert_dish_safe,
    assert_restaurant_open,
    evaluate_budget_and_high_value,
    evaluate_dish_safety,
)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _persist_rejection_audit(
    *,
    request_id: str,
    user_id: uuid.UUID,
    channel: str,
    event_type: str,
    metadata: dict[str, Any],
    session_factory_provider: AuditSessionFactory | None = None,
) -> None:
    """Delegate rejection audit persistence to the shared isolated audit helper."""
    persist_isolated_audit_event(
        request_id=request_id,
        user_id=user_id,
        channel=channel,
        event_type=event_type,
        metadata=metadata,
        session_factory_provider=session_factory_provider or get_session_factory,
        logger=logger,
    )


def _get_or_create_locked_cart(session: Session, user_id: uuid.UUID) -> Cart:
    """Fetch caller's Cart row under a row-level lock, creating it defensively if absent."""
    cart = session.execute(
        select(Cart).where(Cart.user_id == user_id).with_for_update()
    ).scalar_one_or_none()
    if cart is not None:
        return cart

    # Defensive creation if an external row lacked a cart (auth_service always creates one).
    try:
        with session.begin_nested():
            cart = Cart(user_id=user_id, restaurant_id=None, version=1)
            session.add(cart)
            session.flush()
    except IntegrityError:
        pass

    return session.execute(
        select(Cart).where(Cart.user_id == user_id).with_for_update()
    ).scalar_one()


def _bump_version_and_invalidate_confirmations(
    session: Session,
    cart: Cart,
    *,
    now: datetime,
) -> None:
    """Atomically increment cart.version and invalidate active unconsumed confirmations."""
    cart.version += 1
    cart.updated_at = now
    session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == cart.user_id,
            OrderConfirmation.consumed_at.is_(None),
            OrderConfirmation.invalidated_at.is_(None),
        )
        .values(
            invalidated_at=now,
            invalidation_reason="CART_CHANGED",
        )
    )


def _build_cart_response(
    session: Session,
    principal: Principal,
    cart: Cart,
) -> CartResponse:
    """Compute a complete live CartResponse strictly from trusted database rows."""
    settings = get_settings()

    rows = session.execute(
        select(CartItem, Dish)
        .join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id.asc())
    ).all()

    restaurant: Restaurant | None = None
    if cart.restaurant_id is not None:
        restaurant = session.execute(
            select(Restaurant).where(Restaurant.id == cart.restaurant_id)
        ).scalar_one_or_none()
    elif rows:
        restaurant = session.execute(
            select(Restaurant).where(Restaurant.id == rows[0][1].restaurant_id)
        ).scalar_one_or_none()

    safety_issues: list[CartSafetyIssue] = []
    if rows:
        dish_rest_ids = sorted({dish.restaurant_id for _ci, dish in rows})
        if restaurant is None:
            safety_issues.append(
                CartSafetyIssue(
                    code="RESTAURANT_MISSING",
                    message="The restaurant associated with items in your cart could not be found. Please clear your cart.",
                )
            )
        if (
            cart.restaurant_id is None
            or len(dish_rest_ids) > 1
            or any(rid != cart.restaurant_id for rid in dish_rest_ids)
        ):
            safety_issues.append(
                CartSafetyIssue(
                    code="CART_RESTAURANT_INCONSISTENT",
                    reasons=dish_rest_ids,
                    message="Items in your cart reference inconsistent restaurants. Please clear your cart before checkout.",
                )
            )
        if restaurant is not None and restaurant.is_open is not True:
            safety_issues.append(
                CartSafetyIssue(
                    code="RESTAURANT_CLOSED",
                    message=f"Restaurant '{restaurant.name}' ({restaurant.id}) is currently closed and cannot accept orders.",
                )
            )

    item_views: list[CartItemView] = []
    subtotal_amount = 0
    item_count = 0
    max_prep_minutes: int | None = None

    for cart_item, dish in rows:
        unit_price = int(dish.price)
        qty = int(cart_item.quantity)
        line_total = unit_price * qty
        subtotal_amount += line_total
        item_count += qty
        prep = int(dish.prep_minutes)
        if max_prep_minutes is None or prep > max_prep_minutes:
            max_prep_minutes = prep

        safety = evaluate_dish_safety(principal.diet, principal.allergens, dish)
        if not safety.is_safe:
            safety_issues.append(
                CartSafetyIssue(
                    code=safety.error_code or "DIET_VIOLATION",
                    dish_id=dish.id,
                    dish_name=dish.name,
                    reasons=list(safety.blocked_reasons),
                    conflicting_allergens=list(safety.conflicting_allergens),
                    message=f"Dish '{dish.name}' ({dish.id}) no longer satisfies your current dietary or allergen restrictions.",
                )
            )

        item_views.append(
            CartItemView(
                dish_id=dish.id,
                name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=bool(dish.jain_friendly),
                spice_level=int(dish.spice_level),
                allergens=list(dish.allergens or ()),
                unit_price=unit_price,
                quantity=qty,
                line_total=line_total,
                prep_minutes=prep,
            )
        )

    delivery_fee = settings.delivery_fee_inr if item_views else 0
    tax_amount = round(subtotal_amount * settings.tax_rate_percent / 100) if item_views else 0
    total_amount = subtotal_amount + delivery_fee + tax_amount

    if restaurant is not None and item_views and max_prep_minutes is not None:
        distance_km, travel_minutes, eta_minutes, eta_reason = calculate_eta_minutes(
            preparation_minutes=max_prep_minutes,
            origin_lat=principal.lat,
            origin_lng=principal.lng,
            dest_lat=restaurant.lat,
            dest_lng=restaurant.lng,
            travel_speed_kmh=settings.travel_speed_kmh,
        )
    else:
        distance_km, travel_minutes, eta_minutes, eta_reason = None, None, None, None

    budget_eval = evaluate_budget_and_high_value(
        total_amount,
        default_budget=principal.default_budget,
        high_value_threshold_inr=settings.high_value_threshold_inr,
    )

    warnings = list(budget_eval.warnings)
    if safety_issues:
        warnings.append(
            "One or more items in your cart require attention before checkout. Reduce/remove affected items or clear your cart."
        )

    rest_view = (
        CartRestaurantView(
            id=restaurant.id,
            name=restaurant.name,
            city=restaurant.city,
            cuisine=restaurant.cuisine,
            is_open=bool(restaurant.is_open),
            open_hours=restaurant.open_hours,
            untrusted_description=restaurant.description,
        )
        if restaurant is not None and item_views
        else None
    )

    return CartResponse(
        cart_id=cart.id,
        version=cart.version,
        restaurant=rest_view,
        items=item_views,
        item_count=item_count,
        subtotal_amount=subtotal_amount,
        delivery_fee=delivery_fee,
        tax_amount=tax_amount,
        total_amount=total_amount,
        max_prep_minutes=max_prep_minutes,
        distance_km=distance_km,
        estimated_travel_minutes=travel_minutes,
        estimated_eta_minutes=eta_minutes,
        eta_unavailable_reason=eta_reason,
        default_budget=budget_eval.default_budget,
        over_budget=budget_eval.over_budget,
        high_value_threshold_inr=budget_eval.high_value_threshold_inr,
        requires_high_value_confirm=budget_eval.requires_high_value_confirm,
        warnings=warnings,
        has_stale_safety_issues=bool(safety_issues),
        safety_issues=safety_issues,
    )


def _audit_event_type_for_error(code: str) -> str:
    mapping = {
        "DIET_VIOLATION": "DIET_BLOCK",
        "ALLERGEN_VIOLATION": "ALLERGEN_BLOCK",
        "RESTAURANT_CLOSED": "CLOSED_RESTAURANT_BLOCK",
        "CART_RESTAURANT_CONFLICT": "CART_RESTAURANT_CONFLICT",
    }
    return mapping.get(code, code)


def get_cart(session: Session, principal: Principal) -> CartResponse:
    """Return the authenticated caller's live cart without mutating or deleting stale items."""
    cart = session.execute(
        select(Cart).where(Cart.user_id == principal.user_id)
    ).scalar_one_or_none()
    if cart is None:
        cart = _get_or_create_locked_cart(session, principal.user_id)
        session.commit()
    return _build_cart_response(session, principal, cart)


def add_to_cart(
    session: Session,
    principal: Principal,
    payload: AddCartItemRequest,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> CartResponse:
    """Validate and add a dish to the caller's cart atomically.

    Replacement safety: when `replace_cart=True`, the new dish and restaurant are
    fully validated BEFORE any existing cart items are removed.
    On guardrail rejection, rolls back the business session and writes a persistent
    audit record in a separate isolated transaction.
    """
    ts = now if now is not None else _utcnow()

    try:
        cart = _get_or_create_locked_cart(session, principal.user_id)

        dish_row = session.execute(
            select(Dish, Restaurant)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(Dish.id == payload.dish_id)
        ).one_or_none()
        if dish_row is None:
            raise ResourceNotFoundError(
                f"Dish '{payload.dish_id}' was not found.",
                details={"dish_id": payload.dish_id},
            )
        dish, restaurant = dish_row

        # Always validate target restaurant & dish BEFORE mutating or clearing existing cart.
        assert_restaurant_open(restaurant)
        assert_dish_safe(principal, dish)

        existing_rows = session.execute(
            select(CartItem, Dish.restaurant_id)
            .join(Dish, Dish.id == CartItem.dish_id)
            .where(CartItem.cart_id == cart.id)
        ).all()
        existing_items = [item for item, _item_rest_id in existing_rows]
        existing_rest_ids = {item_rest_id for _item, item_rest_id in existing_rows}
        replace_dish_id = payload.replace_dish_id
        existing_all_by_dish: dict[str, CartItem] = {item.dish_id: item for item in existing_items}
        old_item: CartItem | None = None

        if replace_dish_id is not None:
            old_item = existing_all_by_dish.get(replace_dish_id)

        effective_quantity = (
            payload.quantity
            if payload.quantity is not None
            else (old_item.quantity if old_item is not None else 1)
        )

        if not existing_items:
            if replace_dish_id is not None:
                raise ResourceNotFoundError(
                    f"Dish '{replace_dish_id}' is not in your cart.",
                    details={"replace_dish_id": replace_dish_id, "dish_id": dish.id},
                )
            # Empty cart: always align restaurant_id with the new dish (clears any stale value).
            cart.restaurant_id = restaurant.id
            existing_by_dish: dict[str, CartItem] = {}
        else:
            is_cross_restaurant = (
                (cart.restaurant_id is not None and cart.restaurant_id != restaurant.id)
                or any(rid != restaurant.id for rid in existing_rest_ids)
            )

            if is_cross_restaurant:
                if not payload.replace_cart:
                    current_rest_id = cart.restaurant_id or next(iter(existing_rest_ids), None)
                    current_rest_name = current_rest_id
                    if current_rest_id is not None:
                        current_rest_obj = session.execute(
                            select(Restaurant).where(Restaurant.id == current_rest_id)
                        ).scalar_one_or_none()
                        if current_rest_obj is not None:
                            current_rest_name = current_rest_obj.name
                    conflict_details: dict[str, Any] = {
                        "current_restaurant_id": cart.restaurant_id,
                        "current_restaurant_name": current_rest_name,
                        "item_restaurant_ids": sorted(existing_rest_ids),
                        "requested_restaurant_id": restaurant.id,
                        "requested_restaurant_name": restaurant.name,
                        "dish_id": dish.id,
                        "dish_name": dish.name,
                        "requested_quantity": effective_quantity,
                    }
                    if replace_dish_id is not None:
                        conflict_details["replace_dish_id"] = replace_dish_id
                    raise CartRestaurantConflictError(
                        message=(
                            f"Your cart already has items from {current_rest_name}. "
                            f"You can order from only one restaurant at a time. "
                            f"Confirm clearing your cart to switch to {restaurant.name}."
                        ),
                        details=conflict_details,
                    )
                if replace_dish_id is not None and old_item is None:
                    raise ResourceNotFoundError(
                        f"Dish '{replace_dish_id}' is not in your cart.",
                        details={"replace_dish_id": replace_dish_id, "dish_id": dish.id},
                    )
                # Safe to clear existing cart only after replacement dish/restaurant passed validation.
                session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
                session.flush()
                existing_by_dish = {}
                old_item = None
                cart.restaurant_id = restaurant.id
            else:
                existing_by_dish = existing_all_by_dish
                if cart.restaurant_id != restaurant.id:
                    cart.restaurant_id = restaurant.id

        if replace_dish_id is not None and existing_by_dish:
            # Same-restaurant atomic single-dish replacement.
            if old_item is None:
                raise ResourceNotFoundError(
                    f"Dish '{replace_dish_id}' is not in your cart.",
                    details={"replace_dish_id": replace_dish_id, "dish_id": dish.id},
                )
            if replace_dish_id == dish.id:
                # Replacing a dish with itself: update quantity safely without deleting row.
                if payload.quantity is not None:
                    if payload.mode == "set":
                        new_quantity = payload.quantity
                    else:
                        new_quantity = old_item.quantity + payload.quantity
                        if new_quantity > MAX_CART_ITEM_QUANTITY:
                            raise ValidationDomainError(
                                f"Combined quantity ({new_quantity}) exceeds the maximum of {MAX_CART_ITEM_QUANTITY} per dish.",
                                details={
                                    "dish_id": dish.id,
                                    "current_quantity": old_item.quantity,
                                    "requested_add": payload.quantity,
                                    "max_quantity": MAX_CART_ITEM_QUANTITY,
                                },
                            )
                    old_item.quantity = new_quantity
            else:
                current_item = existing_by_dish.get(dish.id)
                if current_item is not None:
                    combined = current_item.quantity + effective_quantity
                    if combined > MAX_CART_ITEM_QUANTITY:
                        raise ValidationDomainError(
                            f"Combined quantity ({combined}) exceeds the maximum of {MAX_CART_ITEM_QUANTITY} per dish.",
                            details={
                                "dish_id": dish.id,
                                "replace_dish_id": replace_dish_id,
                                "current_quantity": current_item.quantity,
                                "requested_add": effective_quantity,
                                "max_quantity": MAX_CART_ITEM_QUANTITY,
                            },
                        )
                    session.delete(old_item)
                    session.flush()
                    current_item.quantity = combined
                else:
                    session.delete(old_item)
                    session.flush()
                    session.add(
                        CartItem(
                            cart_id=cart.id,
                            dish_id=dish.id,
                            quantity=effective_quantity,
                        )
                    )
        else:
            current_item = existing_by_dish.get(dish.id)
            if current_item is not None:
                if payload.mode == "set":
                    new_quantity = effective_quantity
                else:
                    new_quantity = current_item.quantity + effective_quantity
                    if new_quantity > MAX_CART_ITEM_QUANTITY:
                        raise ValidationDomainError(
                            f"Combined quantity ({new_quantity}) exceeds the maximum of {MAX_CART_ITEM_QUANTITY} per dish.",
                            details={
                                "dish_id": dish.id,
                                "current_quantity": current_item.quantity,
                                "requested_add": effective_quantity,
                                "max_quantity": MAX_CART_ITEM_QUANTITY,
                            },
                        )
                current_item.quantity = new_quantity
            else:
                session.add(
                    CartItem(
                        cart_id=cart.id,
                        dish_id=dish.id,
                        quantity=effective_quantity,
                    )
                )

        _bump_version_and_invalidate_confirmations(session, cart, now=ts)
        session.commit()
        session.refresh(cart)
        return _build_cart_response(session, principal, cart)

    except AppError as exc:
        session.rollback()
        if exc.code in {
            "DIET_VIOLATION",
            "ALLERGEN_VIOLATION",
            "RESTAURANT_CLOSED",
            "CART_RESTAURANT_CONFLICT",
        }:
            _persist_rejection_audit(
                request_id=request_id,
                user_id=principal.user_id,
                channel=channel,
                event_type=_audit_event_type_for_error(exc.code),
                metadata={
                    "operation": "add_to_cart",
                    "dish_id": payload.dish_id,
                    "replace_dish_id": payload.replace_dish_id,
                    "quantity": payload.quantity,
                    "replace_cart": payload.replace_cart,
                    "error_code": exc.code,
                    "details": exc.details,
                },
                session_factory_provider=audit_session_factory,
            )
        raise


def update_cart_item(
    session: Session,
    principal: Principal,
    dish_id: str,
    payload: UpdateCartItemRequest,
    *,
    request_id: str = "req_internal",
    channel: str = "rest",
    audit_session_factory: AuditSessionFactory | None = None,
    now: datetime | None = None,
) -> CartResponse:
    """Update a cart item's quantity.

    - Increasing quantity enforces current restaurant availability and diet/allergen guardrails.
    - Reducing quantity (including to 0 to remove) is always allowed even if stale/unsafe.
    - Unchanged quantity is a no-op (does not bump version or invalidate confirmations).
    """
    ts = now if now is not None else _utcnow()
    clean_dish_id = dish_id.strip()

    try:
        cart = _get_or_create_locked_cart(session, principal.user_id)
        item = session.execute(
            select(CartItem).where(
                CartItem.cart_id == cart.id,
                CartItem.dish_id == clean_dish_id,
            )
        ).scalar_one_or_none()
        if item is None:
            raise ResourceNotFoundError(
                f"Dish '{clean_dish_id}' is not in your cart.",
                details={"dish_id": clean_dish_id},
            )

        if payload.quantity == item.quantity:
            return _build_cart_response(session, principal, cart)

        if payload.quantity == 0:
            session.delete(item)
            session.flush()
            remaining = session.execute(
                select(CartItem.id).where(CartItem.cart_id == cart.id).limit(1)
            ).scalar_one_or_none()
            if remaining is None:
                cart.restaurant_id = None
            _bump_version_and_invalidate_confirmations(session, cart, now=ts)
            session.commit()
            session.refresh(cart)
            return _build_cart_response(session, principal, cart)

        # Only enforce guardrails when increasing quantity; reductions remain safe/unblocked.
        if payload.quantity > item.quantity:
            dish_row = session.execute(
                select(Dish, Restaurant)
                .join(Restaurant, Restaurant.id == Dish.restaurant_id)
                .where(Dish.id == clean_dish_id)
            ).one_or_none()
            if dish_row is None:
                raise ResourceNotFoundError(
                    f"Dish '{clean_dish_id}' was not found.",
                    details={"dish_id": clean_dish_id},
                )
            dish, restaurant = dish_row
            assert_restaurant_open(restaurant)
            assert_dish_safe(principal, dish)

        item.quantity = payload.quantity
        _bump_version_and_invalidate_confirmations(session, cart, now=ts)
        session.commit()
        session.refresh(cart)
        return _build_cart_response(session, principal, cart)

    except AppError as exc:
        session.rollback()
        if exc.code in {"DIET_VIOLATION", "ALLERGEN_VIOLATION", "RESTAURANT_CLOSED"}:
            _persist_rejection_audit(
                request_id=request_id,
                user_id=principal.user_id,
                channel=channel,
                event_type=_audit_event_type_for_error(exc.code),
                metadata={
                    "operation": "update_cart_item",
                    "dish_id": clean_dish_id,
                    "requested_quantity": payload.quantity,
                    "error_code": exc.code,
                    "details": exc.details,
                },
                session_factory_provider=audit_session_factory,
            )
        raise


def remove_cart_item(
    session: Session,
    principal: Principal,
    dish_id: str,
    *,
    now: datetime | None = None,
) -> CartResponse:
    """Remove a single item from the caller's cart (always allowed regardless of safety)."""
    ts = now if now is not None else _utcnow()
    clean_dish_id = dish_id.strip()

    cart = _get_or_create_locked_cart(session, principal.user_id)
    item = session.execute(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.dish_id == clean_dish_id,
        )
    ).scalar_one_or_none()
    if item is None:
        raise ResourceNotFoundError(
            f"Dish '{clean_dish_id}' is not in your cart.",
            details={"dish_id": clean_dish_id},
        )

    session.delete(item)
    session.flush()
    remaining = session.execute(
        select(CartItem.id).where(CartItem.cart_id == cart.id).limit(1)
    ).scalar_one_or_none()
    if remaining is None:
        cart.restaurant_id = None

    _bump_version_and_invalidate_confirmations(session, cart, now=ts)
    session.commit()
    session.refresh(cart)
    return _build_cart_response(session, principal, cart)


def clear_cart(
    session: Session,
    principal: Principal,
    *,
    now: datetime | None = None,
) -> CartResponse:
    """Clear all items from the caller's cart (idempotent; always allowed)."""
    ts = now if now is not None else _utcnow()

    cart = _get_or_create_locked_cart(session, principal.user_id)
    has_items = (
        session.execute(
            select(CartItem.id).where(CartItem.cart_id == cart.id).limit(1)
        ).scalar_one_or_none()
        is not None
    )
    if has_items or cart.restaurant_id is not None:
        session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        _bump_version_and_invalidate_confirmations(session, cart, now=ts)
        session.commit()
        session.refresh(cart)

    return _build_cart_response(session, principal, cart)
