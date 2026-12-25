from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend.app.core.errors import (
    AuthInvalidError,
    ResetTokenAlreadyUsedError,
    ResetTokenExpiredError,
    ResetTokenInvalidError,
)
from backend.app.core.security import (
    RESET_TOKEN_PREFIX,
    generate_password_reset_token,
    hash_password,
    hash_token,
    verify_password,
)
from backend.app.db import get_db
from backend.app.main import app
from backend.app.models.user import PasswordResetToken, User
from backend.app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    ResetPasswordRequest,
)
from backend.app.services.auth_service import (
    login_user,
    request_password_reset,
    reset_password_with_token,
)


def _make_user(*, email: str = "alice@example.com", password: str = "OldPass!2026") -> User:
    return User(
        id=uuid.uuid4(),
        email=email,
        password_hash=hash_password(password),
        full_name="Alice",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=[],
        default_budget=500,
        profile_version=1,
        is_eval_user=False,
    )


def _scalar_result(value: object) -> MagicMock:
    res = MagicMock()
    res.scalar_one_or_none.return_value = value
    return res


def _update_result(rowcount: int = 1) -> MagicMock:
    res = MagicMock()
    res.rowcount = rowcount
    return res


def test_reset_token_generation_and_hash_only() -> None:
    t1 = generate_password_reset_token()
    t2 = generate_password_reset_token()
    assert t1.startswith(RESET_TOKEN_PREFIX)
    assert len(t1) >= 40
    assert t1 != t2
    digest = hash_token(t1)
    assert len(digest) == 64
    assert digest != t1
    assert digest == hash_token(t1)


def test_request_password_reset_valid_email_stores_hash_and_15min_expiry() -> None:
    user = _make_user()
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    session = MagicMock()
    session.execute.side_effect = [
        _scalar_result(user),   # select User
        _update_result(1),      # invalidate previous unused tokens
    ]

    resp = request_password_reset(
        session,
        ForgotPasswordRequest(email="  Alice@Example.com "),
        now=now,
    )

    assert resp.demo_mode is True
    assert resp.expires_in_minutes == 15
    assert resp.expires_at == now + timedelta(minutes=15)
    assert resp.reset_token is not None
    assert resp.reset_token.startswith("rst_")
    assert resp.reset_link == f"/?reset_token={resp.reset_token}"
    assert "no email" in resp.message.lower()

    added_record = session.add.call_args[0][0]
    assert isinstance(added_record, PasswordResetToken)
    assert added_record.user_id == user.id
    # Plaintext token must NEVER be stored in DB.
    assert added_record.token_hash == hash_token(resp.reset_token)
    assert added_record.token_hash != resp.reset_token
    assert added_record.expires_at == now + timedelta(minutes=15)
    session.commit.assert_called_once()


def test_request_password_reset_unknown_email_creates_no_token() -> None:
    session = MagicMock()
    session.execute.return_value = _scalar_result(None)

    resp = request_password_reset(
        session,
        ForgotPasswordRequest(email="unknown@example.com"),
    )

    assert resp.demo_mode is True
    assert resp.reset_token is None
    assert resp.reset_link is None
    assert resp.expires_at is None
    assert resp.expires_in_minutes == 15
    session.add.assert_not_called()
    session.commit.assert_not_called()


def test_reset_password_invalid_token_rejected() -> None:
    raw = generate_password_reset_token()
    session = MagicMock()
    session.execute.return_value = _scalar_result(None)

    with pytest.raises(ResetTokenInvalidError):
        reset_password_with_token(
            session,
            ResetPasswordRequest(
                token=raw,
                new_password="NewStrongPassword!1",
                confirm_password="NewStrongPassword!1",
            ),
        )


def test_reset_password_invalidated_token_rejected() -> None:
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    raw = generate_password_reset_token()
    record = PasswordResetToken(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        token_hash=hash_token(raw),
        expires_at=now + timedelta(minutes=15),
        invalidated_at=now,
    )
    session = MagicMock()
    session.execute.return_value = _scalar_result(record)

    with pytest.raises(ResetTokenInvalidError):
        reset_password_with_token(
            session,
            ResetPasswordRequest(
                token=raw,
                new_password="NewStrongPassword!1",
                confirm_password="NewStrongPassword!1",
            ),
            now=now + timedelta(minutes=1),
        )


