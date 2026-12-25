from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from backend.app.core.principal import Principal
from backend.app.main import app
from backend.app.models.catalog import Restaurant
from backend.app.models.order import Order, OrderItem
from backend.app.models.payment import DemoPayment
from backend.app.services.order_service import list_user_orders


def _principal(user_id: uuid.UUID | None = None) -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Test User",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=(),
        default_budget=1000,
        profile_version=1,
        is_eval_user=True,
    )


def _mock_order(
    *,
    user_id: uuid.UUID,
    order_number: str,
    status: str,
    restaurant_id: str = "R001",
    placed_at: datetime,
    items: list[tuple[str, str, int, int]] | None = None,
) -> Order:
    order_id = uuid.uuid4()
    item_specs = items or [("D0001", "Masala Dosa", 200, 2)]
    order_items = [
        OrderItem(
            id=uuid.uuid4(),
            order_id=order_id,
            dish_id=dish_id,
            dish_name=dish_name,
            unit_price=unit_price,
            quantity=qty,
            line_total=unit_price * qty,
        )
        for dish_id, dish_name, unit_price, qty in item_specs
    ]
    subtotal = sum(it.line_total for it in order_items)
    order = Order(
        id=order_id,
        order_number=order_number,
        user_id=user_id,
        restaurant_id=restaurant_id,
        confirmation_id=uuid.uuid4(),
        status=status,
        address_source="profile",
        delivery_address="Indiranagar, Bengaluru",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        subtotal_amount=subtotal,
        delivery_fee=40,
        tax_amount=10,
        total_amount=subtotal + 50,
        prep_minutes=15,
        travel_minutes=20,
        eta_minutes=35,
        placed_at=placed_at,
        updated_at=placed_at,
    )
    order.items = order_items
    return order


def _mock_restaurant(rest_id: str, name: str, cuisine: str = "South Indian", city: str = "Bengaluru") -> Restaurant:
    return Restaurant(
        id=rest_id,
        name=name,
        city=city,
        cuisine=cuisine,
        rating=4.5,
        price_band=2,
        lat=12.97,
        lng=77.59,
        is_open=True,
        open_hours="09:00-22:00",
        description="Safe description",
    )


def _scalar_one_result(val: int) -> MagicMock:
    res = MagicMock()
    res.scalar_one.return_value = val
    return res


def _scalars_all_result(rows: list) -> MagicMock:
    res = MagicMock()
    res.scalars.return_value.all.return_value = rows
    return res


def test_list_orders_requires_auth() -> None:
    client = TestClient(app)
    resp = client.get("/api/orders")
    assert resp.status_code == 401


def test_list_orders_rejects_invalid_status_filter() -> None:
    from backend.app.api.deps import get_current_principal

    test_principal = _principal()
    app.dependency_overrides[get_current_principal] = lambda: test_principal
    try:
        client = TestClient(app)
        resp = client.get("/api/orders?status=NOT_A_REAL_STATUS")
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    finally:
        app.dependency_overrides.pop(get_current_principal, None)


def test_list_user_orders_empty_history() -> None:
    session = MagicMock()
    session.execute.return_value = _scalar_one_result(0)

    result = list_user_orders(session, _principal(), status_filter="ALL", page=1, page_size=20)

    assert result.orders == []
    assert result.total == 0
    assert result.page == 1
    assert result.page_size == 20
    assert result.total_pages == 0
    assert result.has_more is False
    assert session.execute.call_count == 1


