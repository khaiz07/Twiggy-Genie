from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from backend.app.schemas.order import OrderPreviewRequest, PlaceOrderRequest
from backend.app.services.guardrail_service import evaluate_budget_and_high_value
from backend.app.services.order_service import (
    CONFIRMATION_PREFIX,
    build_canonical_snapshot,
    generate_confirmation_id,
    generate_order_number,
)


def test_order_preview_request_validation() -> None:
    empty = OrderPreviewRequest()
    assert empty.delivery_address is None
    assert empty.delivery_lat is None and empty.delivery_lng is None
    assert OrderPreviewRequest(delivery_address=None).delivery_address is None

    explicit = OrderPreviewRequest(
        delivery_address="  MG Road, Bengaluru  ",
        delivery_lat=12.975,
        delivery_lng=77.605,
    )
    assert explicit.delivery_address == "MG Road, Bengaluru"

    # Empty and whitespace-only delivery_address explicitly rejected
    for bad_addr in ("", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            OrderPreviewRequest(delivery_address=bad_addr)

    # Partial or null coord pairs rejected
    for bad in (
        {"delivery_lat": 12.97},
        {"delivery_lng": 77.59},
        {"delivery_lat": None, "delivery_lng": None},
        {"delivery_lat": 95.0, "delivery_lng": 77.59},
        {"delivery_lat": float("nan"), "delivery_lng": 77.59},
    ):
        with pytest.raises(ValidationError):
            OrderPreviewRequest(**bad)  # type: ignore[arg-type]

    # Client-controlled security fields forbidden
    for forbidden in (
        {"address_source": "user_explicit"},
        {"user_id": "00000000-0000-0000-0000-000000000000"},
        {"total_amount": 1},
        {"cart_version": 1},
        {"profile_version": 1},
    ):
        with pytest.raises(ValidationError):
            OrderPreviewRequest(**forbidden)  # type: ignore[arg-type]


def test_place_order_request_validation() -> None:
    req = PlaceOrderRequest(confirmation_id="  cfm_abc123  ")
    assert req.confirmation_id == "cfm_abc123"
    assert req.high_value_confirmed is False

    for bad_cid in ("", "   ", None, 123, "abc_123", "twg_123456", "cfm_"):
        with pytest.raises(ValidationError):
            PlaceOrderRequest(confirmation_id=bad_cid)  # type: ignore[arg-type]

    for bad_hv in ("true", 1, None):
        with pytest.raises(ValidationError):
            PlaceOrderRequest(confirmation_id="cfm_abc", high_value_confirmed=bad_hv)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        PlaceOrderRequest(confirmation_id="cfm_abc", total_amount=1)  # type: ignore[call-arg]


def test_confirmation_id_and_order_number_generation() -> None:
    c1 = generate_confirmation_id()
    c2 = generate_confirmation_id()
    assert c1.startswith(CONFIRMATION_PREFIX)
    assert len(c1) >= 40
    assert c1 != c2

    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    on1 = generate_order_number(now)
    on2 = generate_order_number(now)
    assert on1.startswith("TWG-20261222-")
    assert on1 != on2


def test_canonical_snapshot_determinism_and_tamper_sensitivity() -> None:
    items_a = [
        {"dish_id": "D0004", "dish_name": "Rava Upma", "unit_price": 286, "quantity": 1, "line_total": 286, "prep_minutes": 18},
        {"dish_id": "D0001", "dish_name": "Mysore Masala Dosa", "unit_price": 343, "quantity": 2, "line_total": 686, "prep_minutes": 10},
    ]
    items_b = list(reversed(items_a))

    base_kwargs = dict(
        restaurant_id="R001",
        address_source="profile",
        delivery_address="Bengaluru City Center",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        subtotal_amount=972,
        delivery_fee=0,
        tax_amount=0,
        total_amount=972,
        eta_minutes=39,
    )
    sa, _da, ha = build_canonical_snapshot(items=items_a, **base_kwargs)
    sb, _db, hb = build_canonical_snapshot(items=items_b, **base_kwargs)

    # Order-independent sorting guarantees identical snapshot and SHA-256 hash
    assert sa == sb
    assert [i["dish_id"] for i in sa] == ["D0001", "D0004"]
    assert ha == hb
    assert len(ha) == 64

    # Any single-field mutation changes hash
    _, _, h_addr = build_canonical_snapshot(items=items_a, **{**base_kwargs, "delivery_address": "221B Baker Street"})
    _, _, h_src = build_canonical_snapshot(items=items_a, **{**base_kwargs, "address_source": "user_explicit"})
    _, _, h_total = build_canonical_snapshot(items=items_a, **{**base_kwargs, "total_amount": 973})
    _, _, h_eta = build_canonical_snapshot(items=items_a, **{**base_kwargs, "eta_minutes": 40})
    assert len({ha, h_addr, h_src, h_total, h_eta}) == 5


def test_exact_2000_vs_2001_high_value_boundary() -> None:
    assert evaluate_budget_and_high_value(2000).requires_high_value_confirm is False
    assert evaluate_budget_and_high_value(2001).requires_high_value_confirm is True
