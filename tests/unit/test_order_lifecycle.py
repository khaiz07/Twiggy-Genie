from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from backend.app.mcp_server.schemas import (
    AddToCartInput,
    CancelOrderInput,
    GetMenuInput,
    PlaceOrderInput,
    PreviewOrderInput,
    SearchRestaurantsInput,
    TrackOrderInput,
    ViewCartInput,
)
from backend.app.mcp_server.server import build_mcp_server
from backend.app.mcp_server.tools import MANDATORY_TOOL_NAMES, sanitize_validation_error
from backend.app.models.order import Order
from backend.app.services.order_service import sync_order_status


def _make_order(*, status: str = "PLACED", placed_at: datetime, prep: int = 15, travel: int = 20) -> Order:
    return Order(
        id=uuid.uuid4(),
        order_number="TWG-20261223-TEST",
        user_id=uuid.uuid4(),
        restaurant_id="R001",
        confirmation_id=uuid.uuid4(),
        status=status,
        address_source="profile",
        delivery_address="Bengaluru City Center",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        subtotal_amount=343,
        delivery_fee=0,
        tax_amount=0,
        total_amount=343,
        prep_minutes=prep,
        travel_minutes=travel,
        eta_minutes=prep + travel,
        placed_at=placed_at,
        updated_at=placed_at,
    )


@pytest.mark.parametrize(
    ("elapsed_s", "expected_status", "expected_event_count"),
    [
        (0, "PLACED", 0),
        (9, "PLACED", 0),
        (10, "ACCEPTED", 1),
        (29, "ACCEPTED", 1),
        (30, "PREPARING", 2),
        (59, "PREPARING", 2),
        (60, "OUT_FOR_DELIVERY", 3),
        (119, "OUT_FOR_DELIVERY", 3),
        (120, "DELIVERED", 4),
        (600, "DELIVERED", 4),
    ],
)
def test_demo_mode_exact_boundaries(
    elapsed_s: int,
    expected_status: str,
    expected_event_count: int,
) -> None:
    placed = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
    now = placed + timedelta(seconds=elapsed_s)
    order = _make_order(status="PLACED", placed_at=placed)
    session = MagicMock()

    events = sync_order_status(session, order, now=now, simulation_mode="demo")

    assert order.status == expected_status
    assert len(events) == expected_event_count
    assert session.add.call_count == expected_event_count
    for ev in events:
        assert ev.source == "system_clock"
        assert ev.order_id == order.id


def test_demo_mode_skipped_events_ordered_with_exact_timestamps() -> None:
    placed = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
    order = _make_order(status="PLACED", placed_at=placed)
    session = MagicMock()

    events = sync_order_status(
        session, order, now=placed + timedelta(seconds=150), simulation_mode="demo"
    )

    assert [(e.from_status, e.to_status) for e in events] == [
        ("PLACED", "ACCEPTED"),
        ("ACCEPTED", "PREPARING"),
        ("PREPARING", "OUT_FOR_DELIVERY"),
        ("OUT_FOR_DELIVERY", "DELIVERED"),
    ]
    assert [e.occurred_at for e in events] == [
        placed + timedelta(seconds=10),
        placed + timedelta(seconds=30),
        placed + timedelta(seconds=60),
        placed + timedelta(seconds=120),
    ]
    assert order.status == "DELIVERED"


def test_realistic_mode_transitions() -> None:
    placed = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
    # prep=15m (900s), travel=20m (1200s) -> OUT_FOR_DELIVERY at 900s, DELIVERED at 2100s
    for elapsed_s, expected in [
        (0, "PLACED"),
        (59, "PLACED"),
        (60, "ACCEPTED"),
        (119, "ACCEPTED"),
        (120, "PREPARING"),
        (899, "PREPARING"),
        (900, "OUT_FOR_DELIVERY"),
        (2099, "OUT_FOR_DELIVERY"),
        (2100, "DELIVERED"),
    ]:
        order = _make_order(status="PLACED", placed_at=placed, prep=15, travel=20)
        sync_order_status(
            session=MagicMock(),
            order=order,
            now=placed + timedelta(seconds=elapsed_s),
            simulation_mode="realistic",
        )
        assert order.status == expected, f"elapsed={elapsed_s} expected={expected} got={order.status}"


@pytest.mark.parametrize("terminal_status", ["DELIVERED", "CANCELLED"])
def test_terminal_states_never_regress(terminal_status: str) -> None:
    placed = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
    order = _make_order(status=terminal_status, placed_at=placed)
    session = MagicMock()

    events = sync_order_status(
        session, order, now=placed + timedelta(hours=5), simulation_mode="demo"
    )
    assert events == []
    assert order.status == terminal_status
    session.add.assert_not_called()

    # Even if `now` is earlier than `placed_at`, terminal state must never regress
    events_past = sync_order_status(
        session, order, now=placed - timedelta(minutes=5), simulation_mode="demo"
    )
    assert events_past == []
    assert order.status == terminal_status


