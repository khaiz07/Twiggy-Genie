from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.api.deps import get_current_principal
from backend.app.core.errors import (
    ConfirmationExpiredError,
    ConfirmationInvalidError,
    ConfirmationStaleError,
    HighValueReconfirmRequiredError,
    PaymentAlreadyProcessedError,
    PaymentOrderFailedError,
    ResourceNotFoundError,
    RestaurantClosedError,
)
from backend.app.core.principal import Principal
from backend.app.core.security import hash_token
from backend.app.db import get_db
from backend.app.main import app
from backend.app.models.cart import Cart
from backend.app.models.catalog import Restaurant
from backend.app.models.order import Order, OrderConfirmation, OrderItem
from backend.app.models.payment import DemoPayment
from backend.app.models.user import User
from backend.app.schemas.order import OrderItemResponse, OrderResponse
from backend.app.schemas.payment import (
    ConfirmDemoPaymentRequest,
    InitiateDemoPaymentRequest,
)
from backend.app.services import payment_service
from backend.app.services.order_service import list_user_orders


def _principal(user_id: uuid.UUID | None = None) -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="session",
        email="buyer@example.com",
        full_name="Buyer",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=(),
        default_budget=1000,
        profile_version=1,
        is_eval_user=False,
    )


def _user(user_id: uuid.UUID, *, profile_version: int = 1) -> User:
    return User(
        id=user_id,
        email="buyer@example.com",
        password_hash="$argon2id$dummy",
        full_name="Buyer",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=[],
        default_budget=1000,
        profile_version=profile_version,
        is_eval_user=False,
    )


def _cart(user_id: uuid.UUID, *, version: int = 1) -> Cart:
    return Cart(id=uuid.uuid4(), user_id=user_id, restaurant_id="R001", version=version)


def _confirmation(
    user_id: uuid.UUID,
    raw_cid: str,
    *,
    total: int = 686,
    cart_version: int = 1,
    profile_version: int = 1,
    expires_at: datetime | None = None,
    consumed_at: datetime | None = None,
    invalidated_at: datetime | None = None,
    requires_hv: bool = False,
) -> OrderConfirmation:
    now = datetime.now(UTC)
    return OrderConfirmation(
        id=uuid.uuid4(),
        confirmation_hash=hash_token(raw_cid),
        user_id=user_id,
        restaurant_id="R001",
        cart_version=cart_version,
        profile_version=profile_version,
        snapshot_hash="a" * 64,
        address_source="profile",
        delivery_address="Indiranagar, Bengaluru",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        subtotal_amount=total,
        delivery_fee=0,
        tax_amount=0,
        total_amount=total,
        eta_minutes=25,
        items_snapshot=[],
        requires_high_value_confirm=requires_hv,
        expires_at=expires_at or (now + timedelta(minutes=5)),
        consumed_at=consumed_at,
        invalidated_at=invalidated_at,
        created_at=now,
    )


def _payment(
    user_id: uuid.UUID,
    conf_id: uuid.UUID,
    *,
    amount: int = 686,
    status: str = "PENDING",
    order_id: uuid.UUID | None = None,
) -> DemoPayment:
    now = datetime.now(UTC)
    return DemoPayment(
        id=uuid.uuid4(),
        transaction_ref="DMOPAY-20261225-ABCD1234",
        user_id=user_id,
        confirmation_id=conf_id,
        order_id=order_id,
        method="upi",
        provider_label="Demo UPI · demo.user@twiggyupi",
        amount=amount,
        currency="INR",
        status=status,
        high_value_confirmed=False,
        created_at=now,
        completed_at=(now if status != "PENDING" else None),
        updated_at=now,
    )


def _order_response(order_id: uuid.UUID, total: int = 686) -> OrderResponse:
    now = datetime.now(UTC)
    return OrderResponse(
        id=order_id,
        order_number="TWG-20261225-TEST",
        status="PLACED",
        restaurant_id="R001",
        restaurant_name="MTR Classics",
        address_source="profile",
        delivery_address="Indiranagar, Bengaluru",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        items=[
            OrderItemResponse(
                dish_id="D0001",
                dish_name="Masala Dosa",
                unit_price=343,
                quantity=2,
                line_total=total,
            )
        ],
        subtotal_amount=total,
        delivery_fee=0,
        tax_amount=0,
        total_amount=total,
        prep_minutes=10,
        travel_minutes=15,
        eta_minutes=25,
        placed_at=now,
    )


