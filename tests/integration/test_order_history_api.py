from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import app
from backend.app.models.audit import AuditLog
from backend.app.models.order import Order, OrderConfirmation, OrderItem, OrderStatusEvent
from backend.app.models.user import AuthToken, User


def run_order_history_integration_suite() -> list[tuple[str, str]]:
    """Verify GET /api/orders against live Neon: empty state, ordering, filtering, pagination, and user isolation."""
    client = TestClient(app)
    session_factory = get_session_factory()
    created_user_ids: list[uuid.UUID] = []
    results: list[tuple[str, str]] = []

    def make_eval_user() -> tuple[str, uuid.UUID]:
        r = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
        )
        assert r.status_code == 200, r.text
        tok = r.json()["token"]
        with session_factory() as db:
            uid = db.execute(
                select(AuthToken.user_id).where(AuthToken.token_hash == hash_token(tok))
            ).scalar_one()
            created_user_ids.append(uid)
        return tok, uid

    def place_one_order(headers: dict[str, str], dish_id: str = "D0001", qty: int = 1) -> dict:
        assert client.post("/api/cart/items", headers=headers, json={"dish_id": dish_id, "quantity": qty}).status_code == 200
        prev = client.post("/api/orders/preview", headers=headers, json={})
        assert prev.status_code == 200, prev.text
        cid = prev.json()["confirmation_id"]
        placed = client.post("/api/orders/place", headers=headers, json={"confirmation_id": cid})
        assert placed.status_code == 201, placed.text
        return placed.json()

    try:
        tok_a, uid_a = make_eval_user()
        tok_b, _uid_b = make_eval_user()
        h_a = {"Authorization": f"Bearer {tok_a}"}
        h_b = {"Authorization": f"Bearer {tok_b}"}

        # 1. Unauthenticated request rejected
        assert client.get("/api/orders").status_code == 401
        results.append(("01_unauthenticated_rejected", "PASS"))

        # 2. Empty history for new user
        empty = client.get("/api/orders", headers=h_a)
        assert empty.status_code == 200, empty.text
        empty_body = empty.json()
        assert empty_body["orders"] == []
        assert empty_body["total"] == 0
        assert empty_body["total_pages"] == 0
        assert empty_body["has_more"] is False
        results.append(("02_empty_history_for_new_user", "PASS"))

        # 3. Place 2 orders for User A and 1 order for User B
        order_a1 = place_one_order(h_a, "D0001", 1)
        order_a2 = place_one_order(h_a, "D0001", 2)
        order_b1 = place_one_order(h_b, "D0001", 1)

        # Backdate A1 and mark DELIVERED; mark A2 as CANCELLED so filters can be tested deterministically
        with session_factory() as db:
            db_a1 = db.execute(select(Order).where(Order.id == uuid.UUID(order_a1["id"]))).scalar_one()
            db_a1.placed_at = datetime.now(UTC) - timedelta(minutes=30)
            db_a1.status = "DELIVERED"

            db_a2 = db.execute(select(Order).where(Order.id == uuid.UUID(order_a2["id"]))).scalar_one()
            db_a2.placed_at = datetime.now(UTC) - timedelta(minutes=5)
            db_a2.status = "CANCELLED"
            db_a2.cancelled_at = datetime.now(UTC) - timedelta(minutes=4)
            db_a2.cancel_reason = "Integration test cancel"
            db.commit()

        # 4. User A sees only User A's orders, newest first
        res_a = client.get("/api/orders", headers=h_a)
        assert res_a.status_code == 200, res_a.text
        body_a = res_a.json()
        assert body_a["total"] == 2
        assert [o["id"] for o in body_a["orders"]] == [order_a2["id"], order_a1["id"]]
        assert order_b1["id"] not in {o["id"] for o in body_a["orders"]}
        assert body_a["orders"][0]["items"][0]["quantity"] == 2
        assert body_a["orders"][0]["restaurant_name"]
        assert body_a["orders"][0]["cancel_reason"] == "Integration test cancel"
        results.append(("03_newest_first_and_user_isolation_a", "PASS"))

        # 5. User B sees only User B's order (strict isolation)
        res_b = client.get("/api/orders", headers=h_b)
        assert res_b.status_code == 200, res_b.text
        body_b = res_b.json()
        assert body_b["total"] == 1
        assert [o["id"] for o in body_b["orders"]] == [order_b1["id"]]
        results.append(("04_user_isolation_b", "PASS"))

        # 6. Status filters: DELIVERED and CANCELLED
        res_deliv = client.get("/api/orders?status=DELIVERED", headers=h_a)
        assert res_deliv.status_code == 200
        assert [o["id"] for o in res_deliv.json()["orders"]] == [order_a1["id"]]

        res_canc = client.get("/api/orders?status=CANCELLED", headers=h_a)
        assert res_canc.status_code == 200
        assert [o["id"] for o in res_canc.json()["orders"]] == [order_a2["id"]]
        results.append(("05_status_filters_delivered_and_cancelled", "PASS"))

        # 7. Pagination (page_size=1)
        p1 = client.get("/api/orders?page=1&page_size=1", headers=h_a).json()
        p2 = client.get("/api/orders?page=2&page_size=1", headers=h_a).json()
        assert p1["total"] == 2 and p1["total_pages"] == 2 and p1["has_more"] is True
        assert [o["id"] for o in p1["orders"]] == [order_a2["id"]]
        assert p2["has_more"] is False
        assert [o["id"] for o in p2["orders"]] == [order_a1["id"]]
        results.append(("06_pagination_works", "PASS"))

        # 8. Invalid status rejected cleanly with 422
        bad = client.get("/api/orders?status=UNKNOWN", headers=h_a)
        assert bad.status_code == 422
        results.append(("07_invalid_status_422", "PASS"))

        return results
    finally:
        if created_user_ids:
            with session_factory() as db:
                order_ids = list(
                    db.execute(select(Order.id).where(Order.user_id.in_(created_user_ids))).scalars().all()
                )
                if order_ids:
                    db.execute(delete(OrderStatusEvent).where(OrderStatusEvent.order_id.in_(order_ids)))
                    db.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
                db.execute(delete(AuditLog).where(AuditLog.user_id.in_(created_user_ids)))
                db.execute(delete(Order).where(Order.user_id.in_(created_user_ids)))
                db.execute(delete(OrderConfirmation).where(OrderConfirmation.user_id.in_(created_user_ids)))
                db.execute(delete(User).where(User.id.in_(created_user_ids)))
                db.commit()


def test_order_history_integration_suite() -> None:
    run_order_history_integration_suite()


if __name__ == "__main__":
    for name, status in run_order_history_integration_suite():
        print(f"{status}: {name}")
