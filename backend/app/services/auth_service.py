from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.core.errors import (
    AuthExpiredError,
    AuthInvalidError,
    EmailAlreadyExistsError,
    ResetTokenAlreadyUsedError,
    ResetTokenExpiredError,
    ResetTokenInvalidError,
)
from backend.app.core.geo import get_city_centroid
from backend.app.core.principal import Principal
from backend.app.core.security import (
    generate_bearer_token,
    generate_password_reset_token,
    hash_password,
    hash_token,
    verify_password,
)
from backend.app.models.cart import Cart
from backend.app.models.order import OrderConfirmation
from backend.app.models.user import AuthToken, PasswordResetToken, User
from backend.app.schemas.auth import (
    EvalTokenRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    ResetPasswordRequest,
    ResetPasswordResponse,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def build_principal(user: User, token: AuthToken) -> Principal:
    """Build an immutable authenticated Principal from DB user and token records."""
    return Principal(
        user_id=user.id,
        token_id=token.id,
        token_type=token.token_type,
        email=user.email,
        full_name=user.full_name,
        city=user.city,
        address=user.address,
        lat=float(user.lat),
        lng=float(user.lng),
        diet=user.diet,
        allergens=tuple(user.allergens or ()),
        default_budget=user.default_budget,
        profile_version=user.profile_version,
        is_eval_user=user.is_eval_user,
    )


def _new_token_record(
    *,
    user_id: uuid.UUID,
    token_type: str,
    now: datetime,
) -> tuple[str, AuthToken]:
    settings = get_settings()
    raw_token = generate_bearer_token()
    if token_type == "eval":
        expires_at = now + timedelta(hours=settings.token_ttl_hours_eval)
    else:
        expires_at = now + timedelta(days=settings.token_ttl_days_session)
    token = AuthToken(
        user_id=user_id,
        token_hash=hash_token(raw_token),
        token_type=token_type,
        expires_at=expires_at,
    )
    return raw_token, token


def create_eval_user_and_token(
    session: Session,
    payload: EvalTokenRequest,
    *,
    now: datetime | None = None,
) -> str:
    """Provision a fresh isolated eval user, empty cart, and 24h bearer token atomically."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    lat, lng = get_city_centroid(payload.city)

    user = User(
        email=None,
        password_hash=None,
        full_name="Evaluation User",
        city=payload.city,
        address=f"{payload.city} City Center",
        lat=lat,
        lng=lng,
        diet=payload.diet,
        allergens=list(payload.allergens),
        default_budget=payload.budget,
        profile_version=1,
        is_eval_user=True,
    )
    session.add(user)
    session.flush()

    cart = Cart(user_id=user.id, restaurant_id=None, version=1)
    raw_token, auth_token = _new_token_record(
        user_id=user.id,
        token_type="eval",
        now=ts,
    )
    session.add(cart)
    session.add(auth_token)
    session.commit()
    return raw_token


def register_user(
    session: Session,
    payload: RegisterRequest,
    *,
    now: datetime | None = None,
) -> tuple[str, User]:
    """Register a new persistent user with Argon2id password hash, cart, and session token."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    existing = session.execute(
        select(User.id).where(User.email == payload.email)
    ).scalar_one_or_none()
    if existing is not None:
        raise EmailAlreadyExistsError()

    if payload.lat is not None and payload.lng is not None:
        lat, lng = payload.lat, payload.lng
    else:
        lat, lng = get_city_centroid(payload.city)

    address = payload.address or f"{payload.city} City Center"

    user = User(
        email=payload.email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name,
        city=payload.city,
        address=address,
        lat=lat,
        lng=lng,
        diet=payload.diet,
        allergens=list(payload.allergens),
        default_budget=payload.default_budget,
        profile_version=1,
        is_eval_user=False,
    )
    try:
        session.add(user)
        session.flush()
        session.add(Cart(user_id=user.id, restaurant_id=None, version=1))
        raw_token, auth_token = _new_token_record(
            user_id=user.id,
            token_type="session",
            now=ts,
        )
        session.add(auth_token)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise EmailAlreadyExistsError() from exc

    session.refresh(user)
    return raw_token, user


