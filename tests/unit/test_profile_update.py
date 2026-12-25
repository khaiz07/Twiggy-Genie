from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend.app.api.deps import get_current_principal
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.main import app
from backend.app.models.user import User
from backend.app.schemas.auth import ProfileUpdateRequest
from backend.app.services.auth_service import get_user_profile, update_user_profile


def _principal(user_id: uuid.UUID | None = None, *, email: str | None = "alice@example.com") -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="session",
        email=email,
        full_name="Alice Rao",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=(),
        default_budget=500,
        profile_version=1,
        is_eval_user=False,
    )


def _user(user_id: uuid.UUID, *, email: str | None = "alice@example.com", full_name: str = "Alice Rao") -> User:
    now = datetime.now(UTC)
    return User(
        id=user_id,
        email=email,
        password_hash="$argon2id$dummy",
        full_name=full_name,
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=[],
        default_budget=500,
        profile_version=1,
        is_eval_user=False,
        created_at=now,
        updated_at=now,
    )


def _scalar_none(val: object) -> MagicMock:
    res = MagicMock()
    res.scalar_one_or_none.return_value = val
    return res


def test_update_full_name_persists_without_bumping_profile_version() -> None:
    uid = uuid.uuid4()
    user = _user(uid, full_name="Old Name")
    session = MagicMock()
    session.execute.return_value = _scalar_none(user)

    updated = update_user_profile(
        session,
        _principal(uid),
        ProfileUpdateRequest(full_name="  Alice Sharma  "),
    )

    assert updated.full_name == "Alice Sharma"
    assert updated.email == "alice@example.com"
    assert updated.profile_version == 1
    session.commit.assert_called_once()
    # Should NOT invalidate order confirmations when only full_name changed.
    assert session.execute.call_count == 1


def test_update_order_affecting_field_still_bumps_version_and_invalidates_confirmations() -> None:
    uid = uuid.uuid4()
    user = _user(uid)
    session = MagicMock()
    session.execute.side_effect = [_scalar_none(user), MagicMock()]

    updated = update_user_profile(
        session,
        _principal(uid),
        ProfileUpdateRequest(full_name="Alice Sharma", diet="jain"),
    )

    assert updated.full_name == "Alice Sharma"
    assert updated.diet == "jain"
    assert updated.profile_version == 2
    # Select user + UPDATE order_confirmations
    assert session.execute.call_count == 2
    session.commit.assert_called_once()


def test_profile_email_cannot_be_changed_and_blank_name_rejected() -> None:
    p = _principal()
    user = _user(p.user_id)
    fake_db = MagicMock()
    fake_db.execute.return_value = _scalar_none(user)

    app.dependency_overrides[get_current_principal] = lambda: p
    app.dependency_overrides[get_db] = lambda: fake_db
    client = TestClient(app)
    try:
        # Attempting to modify email must be rejected (422 VALIDATION_ERROR)
        r_email = client.patch("/api/profile", json={"email": "attacker@example.com"})
        assert r_email.status_code == 422
        assert r_email.json()["error"]["code"] == "VALIDATION_ERROR"
        assert user.email == "alice@example.com"

        # Blank full_name rejected
        r_blank = client.patch("/api/profile", json={"full_name": "   "})
        assert r_blank.status_code == 422

        # GET /api/profile returns saved full_name and read-only email
        r_get = client.get("/api/profile")
        assert r_get.status_code == 200
        body = r_get.json()
        assert body["full_name"] == "Alice Rao"
        assert body["email"] == "alice@example.com"
    finally:
        app.dependency_overrides.pop(get_current_principal, None)
        app.dependency_overrides.pop(get_db, None)


def test_get_user_profile_returns_none_email_for_eval_user() -> None:
    uid = uuid.uuid4()
    user = _user(uid, email=None, full_name="Evaluation User")
    session = MagicMock()
    session.execute.return_value = _scalar_none(user)

    fetched = get_user_profile(session, _principal(uid, email=None))
    assert fetched.full_name == "Evaluation User"
    assert fetched.email is None