def test_reset_password_expired_token_rejected() -> None:
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    raw = generate_password_reset_token()
    record = PasswordResetToken(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        token_hash=hash_token(raw),
        expires_at=now + timedelta(minutes=15),
    )
    session = MagicMock()
    session.execute.return_value = _scalar_result(record)

    with pytest.raises(ResetTokenExpiredError):
        reset_password_with_token(
            session,
            ResetPasswordRequest(
                token=raw,
                new_password="NewStrongPassword!1",
                confirm_password="NewStrongPassword!1",
            ),
            now=now + timedelta(minutes=15, seconds=1),
        )


def test_reset_password_reused_token_rejected() -> None:
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    raw = generate_password_reset_token()
    record = PasswordResetToken(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        token_hash=hash_token(raw),
        expires_at=now + timedelta(minutes=15),
        used_at=now + timedelta(minutes=1),
    )
    session = MagicMock()
    session.execute.return_value = _scalar_result(record)

    with pytest.raises(ResetTokenAlreadyUsedError):
        reset_password_with_token(
            session,
            ResetPasswordRequest(
                token=raw,
                new_password="NewStrongPassword!1",
                confirm_password="NewStrongPassword!1",
            ),
            now=now + timedelta(minutes=2),
        )


def test_reset_password_concurrent_consume_race_rejected() -> None:
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    user = _make_user()
    raw = generate_password_reset_token()
    record = PasswordResetToken(
        id=uuid.uuid4(),
        user_id=user.id,
        token_hash=hash_token(raw),
        expires_at=now + timedelta(minutes=15),
    )
    session = MagicMock()
    session.execute.side_effect = [
        _scalar_result(record),  # select token
        _scalar_result(user),    # select user
        _update_result(0),       # another transaction already consumed it
    ]

    with pytest.raises(ResetTokenAlreadyUsedError):
        reset_password_with_token(
            session,
            ResetPasswordRequest(
                token=raw,
                new_password="NewStrongPassword!1",
                confirm_password="NewStrongPassword!1",
            ),
            now=now + timedelta(minutes=1),
        )
    session.rollback.assert_called_once()


def test_full_reset_flow_updates_argon2id_new_password_works_old_rejected() -> None:
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    old_pw = "OldPass!2026"
    new_pw = "BrandNewPass!2027"
    user = _make_user(password=old_pw)
    raw = generate_password_reset_token()
    record = PasswordResetToken(
        id=uuid.uuid4(),
        user_id=user.id,
        token_hash=hash_token(raw),
        expires_at=now + timedelta(minutes=15),
    )

    # 1. Reset password
    session_reset = MagicMock()
    session_reset.execute.side_effect = [
        _scalar_result(record),  # select token
        _scalar_result(user),    # select user
        _update_result(1),       # atomic single-use consume
        _update_result(0),       # invalidate other unused tokens
    ]
    res = reset_password_with_token(
        session_reset,
        ResetPasswordRequest(
            token=raw,
            new_password=new_pw,
            confirm_password=new_pw,
        ),
        now=now + timedelta(minutes=5),
    )
    assert res.ok is True
    assert user.password_hash is not None
    assert user.password_hash.startswith("$argon2id$")
    assert new_pw not in user.password_hash
    assert verify_password(user.password_hash, new_pw) is True
    assert verify_password(user.password_hash, old_pw) is False
    session_reset.commit.assert_called_once()

    # 2. Login with NEW password succeeds
    session_login_ok = MagicMock()
    session_login_ok.execute.return_value = _scalar_result(user)
    tok, authed_user = login_user(
        session_login_ok,
        LoginRequest(email=user.email or "", password=new_pw),
        now=now + timedelta(minutes=6),
    )
    assert tok.startswith("twg_")
    assert authed_user.id == user.id

    # 3. Login with OLD password is rejected
    session_login_old = MagicMock()
    session_login_old.execute.return_value = _scalar_result(user)
    with pytest.raises(AuthInvalidError):
        login_user(
            session_login_old,
            LoginRequest(email=user.email or "", password=old_pw),
            now=now + timedelta(minutes=6),
        )


