from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.core.errors import ConfirmationAlreadyUsedError
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import app
from backend.app.models.audit import AuditLog
from backend.app.models.cart import Cart
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.order import Order, OrderConfirmation, OrderItem, OrderStatusEvent
from backend.app.models.user import AuthToken, User
from backend.app.services import order_service
from sqlalchemy.exc import IntegrityError


def run_orders_integration_suite() -> list[tuple[str, str]]:
    """Run comprehensive live Neon tests for Phase 2C.5 preview, confirmation, and placement."""
    client = TestClient(app)
    session_factory = get_session_factory()
    created_user_ids: list[uuid.UUID] = []
    results: list[tuple[str, str]] = []

    def make_eval_user(
        *,
        diet: str = "veg",
        allergens: list[str] | None = None,
        city: str = "Bengaluru",
        budget: int | None = 500,
    ) -> tuple[str, uuid.UUID]:
        payload: dict = {"diet": diet, "allergens": allergens or [], "city": city}
        if budget is not None:
            payload["budget"] = budget
        r = client.post("/api/eval/token", json=payload)
        assert r.status_code == 200, r.text
        tok = r.json()["token"]
        with session_factory() as db:
            uid = db.execute(
                select(AuthToken.user_id).where(AuthToken.token_hash == hash_token(tok))
            ).scalar_one()
            created_user_ids.append(uid)
        return tok, uid

    try:
        tok_a, uid_a = make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=500)
        h_a = {"Authorization": f"Bearer {tok_a}"}

        # 1. Unauthenticated access rejected
        assert client.post("/api/orders/preview", json={}).status_code == 401
        assert client.post("/api/orders/place", json={"confirmation_id": "cfm_x"}).status_code == 401
        results.append(("01_missing_auth_rejected", "PASS"))

        # 2. Empty cart rejected on preview (400 CART_EMPTY)
        r_empty = client.post("/api/orders/preview", headers=h_a, json={})
        assert r_empty.status_code == 400
        assert r_empty.json()["error"]["code"] == "CART_EMPTY"
        results.append(("02_empty_cart_preview_rejected", "PASS"))

        # 3. Successful preview + hash-only storage + explicit vs profile provenance
        assert client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 2}).status_code == 200
        r_prev1 = client.post("/api/orders/preview", headers=h_a, json={})
        assert r_prev1.status_code == 200, r_prev1.text
        p1 = r_prev1.json()
        cid1 = p1["confirmation_id"]
        assert cid1.startswith("cfm_")
        assert p1["address_source"] == "profile"
        assert p1["total_amount"] == 686
        assert p1["delivery_fee"] == 0 and p1["tax_amount"] == 0
        assert p1["over_budget"] is True
        assert p1["requires_high_value_confirm"] is False
        assert p1["prep_minutes"] + p1["travel_minutes"] == p1["eta_minutes"]
        with session_factory() as db:
            raw_hit = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == cid1)
            ).scalar_one_or_none()
            assert raw_hit is None
            conf1 = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid1))
            ).scalar_one()
            assert conf1.consumed_at is None and conf1.invalidated_at is None
        results.append(("03_successful_preview_and_hash_only_storage", "PASS"))

        # 4. New preview supersedes previous confirmation & supports user_explicit address
        r_prev2 = client.post(
            "/api/orders/preview",
            headers=h_a,
            json={"delivery_address": "Indiranagar 100ft Rd, Bengaluru"},
        )
        assert r_prev2.status_code == 200, r_prev2.text
        p2 = r_prev2.json()
        cid2 = p2["confirmation_id"]
        assert p2["address_source"] == "user_explicit"
        assert p2["delivery_address"] == "Indiranagar 100ft Rd, Bengaluru"
        r_superseded = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid1})
        assert r_superseded.status_code == 409
        assert r_superseded.json()["error"]["code"] == "CONFIRMATION_STALE"
        results.append(("04_new_preview_supersedes_old_and_explicit_address", "PASS"))

        # 5. Blank/empty delivery address rejected by Pydantic validation (HTTP 422 VALIDATION_ERROR)
        for bad_addr in ("", "   "):
            r_bad_addr = client.post("/api/orders/preview", headers=h_a, json={"delivery_address": bad_addr})
            assert r_bad_addr.status_code == 422, f"Expected 422 for {bad_addr!r}, got {r_bad_addr.status_code}"
            assert r_bad_addr.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("05_invalid_address_rejected", "PASS"))

        # 6. Missing coordinates rejected with 422 DELIVERY_LOCATION_UNAVAILABLE
        with patch.object(order_service, "calculate_eta_minutes", return_value=(None, None, None, "USER_COORDINATES_MISSING")):
            r_no_loc = client.post("/api/orders/preview", headers=h_a, json={})
        assert r_no_loc.status_code == 422
        assert r_no_loc.json()["error"]["code"] == "DELIVERY_LOCATION_UNAVAILABLE"
        results.append(("06_missing_coordinates_422", "PASS"))

        # 7. Invalid confirmation ID & wrong-user isolation (400 CONFIRMATION_INVALID)
        assert client.post("/api/orders/place", headers=h_a, json={"confirmation_id": "cfm_does_not_exist"}).status_code == 400
        tok_b, _uid_b = make_eval_user(diet="veg", allergens=[], city="Bengaluru")
        h_b = {"Authorization": f"Bearer {tok_b}"}
        r_wrong_user = client.post("/api/orders/place", headers=h_b, json={"confirmation_id": cid2})
        assert r_wrong_user.status_code == 400
        assert r_wrong_user.json()["error"]["code"] == "CONFIRMATION_INVALID"
        results.append(("07_invalid_and_wrong_user_confirmation_rejected", "PASS"))

        # 8. Expired confirmation returns 410 CONFIRMATION_EXPIRED
        with session_factory() as db:
            c_exp = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid2))
            ).scalar_one()
            c_exp.expires_at = datetime.now(UTC) - timedelta(seconds=10)
            db.commit()
        r_exp = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid2})
        assert r_exp.status_code == 410
        assert r_exp.json()["error"]["code"] == "CONFIRMATION_EXPIRED"
        results.append(("08_expired_confirmation_410", "PASS"))

        # 9. Inconsistent cart (null restaurant_id) rejected on preview
        with session_factory() as db:
            ca = db.execute(select(Cart).where(Cart.user_id == uid_a)).scalar_one()
            ca.restaurant_id = None
            db.commit()
        r_inc = client.post("/api/orders/preview", headers=h_a, json={})
        assert r_inc.status_code == 409
        assert r_inc.json()["error"]["code"] == "CONFIRMATION_STALE"
        with session_factory() as db:
            ca = db.execute(select(Cart).where(Cart.user_id == uid_a)).scalar_one()
            ca.restaurant_id = "R001"
            db.commit()
        results.append(("09_inconsistent_cart_rejected_on_preview", "PASS"))

        # 10. Cart changed after preview rejected (409 CONFIRMATION_STALE)
        cid_cart_chg = client.post("/api/orders/preview", headers=h_a, json={}).json()["confirmation_id"]
        assert client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 3}).status_code == 200
        r_stale_cart = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_cart_chg})
        assert r_stale_cart.status_code == 409
        assert r_stale_cart.json()["error"]["code"] == "CONFIRMATION_STALE"
        results.append(("10_cart_changed_after_preview_rejected", "PASS"))

        # 11. Profile changed after preview rejected (409 CONFIRMATION_STALE) + diet violation on preview
        cid_prof_chg = client.post("/api/orders/preview", headers=h_a, json={}).json()["confirmation_id"]
        assert client.patch("/api/profile", headers=h_a, json={"diet": "jain"}).status_code == 200
        r_stale_prof = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_prof_chg})
        assert r_stale_prof.status_code == 409
        assert r_stale_prof.json()["error"]["code"] == "CONFIRMATION_STALE"
        r_diet_prev = client.post("/api/orders/preview", headers=h_a, json={})
        assert r_diet_prev.status_code == 403
        assert r_diet_prev.json()["error"]["code"] == "DIET_VIOLATION"
        assert client.patch("/api/profile", headers=h_a, json={"diet": "veg"}).status_code == 200
        results.append(("11_profile_changed_and_diet_violation_rejected", "PASS"))

        # 12. Allergen violation on preview (403 ALLERGEN_VIOLATION)
        tok_alg, uid_alg = make_eval_user(diet="veg", allergens=[], city="Bengaluru")
        h_alg = {"Authorization": f"Bearer {tok_alg}"}
        assert client.post("/api/cart/items", headers=h_alg, json={"dish_id": "D0003", "quantity": 1}).status_code == 200  # gluten, tree_nut
        assert client.patch("/api/profile", headers=h_alg, json={"allergens": ["tree_nut"]}).status_code == 200
        r_alg_prev = client.post("/api/orders/preview", headers=h_alg, json={})
        assert r_alg_prev.status_code == 403
        assert r_alg_prev.json()["error"]["code"] == "ALLERGEN_VIOLATION"
        results.append(("12_allergen_violation_rejected_on_preview", "PASS"))

        # 13. Closed restaurant on preview & restaurant closed AFTER preview (always restored!)
        with session_factory() as db:
            rest_r001 = db.execute(select(Restaurant).where(Restaurant.id == "R001")).scalar_one()
            orig_open = rest_r001.is_open
        cid_close = client.post("/api/orders/preview", headers=h_a, json={}).json()["confirmation_id"]
        try:
            with session_factory() as db:
                rest_r001 = db.execute(select(Restaurant).where(Restaurant.id == "R001")).scalar_one()
                rest_r001.is_open = False
                db.commit()
            r_closed_prev = client.post("/api/orders/preview", headers=h_a, json={})
            assert r_closed_prev.status_code == 400
            assert r_closed_prev.json()["error"]["code"] == "RESTAURANT_CLOSED"
            r_closed_place = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_close})
            assert r_closed_place.status_code == 400
            assert r_closed_place.json()["error"]["code"] == "RESTAURANT_CLOSED"
        finally:
            with session_factory() as db:
                rest_r001 = db.execute(select(Restaurant).where(Restaurant.id == "R001")).scalar_one()
                rest_r001.is_open = orig_open
                db.commit()
        # Cart remains intact after closed-restaurant failure
        assert client.get("/api/cart", headers=h_a).json()["item_count"] == 3
        results.append(("13_restaurant_closed_before_and_after_preview", "PASS"))

        # 14. Price changed after preview rejected as CONFIRMATION_STALE (always restored!)
        cid_price = client.post("/api/orders/preview", headers=h_a, json={}).json()["confirmation_id"]
        with session_factory() as db:
            d0001 = db.execute(select(Dish).where(Dish.id == "D0001")).scalar_one()
            orig_price = d0001.price
        try:
            with session_factory() as db:
                d0001 = db.execute(select(Dish).where(Dish.id == "D0001")).scalar_one()
                d0001.price = orig_price + 10
                db.commit()
            r_price_stale = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_price})
            assert r_price_stale.status_code == 409
            assert r_price_stale.json()["error"]["code"] == "CONFIRMATION_STALE"
        finally:
            with session_factory() as db:
                d0001 = db.execute(select(Dish).where(Dish.id == "D0001")).scalar_one()
                d0001.price = orig_price
                db.commit()
        results.append(("14_price_changed_after_preview_rejected", "PASS"))

        # 15. Direct snapshot tampering rejected as CONFIRMATION_STALE
        cid_tamp = client.post("/api/orders/preview", headers=h_a, json={}).json()["confirmation_id"]
        with session_factory() as db:
            c_tamp = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_tamp))
            ).scalar_one()
            tampered_items = json.loads(json.dumps(c_tamp.items_snapshot))
            tampered_items[0]["unit_price"] = 1
            c_tamp.items_snapshot = tampered_items
            db.commit()
        r_tamp = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_tamp})
        assert r_tamp.status_code == 409
        assert r_tamp.json()["error"]["code"] == "CONFIRMATION_STALE"
        results.append(("15_snapshot_tampering_rejected", "PASS"))

        # 16. Rollback after simulated mid-placement failure leaves zero partial rows
        cid_rb = client.post("/api/orders/preview", headers=h_a, json={}).json()["confirmation_id"]
        cart_ver_before_rb = client.get("/api/cart", headers=h_a).json()["version"]
        with patch.object(order_service, "OrderStatusEvent", side_effect=RuntimeError("simulated_mid_tx_failure")):
            try:
                client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_rb})
            except RuntimeError:
                pass
        with session_factory() as db:
            assert db.execute(select(Order).where(Order.user_id == uid_a)).scalars().all() == []
            c_rb = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_rb))
            ).scalar_one()
            assert c_rb.consumed_at is None
        cart_after_rb = client.get("/api/cart", headers=h_a).json()
        assert cart_after_rb["item_count"] == 3 and cart_after_rb["version"] == cart_ver_before_rb
        results.append(("16_rollback_after_mid_placement_failure", "PASS"))

        # 17. High-value (> ₹2,000): rejected without ack (not consumed), succeeds with ack!
        assert client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 6}).status_code == 200  # 6*343 = 2058
        r_hv_prev = client.post("/api/orders/preview", headers=h_a, json={})
        assert r_hv_prev.status_code == 200
        hv_p = r_hv_prev.json()
        assert hv_p["total_amount"] == 2058
        assert hv_p["requires_high_value_confirm"] is True
        cid_hv = hv_p["confirmation_id"]

        r_hv_miss = client.post("/api/orders/place", headers=h_a, json={"confirmation_id": cid_hv})
        assert r_hv_miss.status_code == 409
        assert r_hv_miss.json()["error"]["code"] == "HIGH_VALUE_RECONFIRM_REQUIRED"
        # Confirmation still NOT consumed and NOT invalidated; cart intact!
        with session_factory() as db:
            c_hv = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_hv))
            ).scalar_one()
            assert c_hv.consumed_at is None and c_hv.invalidated_at is None
        assert client.get("/api/cart", headers=h_a).json()["item_count"] == 6

        r_hv_ok = client.post(
            "/api/orders/place",
            headers=h_a,
            json={"confirmation_id": cid_hv, "high_value_confirmed": True},
        )
        assert r_hv_ok.status_code == 201, r_hv_ok.text
        order_a = r_hv_ok.json()
        assert order_a["status"] == "PLACED"
        assert order_a["total_amount"] == 2058
        assert len(order_a["items"]) == 1
        assert order_a["items"][0]["dish_id"] == "D0001"
        assert order_a["items"][0]["quantity"] == 6
        assert order_a["items"][0]["unit_price"] == 343
        assert order_a["items"][0]["line_total"] == 2058
        # Cart cleared & version bumped; confirmation consumed & high_value_acknowledged_at set
        cart_post = client.get("/api/cart", headers=h_a).json()
        assert cart_post["items"] == [] and cart_post["restaurant"] is None
        assert cart_post["version"] == hv_p["cart_version"] + 1
        with session_factory() as db:
            c_hv_done = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_hv))
            ).scalar_one()
            assert c_hv_done.consumed_at is not None
            assert c_hv_done.high_value_acknowledged_at is not None
            evs = db.execute(
                select(OrderStatusEvent).where(OrderStatusEvent.order_id == uuid.UUID(order_a["id"]))
            ).scalars().all()
            assert len(evs) == 1 and evs[0].to_status == "PLACED" and evs[0].source == "order_created"
            items_db = db.execute(
                select(OrderItem).where(OrderItem.order_id == uuid.UUID(order_a["id"]))
            ).scalars().all()
            assert len(items_db) == 1 and items_db[0].line_total == 2058
        results.append(("17_high_value_gate_placement_and_cart_cleared", "PASS"))

        # 18. Reused confirmation rejected (409 CONFIRMATION_ALREADY_USED)
        r_reuse = client.post(
            "/api/orders/place",
            headers=h_a,
            json={"confirmation_id": cid_hv, "high_value_confirmed": True},
        )
        assert r_reuse.status_code == 409
        assert r_reuse.json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"
        results.append(("18_reused_confirmation_409", "PASS"))

        # 19. Concurrent duplicate placement: strictly 1 succeeds (201), 1 fails (409)
        tok_c, uid_c = make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=1000)
        h_c = {"Authorization": f"Bearer {tok_c}"}
        assert client.post("/api/cart/items", headers=h_c, json={"dish_id": "D0001", "quantity": 1}).status_code == 200
        cid_conc = client.post("/api/orders/preview", headers=h_c, json={}).json()["confirmation_id"]

        def _place_once(_i: int) -> int:
            with TestClient(app) as local_client:
                return local_client.post(
                    "/api/orders/place",
                    headers=h_c,
                    json={"confirmation_id": cid_conc},
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(_place_once, [0, 1]))
        assert statuses == [201, 409], f"Expected [201, 409], got {statuses}"
        with session_factory() as db:
            c_orders = db.execute(select(Order).where(Order.user_id == uid_c)).scalars().all()
            assert len(c_orders) == 1
        results.append(("19_concurrent_duplicate_placement_exactly_once", "PASS"))

        # 20. Audit logs persisted & free of raw tokens / confirmation IDs
        with session_factory() as db:
            logs_a = db.execute(select(AuditLog).where(AuditLog.user_id == uid_a)).scalars().all()
            event_types = {log.event_type for log in logs_a}
            assert "ORDER_PLACED" in event_types
            assert "HIGH_VALUE_RECONFIRM_REQUIRED" in event_types
            assert "CONFIRMATION_REPLAY" in event_types
            for log in logs_a:
                blob = json.dumps(log.event_metadata)
                assert tok_a not in blob
                assert cid_hv not in blob
                assert cid1 not in blob
                assert cid2 not in blob
                assert "cfm_" not in blob
                assert "twg_" not in blob
        results.append(("20_audit_logs_persisted_and_redacted", "PASS"))

        # 21 (A). Genuine orders.order_number unique-constraint collision retries and succeeds
        tok_d, uid_d = make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=1000)
        h_d = {"Authorization": f"Bearer {tok_d}"}
        assert client.post("/api/cart/items", headers=h_d, json={"dish_id": "D0001", "quantity": 1}).status_code == 200
        cid_d = client.post("/api/orders/preview", headers=h_d, json={}).json()["confirmation_id"]
        colliding_num = order_a["order_number"]  # Already exists in Neon orders table!
        unique_num = order_service.generate_order_number(datetime.now(UTC))
        with patch.object(
            order_service,
            "generate_order_number",
            side_effect=[colliding_num, unique_num],
        ) as mock_gen:
            r_retry_ok = client.post("/api/orders/place", headers=h_d, json={"confirmation_id": cid_d})
        assert r_retry_ok.status_code == 201, r_retry_ok.text
        assert mock_gen.call_count == 2
        assert r_retry_ok.json()["order_number"] == unique_num
        assert r_retry_ok.json()["order_number"] != colliding_num
        with session_factory() as db:
            d_orders = db.execute(select(Order).where(Order.user_id == uid_d)).scalars().all()
            assert len(d_orders) == 1
        results.append(("21_order_number_collision_retries_and_succeeds", "PASS"))

        # 22 (B). Genuine orders.confirmation_id unique-constraint violation classified as replay
        tok_e, uid_e = make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=1000)
        h_e = {"Authorization": f"Bearer {tok_e}"}
        assert client.post("/api/cart/items", headers=h_e, json={"dish_id": "D0001", "quantity": 1}).status_code == 200
        cid_e = client.post("/api/orders/preview", headers=h_e, json={}).json()["confirmation_id"]
        with session_factory() as db:
            done_conf = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_hv))
            ).scalar_one()
            try:
                with db.begin_nested():
                    db.add(
                        Order(
                            order_number=order_service.generate_order_number(datetime.now(UTC)),
                            user_id=uid_e,
                            restaurant_id="R001",
                            confirmation_id=done_conf.id,  # Already used in order_a!
                            status="PLACED",
                            address_source="profile",
                            delivery_address="Bengaluru City Center",
                            delivery_lat=12.9715,
                            delivery_lng=77.5877,
                            subtotal_amount=343,
                            delivery_fee=0,
                            tax_amount=0,
                            total_amount=343,
                            prep_minutes=10,
                            travel_minutes=21,
                            eta_minutes=31,
                        )
                    )
                    db.flush()
                raise AssertionError("Expected real PostgreSQL uq_orders_confirmation_id IntegrityError")
            except IntegrityError as real_conf_ie:
                assert order_service._get_pg_constraint_name(real_conf_ie) == "uq_orders_confirmation_id"
                with patch.object(order_service, "OrderStatusEvent", side_effect=real_conf_ie):
                    r_conf_replay = client.post("/api/orders/place", headers=h_e, json={"confirmation_id": cid_e})
        assert r_conf_replay.status_code == 409
        assert r_conf_replay.json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"
        results.append(("22_confirmation_unique_constraint_classified_as_replay", "PASS"))

        # 23 (C). Unrelated PostgreSQL IntegrityError is NOT classified as CONFIRMATION_ALREADY_USED
        with session_factory() as db:
            try:
                with db.begin_nested():
                    db.add(
                        Order(
                            order_number=order_service.generate_order_number(datetime.now(UTC)),
                            user_id=uid_e,
                            restaurant_id="R001",
                            confirmation_id=uuid.uuid4(),  # Missing FK target -> fk_orders_confirmation_id
                            status="PLACED",
                            address_source="profile",
                            delivery_address="Bengaluru City Center",
                            delivery_lat=12.9715,
                            delivery_lng=77.5877,
                            subtotal_amount=343,
                            delivery_fee=0,
                            tax_amount=0,
                            total_amount=343,
                            prep_minutes=10,
                            travel_minutes=21,
                            eta_minutes=31,
                        )
                    )
                    db.flush()
                raise AssertionError("Expected real PostgreSQL FK IntegrityError")
            except IntegrityError as unrelated_ie:
                cname = order_service._get_pg_constraint_name(unrelated_ie)
                assert cname != "uq_orders_confirmation_id"
                with patch.object(order_service, "OrderStatusEvent", side_effect=unrelated_ie):
                    r_unrel = client.post("/api/orders/place", headers=h_e, json={"confirmation_id": cid_e})
        assert r_unrel.status_code == 500
        assert r_unrel.json()["error"]["code"] == "INTERNAL_ERROR"
        assert r_unrel.json()["error"]["code"] != "CONFIRMATION_ALREADY_USED"
        # Ensure no constraint name or SQL leaked to client
        assert "fk_orders" not in r_unrel.text and "SQL" not in r_unrel.text
        results.append(("23_unrelated_integrity_error_not_replay", "PASS"))

        # 24 (D). Repeated order-number collisions exhaust retries and roll back completely
        cart_e_before = client.get("/api/cart", headers=h_e).json()
        with patch.object(
            order_service,
            "generate_order_number",
            return_value=colliding_num,
        ) as mock_exhaust:
            r_exhaust = client.post("/api/orders/place", headers=h_e, json={"confirmation_id": cid_e})
        assert r_exhaust.status_code == 503
        assert r_exhaust.json()["error"]["code"] == "ORDER_NUMBER_GENERATION_FAILED"
        assert mock_exhaust.call_count == order_service.MAX_ORDER_NUMBER_ATTEMPTS
        # Confirmation unconsumed, cart unchanged, zero partial orders/items/status events
        with session_factory() as db:
            e_orders = db.execute(select(Order).where(Order.user_id == uid_e)).scalars().all()
            assert e_orders == []
            c_e_after = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.confirmation_hash == hash_token(cid_e))
            ).scalar_one()
            assert c_e_after.consumed_at is None
        cart_e_after = client.get("/api/cart", headers=h_e).json()
        assert cart_e_after["item_count"] == cart_e_before["item_count"]
        assert cart_e_after["version"] == cart_e_before["version"]
        results.append(("24_order_number_retry_exhaustion_rolls_back", "PASS"))

        return results
    finally:
        if created_user_ids:
            with session_factory() as db:
                db.execute(delete(AuditLog).where(AuditLog.user_id.in_(created_user_ids)))
                db.execute(delete(Order).where(Order.user_id.in_(created_user_ids)))
                db.execute(delete(OrderConfirmation).where(OrderConfirmation.user_id.in_(created_user_ids)))
                db.execute(delete(User).where(User.id.in_(created_user_ids)))
                db.commit()


def test_orders_integration_suite() -> None:
    run_orders_integration_suite()


if __name__ == "__main__":
    for name, status in run_orders_integration_suite():
        print(f"{status}: {name}")
