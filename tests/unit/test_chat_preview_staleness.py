from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.app.core.principal import Principal
from backend.app.core.security import hash_token
from backend.app.services.chat_service import build_session_message_responses


def _principal(user_id: uuid.UUID | None = None) -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="user",
        email="u@example.com",
        full_name="Test User",
        city="Bengaluru",
        address="Bengaluru City Center",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=(),
        default_budget=500,
        profile_version=4,
        is_eval_user=False,
    )


class _FakeResult:
    def __init__(self, *, scalars_list=None, scalar_one=None) -> None:
        self._scalars_list = scalars_list if scalars_list is not None else []
        self._scalar_one = scalar_one

    def scalars(self):
        return self

    def all(self):
        return list(self._scalars_list)

    def scalar_one_or_none(self):
        return self._scalar_one

    def scalar_one(self):
        return self._scalar_one


class _FakeSession:
    """Deterministic stub matching the batched queries in build_session_message_responses."""

    def __init__(
        self,
        *,
        confirmations: list[object],
        profile_version: int = 4,
        cart_version: int = 10,
        cart_item_count: int = 2,
        has_cart: bool = True,
    ) -> None:
        self._confirmations = confirmations
        self._profile_version = profile_version
        self._cart = SimpleNamespace(id=uuid.uuid4(), version=cart_version) if has_cart else None
        self._cart_item_count = cart_item_count
        self.calls = 0

    def execute(self, _stmt):
        self.calls += 1
        if self.calls == 1:
            return _FakeResult(scalars_list=self._confirmations)
        if self.calls == 2:
            return _FakeResult(scalar_one=self._profile_version)
        if self.calls == 3:
            return _FakeResult(scalar_one=self._cart)
        return _FakeResult(scalar_one=self._cart_item_count)


def _make_conf(
    *,
    raw_cid: str,
    user_id: uuid.UUID,
    now: datetime,
    cart_version: int = 10,
    profile_version: int = 4,
    expires_delta: timedelta = timedelta(minutes=5),
    consumed_at: datetime | None = None,
    invalidated_at: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        confirmation_hash=hash_token(raw_cid),
        user_id=user_id,
        cart_version=cart_version,
        profile_version=profile_version,
        expires_at=now + expires_delta,
        consumed_at=consumed_at,
        invalidated_at=invalidated_at,
    )


def _make_msg(
    *,
    content: str,
    ui_payload: dict | None,
    now: datetime,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        role="assistant",
        content=content,
        tool_calls=None,
        ui_payload=ui_payload,
        latency_ms=100,
        token_usage=None,
        created_at=now,
    )


def test_active_preview_and_legacy_reconfirm_are_enriched_without_mutating_orm() -> None:
    now = datetime(2026, 12, 23, 15, 0, 0, tzinfo=UTC)
    p = _principal()
    cid = "cfm_active_preview_token_123"
    conf = _make_conf(raw_cid=cid, user_id=p.user_id, now=now, cart_version=10, profile_version=4)

    preview_payload = {
        "type": "order_preview",
        "data": {
            "confirmation_id": cid,
            "cart_version": 10,
            "profile_version": 4,
            "expires_at": (now + timedelta(minutes=5)).isoformat(),
            "total_amount": 2058,
        },
    }
    # Legacy reconfirm_required message missing cart_version, profile_version, expires_at.
    rc_payload = {
        "type": "reconfirm_required",
        "data": {
            "confirmation_id": cid,
            "total_amount": 2058,
            "threshold": 2000,
            "message": "Second confirmation required.",
        },
    }
    msgs = [
        _make_msg(content="Preview ready", ui_payload=preview_payload, now=now),
        _make_msg(content="Second confirmation required.", ui_payload=rc_payload, now=now),
    ]
    fake_db = _FakeSession(confirmations=[conf], profile_version=4, cart_version=10, cart_item_count=2)

    resp = build_session_message_responses(fake_db, p, msgs, now=now)  # type: ignore[arg-type]
    assert len(resp) == 2
    assert resp[0].content == "Preview ready"
    assert resp[0].ui_payload is not None
    assert resp[0].ui_payload["data"]["stale"] is False
    assert resp[0].ui_payload["data"]["confirmation_id"] == cid

    rc_data = resp[1].ui_payload["data"]  # type: ignore[index]
    assert rc_data["stale"] is False
    assert rc_data["confirmation_id"] == cid
    assert rc_data["cart_version"] == 10
    assert rc_data["profile_version"] == 4
    assert rc_data["expires_at"] == (now + timedelta(minutes=5)).isoformat()
    # Original ORM payload must not be mutated.
    assert "stale" not in rc_payload["data"]
    assert "cart_version" not in rc_payload["data"]