def test_http_endpoints_contracts_and_password_redaction() -> None:
    user = _make_user()
    fake_db = MagicMock()

    def _override_db():
        yield fake_db

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    try:
        # 1. Valid forgot-password returns demo reset link
        fake_db.execute.side_effect = [
            _scalar_result(user),
            _update_result(0),
        ]
        r_forgot = client.post("/api/auth/forgot-password", json={"email": user.email})
        assert r_forgot.status_code == 200
        body = r_forgot.json()
        assert body["demo_mode"] is True
        assert body["reset_token"].startswith("rst_")
        assert body["reset_link"] == f"/?reset_token={body['reset_token']}"
        assert body["expires_in_minutes"] == 15

        # 2. Unknown email returns 200 with no reset link
        fake_db.execute.side_effect = [_scalar_result(None)]
        r_unknown = client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
        assert r_unknown.status_code == 200
        assert r_unknown.json()["reset_token"] is None
        assert r_unknown.json()["reset_link"] is None

        # 3. Mismatched passwords rejected 422 without echoing secrets
        secret_pw = "SuperSecretMismatch99!"
        r_mismatch = client.post(
            "/api/auth/reset-password",
            json={
                "token": body["reset_token"],
                "new_password": secret_pw,
                "confirm_password": "DifferentPassword99!",
            },
        )
        assert r_mismatch.status_code == 422
        assert r_mismatch.json()["error"]["code"] == "VALIDATION_ERROR"
        assert secret_pw not in r_mismatch.text
        assert "DifferentPassword99!" not in r_mismatch.text

        # 4. Short password rejected 422
        r_short = client.post(
            "/api/auth/reset-password",
            json={
                "token": body["reset_token"],
                "new_password": "short",
                "confirm_password": "short",
            },
        )
        assert r_short.status_code == 422

        # 5. Invalid token returns 400 RESET_TOKEN_INVALID
        fake_db.execute.side_effect = [_scalar_result(None)]
        r_invalid = client.post(
            "/api/auth/reset-password",
            json={
                "token": "rst_nonexistent_token_123456",
                "new_password": "ValidPassword!2026",
                "confirm_password": "ValidPassword!2026",
            },
        )
        assert r_invalid.status_code == 400
        assert r_invalid.json()["error"]["code"] == "RESET_TOKEN_INVALID"

        # 6. Expired token returns 410 RESET_TOKEN_EXPIRED
        expired_rec = PasswordResetToken(
            id=uuid.uuid4(),
            user_id=user.id,
            token_hash=hash_token(body["reset_token"]),
            expires_at=datetime.now(UTC) - timedelta(seconds=5),
        )
        fake_db.execute.side_effect = [_scalar_result(expired_rec)]
        r_expired = client.post(
            "/api/auth/reset-password",
            json={
                "token": body["reset_token"],
                "new_password": "ValidPassword!2026",
                "confirm_password": "ValidPassword!2026",
            },
        )
        assert r_expired.status_code == 410
        assert r_expired.json()["error"]["code"] == "RESET_TOKEN_EXPIRED"

        # 7. Reused token returns 409 RESET_TOKEN_ALREADY_USED
        used_rec = PasswordResetToken(
            id=uuid.uuid4(),
            user_id=user.id,
            token_hash=hash_token(body["reset_token"]),
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
            used_at=datetime.now(UTC) - timedelta(seconds=10),
        )
        fake_db.execute.side_effect = [_scalar_result(used_rec)]
        r_reused = client.post(
            "/api/auth/reset-password",
            json={
                "token": body["reset_token"],
                "new_password": "ValidPassword!2026",
                "confirm_password": "ValidPassword!2026",
            },
        )
        assert r_reused.status_code == 409
        assert r_reused.json()["error"]["code"] == "RESET_TOKEN_ALREADY_USED"
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_alembic_migration_0002_chains_onto_0001() -> None:
    import importlib.util
    from pathlib import Path

    path = Path("backend/migrations/versions/0002_password_reset_tokens.py")
    spec = importlib.util.spec_from_file_location("mig_0002", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0002_password_reset_tokens"
    assert mod.down_revision == "0001_initial_schema"
    assert callable(mod.upgrade) and callable(mod.downgrade)