def test_mcp_input_schemas_reject_extra_and_security_fields() -> None:
    fake_uid = str(uuid.uuid4())

    # Valid minimal inputs
    assert SearchRestaurantsInput().page == 1
    assert GetMenuInput(restaurant_id="  R001 ").restaurant_id == "R001"
    assert AddToCartInput(dish_id="D0001", quantity=2).quantity == 2
    assert ViewCartInput() is not None
    assert PreviewOrderInput().delivery_address is None
    assert PlaceOrderInput(confirmation_id="cfm_abc123").high_value_confirmed is False
    assert TrackOrderInput(order_id="  TWG-20261223-ABCD  ").order_id == "TWG-20261223-ABCD"
    assert CancelOrderInput(order_id="TWG-1", reason="  changed mind  ").reason == "changed mind"
    assert CancelOrderInput(order_id="TWG-1", reason="   ").reason is None

    # Every tool schema must forbid client-controlled user_id
    for model_cls, base_kwargs in [
        (SearchRestaurantsInput, {}),
        (GetMenuInput, {"restaurant_id": "R001"}),
        (AddToCartInput, {"dish_id": "D0001"}),
        (ViewCartInput, {}),
        (PreviewOrderInput, {}),
        (PlaceOrderInput, {"confirmation_id": "cfm_abc123"}),
        (TrackOrderInput, {"order_id": "TWG-1"}),
        (CancelOrderInput, {"order_id": "TWG-1"}),
    ]:
        with pytest.raises(ValidationError):
            model_cls.model_validate({**base_kwargs, "user_id": fake_uid})

    # PreviewOrder must forbid address_source & total_amount
    with pytest.raises(ValidationError):
        PreviewOrderInput.model_validate({"address_source": "user_explicit"})
    with pytest.raises(ValidationError):
        PreviewOrderInput.model_validate({"total_amount": 1})

    # PlaceOrder must reject invalid confirmation prefix and non-bool ack
    for bad_cid in ("", "   ", "twg_123456", "cfm_"):
        with pytest.raises(ValidationError):
            PlaceOrderInput.model_validate({"confirmation_id": bad_cid})
    with pytest.raises(ValidationError):
        PlaceOrderInput.model_validate({"confirmation_id": "cfm_abc", "high_value_confirmed": "true"})

    # SearchRestaurants strict types
    with pytest.raises(ValidationError):
        SearchRestaurantsInput.model_validate({"min_rating": float("nan")})
    with pytest.raises(ValidationError):
        SearchRestaurantsInput.model_validate({"max_price": True})
    with pytest.raises(ValidationError):
        SearchRestaurantsInput.model_validate({"veg_only": "true"})

    # Oversized reason & blank order_id
    with pytest.raises(ValidationError):
        CancelOrderInput.model_validate({"order_id": "TWG-1", "reason": "x" * 301})
    with pytest.raises(ValidationError):
        TrackOrderInput.model_validate({"order_id": "   "})


def test_sanitize_validation_error_does_not_echo_secrets() -> None:
    secret_token = "twg_SUPER_SECRET_VALUE_1234567890"
    with pytest.raises(ValidationError) as exc_info:
        PlaceOrderInput.model_validate({"confirmation_id": secret_token})
    sanitized = sanitize_validation_error(exc_info.value, "req_test123")
    assert sanitized["code"] == "VALIDATION_ERROR"
    assert sanitized["request_id"] == "req_test123"
    assert secret_token not in str(sanitized)


def test_mcp_server_registers_exact_eight_tools_and_dns_protection() -> None:
    mcp, _asgi = build_mcp_server(allowed_hosts=["127.0.0.1:*", "example.vercel.app"])
    assert mcp.settings.stateless_http is True
    assert mcp.settings.json_response is True
    assert mcp.settings.streamable_http_path == "/"
    assert mcp.settings.transport_security is not None
    assert mcp.settings.transport_security.enable_dns_rebinding_protection is True
    assert "example.vercel.app" in mcp.settings.transport_security.allowed_hosts

    registered = tuple(mcp._tool_manager._tools.keys())
    assert len(registered) == 8
    assert set(registered) == set(MANDATORY_TOOL_NAMES)
    for name in MANDATORY_TOOL_NAMES:
        tool = mcp._tool_manager.get_tool(name)
        assert tool is not None
        assert tool.parameters.get("additionalProperties") is False
        props = set((tool.parameters.get("properties") or {}).keys())
        assert "user_id" not in props
        assert "address_source" not in props


def test_mcp_lifespan_supports_sequential_and_overlapping_testclients() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from fastapi.testclient import TestClient

    from backend.app.main import create_app

    test_app = create_app(mcp_allowed_hosts=["127.0.0.1:*", "testserver"])

    # Sequential enter/exit restarts cleanly without RuntimeError
    with TestClient(test_app) as c1:
        assert c1.get("/openapi.json").status_code == 200
    with TestClient(test_app) as c2:
        assert c2.get("/openapi.json").status_code == 200

    # Concurrent overlapping TestClient lifespans succeed without RuntimeError
    def _enter_and_ping(_i: int) -> int:
        with TestClient(test_app) as client:
            return client.get("/openapi.json").status_code

    with ThreadPoolExecutor(max_workers=3) as pool:
        statuses = list(pool.map(_enter_and_ping, [0, 1, 2]))
    assert statuses == [200, 200, 200]