@pytest.mark.parametrize(
    "case_name,conf_kwargs,session_kwargs,expected_reason",
    [
        (
            "consumed",
            {"consumed_at": datetime(2026, 12, 23, 14, 59, 0, tzinfo=UTC)},
            {},
            "CONSUMED",
        ),
        (
            "invalidated",
            {"invalidated_at": datetime(2026, 12, 23, 14, 59, 0, tzinfo=UTC)},
            {},
            "INVALIDATED",
        ),
        (
            "expired",
            {"expires_delta": timedelta(seconds=-1)},
            {},
            "EXPIRED",
        ),
        (
            "cart_empty",
            {},
            {"cart_item_count": 0},
            "CART_EMPTY",
        ),
        (
            "no_cart",
            {},
            {"has_cart": False},
            "CART_EMPTY",
        ),
        (
            "cart_version_mismatch",
            {"cart_version": 9},
            {"cart_version": 11},
            "CART_VERSION_MISMATCH",
        ),
        (
            "profile_version_mismatch",
            {"profile_version": 3},
            {"profile_version": 4},
            "PROFILE_VERSION_MISMATCH",
        ),
    ],
)
def test_stale_preview_and_reconfirm_strip_confirmation_id_and_preserve_history(
    case_name: str,
    conf_kwargs: dict,
    session_kwargs: dict,
    expected_reason: str,
) -> None:
    now = datetime(2026, 12, 23, 15, 0, 0, tzinfo=UTC)
    p = _principal()
    cid = f"cfm_{case_name}_123456"
    conf = _make_conf(raw_cid=cid, user_id=p.user_id, now=now, **conf_kwargs)

    raw_preview = {
        "type": "order_preview",
        "data": {
            "confirmation_id": cid,
            "cart_version": conf.cart_version,
            "profile_version": conf.profile_version,
            "expires_at": conf.expires_at.isoformat(),
            "total_amount": 2058,
        },
    }
    raw_rc = {
        "type": "reconfirm_required",
        "data": {
            "confirmation_id": cid,
            "total_amount": 2058,
            "threshold": 2000,
            "message": "Second confirmation required.",
        },
    }
    msgs = [
        _make_msg(content="Historical preview text", ui_payload=raw_preview, now=now),
        _make_msg(content="Historical reconfirm text", ui_payload=raw_rc, now=now),
    ]
    fake_db = _FakeSession(confirmations=[conf], **session_kwargs)

    resp = build_session_message_responses(fake_db, p, msgs, now=now)  # type: ignore[arg-type]
    for msg_resp, expected_text in zip(resp, ("Historical preview text", "Historical reconfirm text")):
        assert msg_resp.content == expected_text
        assert msg_resp.ui_payload is not None
        data = msg_resp.ui_payload["data"]
        assert data["stale"] is True
        assert data["stale_reason"] == expected_reason
        assert "confirmation_id" not in data

    # Original ORM dicts untouched.
    assert raw_preview["data"]["confirmation_id"] == cid
    assert raw_rc["data"]["confirmation_id"] == cid


def test_missing_or_cross_user_confirmation_and_malformed_payload_fail_closed() -> None:
    now = datetime(2026, 12, 23, 15, 0, 0, tzinfo=UTC)
    p = _principal()
    msgs = [
        _make_msg(
            content="Orphaned legacy reconfirm",
            ui_payload={
                "type": "reconfirm_required",
                "data": {"confirmation_id": "cfm_other_user_or_deleted", "total_amount": 2046, "threshold": 2000},
            },
            now=now,
        ),
        _make_msg(
            content="Malformed preview",
            ui_payload={"type": "order_preview", "data": "not-a-dict"},
            now=now,
        ),
        _make_msg(content="Normal text message", ui_payload=None, now=now),
    ]
    fake_db = _FakeSession(confirmations=[], cart_version=11, cart_item_count=0)

    resp = build_session_message_responses(fake_db, p, msgs, now=now)  # type: ignore[arg-type]
    assert resp[0].content == "Orphaned legacy reconfirm"
    assert resp[0].ui_payload["data"]["stale"] is True  # type: ignore[index]
    assert resp[0].ui_payload["data"]["stale_reason"] == "NOT_FOUND"  # type: ignore[index]
    assert "confirmation_id" not in resp[0].ui_payload["data"]  # type: ignore[index]

    assert resp[1].ui_payload["data"] == {"stale": True, "stale_reason": "MALFORMED"}  # type: ignore[index]
    assert resp[2].content == "Normal text message"
    assert resp[2].ui_payload is None