def _scalar_none(val: object) -> MagicMock:
    res = MagicMock()
    res.scalar_one_or_none.return_value = val
    return res


def _scalar_one(val: object) -> MagicMock:
    res = MagicMock()
    res.scalar_one.return_value = val
    return res


def _scalars_all(rows: list) -> MagicMock:
    res = MagicMock()
    res.scalars.return_value.all.return_value = rows
    return res


def test_unauthorized_payment_endpoints_return_401() -> None:
    client = TestClient(app)
    pid = uuid.uuid4()
    assert client.post("/api/payments/demo/initiate", json={"confirmation_id": "cfm_abc", "method": "upi"}).status_code == 401
    assert client.post(f"/api/payments/demo/{pid}/confirm", json={"confirmation_id": "cfm_abc"}).status_code == 401
    assert client.post(f"/api/payments/demo/{pid}/cancel").status_code == 401
    assert client.get(f"/api/payments/demo/{pid}").status_code == 401


def test_amount_tampering_and_card_number_rejected_422() -> None:
    p = _principal()
    app.dependency_overrides[get_current_principal] = lambda: p
    client = TestClient(app)
    try:
        r_tamper = client.post(
            "/api/payments/demo/initiate",
            json={
                "confirmation_id": "cfm_validtoken123",
                "method": "upi",
                "amount": 1,
            },
        )
        assert r_tamper.status_code == 422
        assert r_tamper.json()["error"]["code"] == "VALIDATION_ERROR"

        r_total = client.post(
            "/api/payments/demo/initiate",
            json={
                "confirmation_id": "cfm_validtoken123",
                "method": "card",
                "total_amount": 1,
            },
        )
        assert r_total.status_code == 422

        r_card_num = client.post(
            "/api/payments/demo/initiate",
            json={
                "confirmation_id": "cfm_validtoken123",
                "method": "card",
                "provider_label": "4111 2222 3333 4444",
            },
        )
        assert r_card_num.status_code == 422
    finally:
        app.dependency_overrides.pop(get_current_principal, None)


def test_initiate_derives_amount_strictly_from_server_confirmation() -> None:
    uid = uuid.uuid4()
    raw_cid = "cfm_server_amount_test"
    user = _user(uid)
    cart = _cart(uid, version=2)
    conf = _confirmation(uid, raw_cid, total=842, cart_version=2)

    session = MagicMock()
    session.execute.side_effect = [
        _scalar_none(user),   # user
        _scalar_none(cart),   # cart
        _scalar_none(conf),   # confirmation
        _scalar_none(None),   # existing succeeded
        _scalar_none(None),   # existing pending
    ]

    def _populate(obj: object) -> None:
        if isinstance(obj, DemoPayment):
            obj.id = uuid.uuid4()

    session.add.side_effect = _populate

    with patch.object(payment_service, "record_audit_event"):
        resp = payment_service.initiate_demo_payment(
            session,
            _principal(uid),
            InitiateDemoPaymentRequest(confirmation_id=raw_cid, method="upi"),
        )

    assert resp.amount == 842
    assert resp.status == "PENDING"
    assert resp.transaction_ref.startswith("DMOPAY-")
    assert resp.demo_mode is True