def login_user(
    session: Session,
    payload: LoginRequest,
    *,
    now: datetime | None = None,
) -> tuple[str, User]:
    """Verify email/password via Argon2id and issue a new 7-day session token."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    user = session.execute(
        select(User).where(User.email == payload.email)
    ).scalar_one_or_none()

    if user is None or not verify_password(user.password_hash, payload.password):
        raise AuthInvalidError("Invalid email or password.")

    raw_token, auth_token = _new_token_record(
        user_id=user.id,
        token_type="session",
        now=ts,
    )
    session.add(auth_token)
    session.commit()
    return raw_token, user


def authenticate_token(
    session: Session,
    raw_token: str,
    *,
    now: datetime | None = None,
) -> Principal:
    """Resolve a raw bearer token to an authenticated Principal.

    Checks existence (by SHA-256 hash), revocation status, and expiration timestamp.
    """
    ts = _ensure_utc(now) if now is not None else _utcnow()
    digest = hash_token(raw_token)
    row = session.execute(
        select(AuthToken, User)
        .join(User, User.id == AuthToken.user_id)
        .where(AuthToken.token_hash == digest)
    ).one_or_none()

    if row is None:
        raise AuthInvalidError("Invalid authentication token.")

    auth_token, user = row
    if auth_token.revoked_at is not None:
        raise AuthInvalidError("Authentication token has been revoked.")

    if _ensure_utc(auth_token.expires_at) <= ts:
        raise AuthExpiredError("Authentication token has expired.")

    return build_principal(user, auth_token)


def revoke_token(
    session: Session,
    *,
    token_id: uuid.UUID,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> None:
    """Revoke the caller's active bearer token."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    session.execute(
        update(AuthToken)
        .where(
            AuthToken.id == token_id,
            AuthToken.user_id == user_id,
            AuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=ts)
    )
    session.commit()


def get_user_profile(session: Session, principal: Principal) -> User:
    """Fetch the authenticated user's profile scoped strictly to principal.user_id."""
    user = session.execute(
        select(User).where(User.id == principal.user_id)
    ).scalar_one_or_none()
    if user is None:
        raise AuthInvalidError("Authenticated user no longer exists.")
    return user


def update_user_profile(
    session: Session,
    principal: Principal,
    payload: ProfileUpdateRequest,
    *,
    now: datetime | None = None,
) -> User:
    """Update the authenticated user's profile immediately.

    If order-affecting fields (diet, allergens, city, address, lat, lng) change,
    increments `profile_version` and invalidates all active unconsumed order
    confirmations belonging to this user in the same transaction.
    """
    ts = _ensure_utc(now) if now is not None else _utcnow()
    user = session.execute(
        select(User).where(User.id == principal.user_id).with_for_update()
    ).scalar_one_or_none()
    if user is None:
        raise AuthInvalidError("Authenticated user no longer exists.")

    fields = payload.model_fields_set
    order_affecting_changed = False

    if "full_name" in fields and payload.full_name is not None:
        user.full_name = payload.full_name

    if "default_budget" in fields:
        user.default_budget = payload.default_budget

    if "diet" in fields and payload.diet is not None and payload.diet != user.diet:
        user.diet = payload.diet
        order_affecting_changed = True

    if "allergens" in fields and payload.allergens is not None:
        if list(payload.allergens) != list(user.allergens or ()):
            user.allergens = list(payload.allergens)
            order_affecting_changed = True

    if "city" in fields and payload.city is not None and payload.city != user.city:
        user.city = payload.city
        order_affecting_changed = True
        if "lat" not in fields and "lng" not in fields:
            lat, lng = get_city_centroid(payload.city)
            user.lat = lat
            user.lng = lng

    if "address" in fields and payload.address is not None and payload.address != user.address:
        user.address = payload.address
        order_affecting_changed = True

    if "lat" in fields and "lng" in fields and payload.lat is not None and payload.lng is not None:
        if float(payload.lat) != float(user.lat) or float(payload.lng) != float(user.lng):
            user.lat = float(payload.lat)
            user.lng = float(payload.lng)
            order_affecting_changed = True

    if order_affecting_changed:
        user.profile_version += 1
        session.execute(
            update(OrderConfirmation)
            .where(
                OrderConfirmation.user_id == user.id,
                OrderConfirmation.consumed_at.is_(None),
                OrderConfirmation.invalidated_at.is_(None),
            )
            .values(
                invalidated_at=ts,
                invalidation_reason="PROFILE_CHANGED",
            )
        )

    session.commit()
    session.refresh(user)
    return user