def test_list_user_orders_returns_enriched_orders_and_pagination() -> None:
    uid = uuid.uuid4()
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    o_new = _mock_order(
        user_id=uid,
        order_number="TWG-20261224-NEW1",
        status="DELIVERED",
        restaurant_id="R001",
        placed_at=now,
        items=[
            ("D0002", "Filter Coffee", 80, 1),
            ("D0001", "Dosa", 200, 2),
        ],
    )
    o_old = _mock_order(
        user_id=uid,
        order_number="TWG-20261224-OLD1",
        status="CANCELLED",
        restaurant_id="R002",
        placed_at=now - timedelta(hours=2),
        items=[("D0010", "Idli", 120, 3)],
    )
    o_old.cancelled_at = now - timedelta(hours=1, minutes=50)
    o_old.cancel_reason = "Changed mind"

    r1 = _mock_restaurant("R001", "MTR Classics", "South Indian", "Bengaluru")
    r2 = _mock_restaurant("R002", "Udupi Kitchen", "Tiffin", "Bengaluru")

    pay_new = DemoPayment(
        id=uuid.uuid4(),
        transaction_ref="DMOPAY-20261225-UPI0001",
        user_id=uid,
        confirmation_id=uuid.uuid4(),
        order_id=o_new.id,
        method="upi",
        provider_label="Demo UPI · demo.user@twiggyupi",
        amount=530,
        currency="INR",
        status="SUCCEEDED",
        high_value_confirmed=False,
        created_at=now,
        completed_at=now,
        updated_at=now,
    )

    session = MagicMock()
    session.execute.side_effect = [
        _scalar_one_result(5),
        _scalars_all_result([o_new, o_old]),
        _scalars_all_result([r1, r2]),
        _scalars_all_result([pay_new]),
    ]

    result = list_user_orders(session, _principal(uid), status_filter=None, page=1, page_size=2)

    assert result.total == 5
    assert result.page == 1
    assert result.page_size == 2
    assert result.total_pages == 3
    assert result.has_more is True
    assert len(result.orders) == 2

    first = result.orders[0]
    assert first.order_number == "TWG-20261224-NEW1"
    assert first.status == "DELIVERED"
    assert first.restaurant_name == "MTR Classics"
    assert first.restaurant_cuisine == "South Indian"
    assert first.restaurant_city == "Bengaluru"
    assert first.item_count == 3
    assert first.subtotal_amount == 480
    assert first.delivery_fee == 40
    assert first.tax_amount == 10
    assert first.total_amount == 530
    assert [it.dish_name for it in first.items] == ["Dosa", "Filter Coffee"]
    assert first.payment is not None
    assert first.payment.method == "upi"
    assert first.payment.status == "SUCCEEDED"
    assert first.payment.transaction_ref == "DMOPAY-20261225-UPI0001"
    assert first.payment.amount == 530

    second = result.orders[1]
    assert second.order_number == "TWG-20261224-OLD1"
    assert second.status == "CANCELLED"
    assert second.restaurant_name == "Udupi Kitchen"
    assert second.cancel_reason == "Changed mind"
    assert second.cancelled_at is not None
    # Legacy order without a payment record returns None honestly.
    assert second.payment is None


def test_list_user_orders_returns_cod_pending_without_tx_ref_and_isolates_user() -> None:
    uid = uuid.uuid4()
    now = datetime(2026, 12, 25, 11, 0, 0, tzinfo=UTC)
    o_cod = _mock_order(
        user_id=uid,
        order_number="TWG-20261225-COD1",
        status="PLACED",
        restaurant_id="R001",
        placed_at=now,
    )
    r1 = _mock_restaurant("R001", "MTR Classics")
    pay_cod = DemoPayment(
        id=uuid.uuid4(),
        transaction_ref="DMOPAY-20261225-COD0001",
        user_id=uid,
        confirmation_id=uuid.uuid4(),
        order_id=o_cod.id,
        method="cod",
        provider_label="Cash on Delivery",
        amount=o_cod.total_amount,
        currency="INR",
        status="PENDING",
        high_value_confirmed=False,
        created_at=now,
        completed_at=None,
        updated_at=now,
    )

    session = MagicMock()
    session.execute.side_effect = [
        _scalar_one_result(1),
        _scalars_all_result([o_cod]),
        _scalars_all_result([r1]),
        _scalars_all_result([pay_cod]),
    ]

    result = list_user_orders(session, _principal(uid))
    assert len(result.orders) == 1
    pay = result.orders[0].payment
    assert pay is not None
    assert pay.method == "cod"
    assert pay.status == "PENDING"
    assert pay.transaction_ref is None
    assert pay.completed_at is None

    # Verify the DemoPayment query strictly filters by user_id
    pay_stmt = session.execute.call_args_list[3][0][0]
    compiled_pay = str(pay_stmt.compile())
    assert "demo_payments.user_id" in compiled_pay
    assert uid in pay_stmt.compile().params.values()


def test_list_user_orders_clamps_page_size_and_handles_out_of_range_page() -> None:
    session = MagicMock()
    session.execute.return_value = _scalar_one_result(2)

    result = list_user_orders(session, _principal(), page=5, page_size=200)

    assert result.orders == []
    assert result.total == 2
    assert result.page == 5
    assert result.page_size == 50
    assert result.total_pages == 1
    assert result.has_more is False


def test_list_user_orders_applies_user_isolation_and_status_filter_in_sql() -> None:
    uid = uuid.uuid4()
    session = MagicMock()
    session.execute.return_value = _scalar_one_result(0)

    list_user_orders(session, _principal(uid), status_filter="CANCELLED", page=1, page_size=10)

    stmt = session.execute.call_args[0][0]
    compiled = str(stmt.compile())
    params = stmt.compile().params
    assert "orders.user_id" in compiled
    assert "orders.status" in compiled
    assert uid in params.values()
    assert "CANCELLED" in params.values()