def test_initiate_rejects_expired_stale_high_value_and_duplicate_succeeded() -> None:
    uid = uuid.uuid4()
    raw_cid = "cfm_edge_case_token"
    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)

    # Expired
    s_exp = MagicMock()
    s_exp.execute.side_effect = [
        _scalar_none(_user(uid)),
        _scalar_none(_cart(uid)),
        _scalar_none(_confirmation(uid, raw_cid, expires_at=now - timedelta(seconds=1))),
    ]
    with pytest.raises(ConfirmationExpiredError):
        payment_service.initiate_demo_payment(
            s_exp, _principal(uid), InitiateDemoPaymentRequest(confirmation_id=raw_cid, method="upi"), now=now
        )

    # Stale cart version
    s_stale = MagicMock()
    s_stale.execute.side_effect = [
        _scalar_none(_user(uid)),
        _scalar_none(_cart(uid, version=9)),
        _scalar_none(_confirmation(uid, raw_cid, cart_version=1, expires_at=now + timedelta(minutes=5))),
    ]
    with pytest.raises(ConfirmationStaleError):
        payment_service.initiate_demo_payment(
            s_stale, _principal(uid), InitiateDemoPaymentRequest(confirmation_id=raw_cid, method="upi"), now=now
        )

    # High value without ack
    s_hv = MagicMock()
    s_hv.execute.side_effect = [
        _scalar_none(_user(uid)),
        _scalar_none(_cart(uid)),
        _scalar_none(_confirmation(uid, raw_cid, total=2500, requires_hv=True, expires_at=now + timedelta(minutes=5))),
    ]
    with pytest.raises(HighValueReconfirmRequiredError):
        payment_service.initiate_demo_payment(
            s_hv,
            _principal(uid),
            InitiateDemoPaymentRequest(confirmation_id=raw_cid, method="upi", high_value_confirmed=False),
            now=now,
        )

    # Duplicate succeeded payment
    conf = _confirmation(uid, raw_cid, expires_at=now + timedelta(minutes=5))
    s_dup = MagicMock()
    s_dup.execute.side_effect = [
        _scalar_none(_user(uid)),
        _scalar_none(_cart(uid)),
        _scalar_none(conf),
        _scalar_none(_payment(uid, conf.id, status="SUCCEEDED", order_id=uuid.uuid4())),
    ]
    with pytest.raises(PaymentAlreadyProcessedError):
        payment_service.initiate_demo_payment(
            s_dup, _principal(uid), InitiateDemoPaymentRequest(confirmation_id=raw_cid, method="upi"), now=now
        )


def test_cross_user_payment_access_denied_and_audited() -> None:
    owner_id = uuid.uuid4()
    attacker_id = uuid.uuid4()
    payment = _payment(owner_id, uuid.uuid4())

    session = MagicMock()
    session.execute.return_value = _scalar_none(payment)

    with patch.object(payment_service, "persist_isolated_audit_event") as mock_audit:
        with pytest.raises(ResourceNotFoundError):
            payment_service.get_demo_payment(session, _principal(attacker_id), payment.id)
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["event_type"] == "IDOR_DENIED"


def test_failed_payment_does_not_place_order() -> None:
    uid = uuid.uuid4()
    raw_cid = "cfm_fail_token"
    conf = _confirmation(uid, raw_cid)
    payment = _payment(uid, conf.id, status="PENDING")
    session = MagicMock()
    session.execute.side_effect = [_scalar_none(payment), _scalar_none(conf)]

    with (
        patch.object(payment_service, "record_audit_event"),
        patch.object(payment_service, "place_order") as mock_place,
    ):
        resp = payment_service.confirm_demo_payment(
            session,
            _principal(uid),
            payment.id,
            ConfirmDemoPaymentRequest(confirmation_id=raw_cid, simulate_failure=True),
        )

    assert resp.payment.status == "FAILED"
    assert resp.order is None
    assert payment.order_id is None
    assert conf.consumed_at is None
    mock_place.assert_not_called()


def test_cancelled_payment_does_not_place_order_and_blocks_reconfirm() -> None:
    uid = uuid.uuid4()
    payment = _payment(uid, uuid.uuid4(), status="PENDING")
    session = MagicMock()
    session.execute.return_value = _scalar_none(payment)

    with patch.object(payment_service, "record_audit_event"):
        cancelled = payment_service.cancel_demo_payment(session, _principal(uid), payment.id)

    assert cancelled.status == "CANCELLED"
    assert cancelled.order_id is None

    # Confirming a cancelled payment must raise PaymentAlreadyProcessedError
    s_reconf = MagicMock()
    s_reconf.execute.return_value = _scalar_none(payment)
    with pytest.raises(PaymentAlreadyProcessedError):
        payment_service.confirm_demo_payment(
            s_reconf,
            _principal(uid),
            payment.id,
            ConfirmDemoPaymentRequest(confirmation_id="cfm_any_token"),
        )