def request_password_reset(
    session: Session,
    payload: ForgotPasswordRequest,
    *,
    now: datetime | None = None,
) -> ForgotPasswordResponse:
    """Create a 15-minute single-use demo password reset token (SHA-256 hash stored only).

    No email is sent in demo mode. For unknown emails or eval accounts without a
    password, returns a neutral response with no token created.
    """
    settings = get_settings()
    ttl_minutes = settings.password_reset_ttl_minutes
    ts = _ensure_utc(now) if now is not None else _utcnow()

    user = session.execute(
        select(User).where(
            User.email == payload.email,
            User.is_eval_user.is_(False),
            User.password_hash.is_not(None),
        )
    ).scalar_one_or_none()

    if user is None:
        return ForgotPasswordResponse(
            demo_mode=True,
            message=(
                "If an account exists for that email address, a demo reset link "
                "is displayed below. No email was sent."
            ),
            expires_in_minutes=ttl_minutes,
            expires_at=None,
            reset_token=None,
            reset_link=None,
        )

    # Invalidate any prior unused reset links for this user so only the newest works.
    session.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.invalidated_at.is_(None),
        )
        .values(invalidated_at=ts)
    )

    raw_token = generate_password_reset_token()
    expires_at = ts + timedelta(minutes=ttl_minutes)
    reset_record = PasswordResetToken(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        expires_at=expires_at,
    )
    session.add(reset_record)
    session.commit()

    return ForgotPasswordResponse(
        demo_mode=True,
        message=(
            "Demo mode: No email was sent. Use the reset link below within "
            f"{ttl_minutes} minutes to set a new password."
        ),
        expires_in_minutes=ttl_minutes,
        expires_at=expires_at,
        reset_token=raw_token,
        reset_link=f"/?reset_token={raw_token}",
    )


def reset_password_with_token(
    session: Session,
    payload: ResetPasswordRequest,
    *,
    now: datetime | None = None,
) -> ResetPasswordResponse:
    """Atomically verify a single-use reset token and update the user's Argon2id password hash."""
    ts = _ensure_utc(now) if now is not None else _utcnow()
    digest = hash_token(payload.token)

    reset_record = session.execute(
        select(PasswordResetToken)
        .where(PasswordResetToken.token_hash == digest)
        .with_for_update()
    ).scalar_one_or_none()

    if reset_record is None:
        raise ResetTokenInvalidError()

    if reset_record.used_at is not None:
        raise ResetTokenAlreadyUsedError()

    if reset_record.invalidated_at is not None:
        raise ResetTokenInvalidError(
            "This password reset link is no longer valid. Please request a new one."
        )

    if _ensure_utc(reset_record.expires_at) <= ts:
        raise ResetTokenExpiredError()

    user = session.execute(
        select(User).where(User.id == reset_record.user_id).with_for_update()
    ).scalar_one_or_none()
    if user is None or user.is_eval_user:
        raise ResetTokenInvalidError()

    # Atomic single-use consumption prevents concurrent replay races.
    consume_res = session.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.id == reset_record.id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.invalidated_at.is_(None),
        )
        .values(used_at=ts)
    )
    if consume_res.rowcount != 1:
        session.rollback()
        raise ResetTokenAlreadyUsedError()

    # Invalidate any other outstanding reset tokens for this user.
    session.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.id != reset_record.id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.invalidated_at.is_(None),
        )
        .values(invalidated_at=ts)
    )

    user.password_hash = hash_password(payload.new_password)
    session.commit()

    return ResetPasswordResponse(
        ok=True,
        message="Your password has been updated successfully. You can now sign in with your new password.",
    )