def test_successful_payment_places_order_and_is_idempotent() -> None:
    uid = uuid.uuid4()
    raw_cid = "cfm_success_token"
    conf = _confirmation(uid, raw_cid, total=686)
    payment = _payment(uid, conf.id, amount=686, status="PENDING")
    placed = _order_response(uuid.uuid4(), total=686)

    session = MagicMock()
    session.execute.side_effect = [
        _scalar_none(payment),  # lock payment
        _scalar_none(conf),     # load conf
        _scalar_one(payment),   # reload payment to link order_id
    ]

    with (
        patch.object(payment_service, "record_audit_event"),
        patch.object(payment_service, "place_order", return_value=placed) as mock_place,
    ):
        resp = payment_service.confirm_demo_payment(
            session,
            _principal(uid),
            payment.id,
            ConfirmDemoPaymentRequest(confirmation_id=raw_cid),
        )

    assert resp.payment.status == "SUCCEEDED"
    assert resp.order is not None
    assert resp.order.id == placed.id
    assert resp.payment.order_id == placed.id
    assert resp.already_processed is False
    mock_place.assert_called_once()

    # Duplicate confirm call returns existing payment + order idempotently (NO second place_order!)
    fake_order = Order(
        id=placed.id,
        order_number=placed.order_number,
        user_id=uid,
        restaurant_id="R001",
        confirmation_id=conf.id,
        status="PLACED",
        address_source="profile",
        delivery_address="Indiranagar, Bengaluru",
        delivery_lat=12.9715,
        delivery_lng=77.5877,
        subtotal_amount=686,
        delivery_fee=0,
        tax_amount=0,
        total_amount=686,
        prep_minutes=10,
        travel_minutes=15,
        eta_minutes=25,
        placed_at=placed.placed_at,
        updated_at=placed.placed_at,
    )
    fake_order.items = [
        OrderItem(
            id=uuid.uuid4(),
            order_id=placed.id,
            dish_id="D0001",
            dish_name="Masala Dosa",
            unit_price=343,
            quantity=2,
            line_total=686,
        )
    ]
    fake_rest = Restaurant(
        id="R001",
        name="MTR Classics",
        city="Bengaluru",
        cuisine="South Indian",
        rating=4.5,
        price_band=2,
        lat=12.97,
        lng=77.59,
        is_open=True,
        open_hours="09:00-22:00",
        description="Safe",
    )

    s_replay = MagicMock()
    s_replay.execute.side_effect = [
        _scalar_none(payment),
        _scalar_none(fake_order),
        _scalar_none(fake_rest),
        _scalars_all(fake_order.items),
    ]
    with patch.object(payment_service, "place_order") as mock_place_replay:
        replay = payment_service.confirm_demo_payment(
            s_replay,
            _principal(uid),
            payment.id,
            ConfirmDemoPaymentRequest(confirmation_id=raw_cid),
        )
    assert replay.already_processed is True
    assert replay.order is not None and replay.order.id == placed.id
    mock_place_replay.assert_not_called()

    # Order is visible in Previous Order History for the same user with Paid status
    s_hist = MagicMock()
    s_hist.execute.side_effect = [
        _scalar_one(1),
        _scalars_all([fake_order]),
        _scalars_all([fake_rest]),
        _scalars_all([payment]),
    ]
    history = list_user_orders(s_hist, _principal(uid))
    assert history.total == 1
    assert history.orders[0].id == placed.id
    assert history.orders[0].payment is not None
    assert history.orders[0].payment.status == "SUCCEEDED"
    assert history.orders[0].payment.method == "upi"
    assert history.orders[0].payment.transaction_ref == payment.transaction_ref


def test_payment_success_followed_by_order_failure_reports_honestly() -> None:
    uid = uuid.uuid4()
    raw_cid = "cfm_post_pay_fail"
    conf = _confirmation(uid, raw_cid, total=686)
    payment = _payment(uid, conf.id, amount=686, status="PENDING")

    session = MagicMock()
    session.execute.side_effect = [
        _scalar_none(payment),
        _scalar_none(conf),
        _scalar_one(payment),
    ]

    with (
        patch.object(payment_service, "record_audit_event"),
        patch.object(payment_service, "place_order", side_effect=RestaurantClosedError("Restaurant closed")),
    ):
        with pytest.raises(PaymentOrderFailedError) as exc_info:
            payment_service.confirm_demo_payment(
                session,
                _principal(uid),
                payment.id,
                ConfirmDemoPaymentRequest(confirmation_id=raw_cid),
            )

    assert payment.status == "SUCCEEDED"
    assert payment.order_id is None
    assert "RESTAURANT_CLOSED" in (payment.failure_reason or "")
    assert exc_info.value.details["order_error_code"] == "RESTAURANT_CLOSED"


def test_confirm_rejects_mismatched_confirmation_token() -> None:
    uid = uuid.uuid4()
    conf = _confirmation(uid, "cfm_real_token")
    payment = _payment(uid, conf.id, status="PENDING")
    session = MagicMock()
    session.execute.side_effect = [_scalar_none(payment), _scalar_none(conf)]

    with pytest.raises(ConfirmationInvalidError):
        payment_service.confirm_demo_payment(
            session,
            _principal(uid),
            payment.id,
            ConfirmDemoPaymentRequest(confirmation_id="cfm_wrong_token"),
        )


def test_alembic_migration_0003_chains_onto_0002() -> None:
    import importlib.util
    from pathlib import Path

    path = Path("backend/migrations/versions/0003_demo_payments.py")
    spec = importlib.util.spec_from_file_location("mig_0003", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0003_demo_payments"
    assert mod.down_revision == "0002_password_reset_tokens"
    assert callable(mod.upgrade) and callable(mod.downgrade)


def test_cod_payment_creates_confirmed_order_with_pending_status_never_paid() -> None:
    uid = uuid.uuid4()
    raw_cid = "cfm_cod_token_123"
    conf = _confirmation(uid, raw_cid, total=686)
    payment = _payment(uid, conf.id, amount=686, status="PENDING")
    payment.method = "cod"
    payment.provider_label = "Cash on Delivery"
    placed = _order_response(uuid.uuid4(), total=686)

    session = MagicMock()
    session.execute.side_effect = [
        _scalar_none(payment),  # lock payment
        _scalar_none(conf),     # load conf
        _scalar_one(payment),   # reload payment after place_order
    ]

    with (
        patch.object(payment_service, "record_audit_event"),
        patch.object(payment_service, "place_order", return_value=placed) as mock_place,
    ):
        resp = payment_service.confirm_demo_payment(
            session,
            _principal(uid),
            payment.id,
            ConfirmDemoPaymentRequest(confirmation_id=raw_cid),
        )

    assert resp.order is not None
    assert resp.order.id == placed.id
    assert resp.payment.method == "cod"
    assert resp.payment.status == "PENDING"
    assert resp.payment.completed_at is None
    assert resp.payment.order_id == placed.id
    assert resp.already_processed is False
    mock_place.assert_called_once()

    # Cancelling a COD payment linked to a confirmed order must be rejected
    s_cancel = MagicMock()
    s_cancel.execute.return_value = _scalar_none(payment)
    with pytest.raises(PaymentAlreadyProcessedError):
        payment_service.cancel_demo_payment(s_cancel, _principal(uid), payment.id)

    # Initiate rejects duplicate COD for same confirmation once linked to order
    s_dup = MagicMock()
    s_dup.execute.side_effect = [
        _scalar_none(_user(uid)),
        _scalar_none(_cart(uid)),
        _scalar_none(conf),
        _scalar_none(None),     # existing succeeded
        _scalar_none(payment),  # existing pending with order_id != None
    ]
    with pytest.raises(PaymentAlreadyProcessedError):
        payment_service.initiate_demo_payment(
            s_dup,
            _principal(uid),
            InitiateDemoPaymentRequest(confirmation_id=raw_cid, method="cod"),
        )


def test_alembic_migration_0004_chains_onto_0003() -> None:
    import importlib.util
    from pathlib import Path

    path = Path("backend/migrations/versions/0004_add_cod_payment_method.py")
    spec = importlib.util.spec_from_file_location("mig_0004", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0004_add_cod_payment_method"
    assert mod.down_revision == "0003_demo_payments"
    assert callable(mod.upgrade) and callable(mod.downgrade)
