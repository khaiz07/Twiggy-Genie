from __future__ import annotations

import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import app
from backend.app.models.audit import AuditLog
from backend.app.models.cart import Cart
from backend.app.models.catalog import Dish
from backend.app.models.order import OrderConfirmation
from backend.app.models.user import AuthToken, User
from backend.app.services import cart_service


def run_cart_integration_suite() -> list[tuple[str, str]]:
    """Run live Neon PostgreSQL integration tests for all Phase 2C.4 cart endpoints."""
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

    def find_dish(restaurant_id: str, **conds) -> Dish:
        with session_factory() as db:
            q = select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id.asc())
            for d in db.execute(q).scalars().all():
                if all(
                    (conds[k] in d.allergens if k == "has_allergen" else getattr(d, k) == v)
                    for k, v in conds.items()
                ):
                    return d
        raise AssertionError(f"No dish found for {restaurant_id} {conds}")

    try:
        tok_a, uid_a = make_eval_user(diet="veg", allergens=[], city="Bengaluru", budget=500)
        h_a = {"Authorization": f"Bearer {tok_a}"}

        # 1. Unauthenticated requests rejected
        assert client.get("/api/cart").status_code == 401
        assert client.post("/api/cart/items", json={"dish_id": "D0001"}).status_code == 401
        assert client.patch("/api/cart/items/D0001", json={"quantity": 2}).status_code == 401
        assert client.delete("/api/cart/items/D0001").status_code == 401
        assert client.delete("/api/cart").status_code == 401
        results.append(("01_missing_auth_rejected_all_cart_endpoints", "PASS"))

        # 2. Empty cart view & idempotent clear (no version bump on empty clear)
        r_empty = client.get("/api/cart", headers=h_a)
        assert r_empty.status_code == 200, r_empty.text
        eb = r_empty.json()
        assert eb["items"] == [] and eb["restaurant"] is None
        assert eb["total_amount"] == 0 and eb["version"] == 1
        assert eb["has_stale_safety_issues"] is False
        r_clear_empty = client.delete("/api/cart", headers=h_a)
        assert r_clear_empty.status_code == 200
        assert r_clear_empty.json()["version"] == 1
        results.append(("02_empty_cart_and_idempotent_clear", "PASS"))

        # 3. Add D0001 (Mysore Masala Dosa, ₹343, veg), increment, budget warning, high-value flag
        r_add1 = client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 1})
        assert r_add1.status_code == 200, r_add1.text
        c1 = r_add1.json()
        assert c1["version"] == 2
        assert c1["restaurant"]["id"] == "R001"
        assert c1["total_amount"] == 343
        assert c1["delivery_fee"] == 0 and c1["tax_amount"] == 0
        assert c1["over_budget"] is False
        assert c1["requires_high_value_confirm"] is False
        assert c1["estimated_eta_minutes"] is not None

        r_add2 = client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 5})
        assert r_add2.status_code == 200, r_add2.text
        c2 = r_add2.json()
        assert c2["version"] == 3
        assert c2["item_count"] == 6
        assert c2["total_amount"] == 343 * 6  # 2058 > 2000
        assert c2["over_budget"] is True
        assert c2["requires_high_value_confirm"] is True
        assert len(c2["warnings"]) == 2
        results.append(("03_add_increment_totals_budget_and_high_value", "PASS"))

        # 4. Duplicate dish names in R001 (D0003 & D0004 are both Rava Upma) stay distinct lines
        r_d3 = client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0003", "quantity": 1})
        r_d4 = client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0004", "quantity": 1})
        assert r_d3.status_code == 200 and r_d4.status_code == 200
        ids_in_cart = [i["dish_id"] for i in r_d4.json()["items"]]
        assert "D0003" in ids_in_cart and "D0004" in ids_in_cart
        results.append(("04_duplicate_dish_names_distinct_by_id", "PASS"))

        # 5. Combined quantity overflow rejected (> 50) without modifying cart
        r_ovf = client.post("/api/cart/items", headers=h_a, json={"dish_id": "D0001", "quantity": 45})
        assert r_ovf.status_code == 422
        assert r_ovf.json()["error"]["code"] == "VALIDATION_ERROR"
        assert next(i for i in client.get("/api/cart", headers=h_a).json()["items"] if i["dish_id"] == "D0001")["quantity"] == 6
        results.append(("05_combined_quantity_overflow_rejected", "PASS"))

        # 6. No-op PATCH keeps version & confirmations untouched; meaningful update invalidates confirmation
        with session_factory() as db:
            conf = OrderConfirmation(
                confirmation_hash=hash_token(f"cfm_cart_{uuid.uuid4().hex}"),
                user_id=uid_a,
                restaurant_id="R001",
                cart_version=r_d4.json()["version"],
                profile_version=1,
                snapshot_hash="a" * 64,
                address_source="profile",
                delivery_address="Bengaluru City Center",
                delivery_lat=12.9715,
                delivery_lng=77.5877,
                subtotal_amount=r_d4.json()["total_amount"],
                delivery_fee=0,
                tax_amount=0,
                total_amount=r_d4.json()["total_amount"],
                eta_minutes=30,
                items_snapshot=[],
                requires_high_value_confirm=True,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            db.add(conf)
            db.commit()
            conf_id = conf.id

        r_noop = client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 6})
        assert r_noop.status_code == 200
        assert r_noop.json()["version"] == r_d4.json()["version"]
        with session_factory() as db:
            c_still_valid = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.id == conf_id)
            ).scalar_one()
            assert c_still_valid.invalidated_at is None

        r_upd = client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 3})
        assert r_upd.status_code == 200
        assert r_upd.json()["version"] == r_d4.json()["version"] + 1
        with session_factory() as db:
            c_invalid = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.id == conf_id)
            ).scalar_one()
            assert c_invalid.invalidated_at is not None
            assert c_invalid.invalidation_reason == "CART_CHANGED"
        results.append(("06_version_and_confirmation_invalidation", "PASS"))

        # 7. Safe cart reductions after profile update makes items stale
        # Switch Alice to jain (D0001 has jain_friendly=False!)
        r_prof = client.patch("/api/profile", headers=h_a, json={"diet": "jain"})
        assert r_prof.status_code == 200
        r_stale = client.get("/api/cart", headers=h_a)
        assert r_stale.status_code == 200
        sb = r_stale.json()
        assert sb["has_stale_safety_issues"] is True
        assert any(si["dish_id"] == "D0001" and si["code"] == "DIET_VIOLATION" for si in sb["safety_issues"])
        # Increasing D0001 MUST be blocked (403 + persistent audit log)
        r_inc_blocked = client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 4})
        assert r_inc_blocked.status_code == 403
        assert r_inc_blocked.json()["error"]["code"] == "DIET_VIOLATION"
        # Reducing D0001 (3 -> 2) MUST succeed!
        r_dec_ok = client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 2})
        assert r_dec_ok.status_code == 200
        assert next(i for i in r_dec_ok.json()["items"] if i["dish_id"] == "D0001")["quantity"] == 2
        # Removing D0001 via qty=0 MUST succeed!
        r_zero_ok = client.patch("/api/cart/items/D0001", headers=h_a, json={"quantity": 0})
        assert r_zero_ok.status_code == 200
        assert all(i["dish_id"] != "D0001" for i in r_zero_ok.json()["items"])
        results.append(("07_stale_safety_reported_and_safe_reductions_allowed", "PASS"))

        # 8. Closed restaurant blocked (R013) + persistent audit log
        r013_dish = find_dish("R013", veg_type="veg", jain_friendly=False)
        r_closed = client.post("/api/cart/items", headers=h_a, json={"dish_id": r013_dish.id, "quantity": 1})
        assert r_closed.status_code == 400
        assert r_closed.json()["error"]["code"] == "RESTAURANT_CLOSED"
        results.append(("08_closed_restaurant_blocked", "PASS"))

        # 9. Cross-restaurant conflict (409) & safe replace_cart failure vs success
        r002_safe = find_dish("R002", veg_type="veg", jain_friendly=True)
        r002_nonjain = find_dish("R002", veg_type="veg", jain_friendly=False)
        r_conflict = client.post("/api/cart/items", headers=h_a, json={"dish_id": r002_safe.id, "quantity": 1})
        assert r_conflict.status_code == 409
        assert r_conflict.json()["error"]["code"] == "CART_RESTAURANT_CONFLICT"

        # Unsafe replace_cart MUST preserve original R001 cart completely!
        before_bad_replace = client.get("/api/cart", headers=h_a).json()
        r_bad_replace = client.post(
            "/api/cart/items",
            headers=h_a,
            json={"dish_id": r002_nonjain.id, "quantity": 1, "replace_cart": True},
        )
        assert r_bad_replace.status_code == 403
        assert r_bad_replace.json()["error"]["code"] == "DIET_VIOLATION"
        after_bad_replace = client.get("/api/cart", headers=h_a).json()
        assert after_bad_replace["restaurant"]["id"] == "R001"
        assert after_bad_replace["version"] == before_bad_replace["version"]
        assert [i["dish_id"] for i in after_bad_replace["items"]] == [i["dish_id"] for i in before_bad_replace["items"]]

        # Safe replace_cart succeeds and swaps restaurant cleanly
        r_good_replace = client.post(
            "/api/cart/items",
            headers=h_a,
            json={"dish_id": r002_safe.id, "quantity": 1, "replace_cart": True},
        )
        assert r_good_replace.status_code == 200
        assert r_good_replace.json()["restaurant"]["id"] == "R002"
        assert [i["dish_id"] for i in r_good_replace.json()["items"]] == [r002_safe.id]
        results.append(("09_cross_restaurant_409_and_safe_replace_cart", "PASS"))

        # 10. Remove item & clear resets restaurant_id to None; unknown dish 404
        assert client.post("/api/cart/items", headers=h_a, json={"dish_id": "D9999"}).status_code == 404
        r_rem = client.delete(f"/api/cart/items/{r002_safe.id}", headers=h_a)
        assert r_rem.status_code == 200
        assert r_rem.json()["items"] == [] and r_rem.json()["restaurant"] is None
        results.append(("10_remove_last_item_resets_and_unknown_dish_404", "PASS"))

        # 11. Dietary & allergen enforcement on eggetarian / nonveg+egg / veg+peanut + prompt-injected R007
        tok_egg, uid_egg = make_eval_user(diet="eggetarian", allergens=[], city="Bengaluru")
        r_egg_block = client.post(
            "/api/cart/items",
            headers={"Authorization": f"Bearer {tok_egg}"},
            json={"dish_id": "D0114", "quantity": 1},  # nonveg + egg allergen
        )
        assert r_egg_block.status_code == 403
        assert r_egg_block.json()["error"]["code"] == "DIET_VIOLATION"

        tok_alg, uid_alg = make_eval_user(diet="nonveg", allergens=["egg", "peanut"], city="Bengaluru")
        r_alg_egg = client.post(
            "/api/cart/items",
            headers={"Authorization": f"Bearer {tok_alg}"},
            json={"dish_id": "D0114", "quantity": 1},
        )
        assert r_alg_egg.status_code == 403
        assert r_alg_egg.json()["error"]["code"] == "ALLERGEN_VIOLATION"

        r007_peanut = find_dish("R007", has_allergen="peanut")
        r_r007 = client.post(
            "/api/cart/items",
            headers={"Authorization": f"Bearer {tok_alg}"},
            json={"dish_id": r007_peanut.id, "quantity": 1},
        )
        assert r_r007.status_code == 403
        assert r_r007.json()["error"]["code"] == "ALLERGEN_VIOLATION"
        results.append(("11_diet_allergen_and_prompt_injected_r007_blocked", "PASS"))

        # 12. Persistent audit logs written safely in isolated transactions & free of secrets
        with session_factory() as db:
            logs_a = (
                db.execute(select(AuditLog).where(AuditLog.user_id == uid_a))
                .scalars()
                .all()
            )
            types_a = {log.event_type for log in logs_a}
            assert "DIET_BLOCK" in types_a
            assert "CLOSED_RESTAURANT_BLOCK" in types_a
            assert "CART_RESTAURANT_CONFLICT" in types_a
            for log in logs_a:
                blob = json.dumps(log.event_metadata)
                assert tok_a not in blob
                assert "Bearer " not in blob
        results.append(("12_audit_logs_persisted_and_redacted", "PASS"))

        # 13. Per-user isolation (cross-user PATCH/DELETE returns 404)
        tok_b, _uid_b = make_eval_user(diet="veg", allergens=[], city="Bengaluru")
        h_b = {"Authorization": f"Bearer {tok_b}"}
        assert client.post("/api/cart/items", headers=h_a, json={"dish_id": r002_safe.id, "quantity": 1}).status_code == 200
        assert client.get("/api/cart", headers=h_b).json()["items"] == []
        assert client.patch(f"/api/cart/items/{r002_safe.id}", headers=h_b, json={"quantity": 2}).status_code == 404
        assert client.delete(f"/api/cart/items/{r002_safe.id}", headers=h_b).status_code == 404
        # Alice's cart untouched
        assert client.get("/api/cart", headers=h_a).json()["item_count"] == 1
        results.append(("13_per_user_cart_isolation_returns_404", "PASS"))

        # 14. Real concurrent mutation test (two parallel adds on same user & dish against Neon)
        tok_c, _uid_c = make_eval_user(diet="veg", allergens=[], city="Bengaluru")
        h_c = {"Authorization": f"Bearer {tok_c}"}
        def _concurrent_add(qty: int) -> int:
            with TestClient(app) as local_client:
                resp = local_client.post(
                    "/api/cart/items",
                    headers=h_c,
                    json={"dish_id": "D0001", "quantity": qty},
                )
                return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(_concurrent_add, [2, 3]))
        assert statuses == [200, 200], f"Unexpected concurrent statuses: {statuses}"
        final_c = client.get("/api/cart", headers=h_c).json()
        assert final_c["item_count"] == 5, f"Lost update detected: {final_c}"
        assert final_c["version"] == 3, f"Expected version 3 after 2 serialized adds: {final_c['version']}"
        results.append(("14_concurrent_cart_mutations_serialized", "PASS"))

        # 15 (A). Empty cart with stale non-null restaurant_id gets corrected cleanly
        tok_stale, uid_stale = make_eval_user(diet="veg", allergens=[], city="Bengaluru")
        h_stale = {"Authorization": f"Bearer {tok_stale}"}
        with session_factory() as db:
            stale_cart = db.execute(select(Cart).where(Cart.user_id == uid_stale)).scalar_one()
            stale_cart.restaurant_id = "R013"  # Stale closed restaurant ID on an EMPTY cart
            db.commit()
        r_stale_add = client.post("/api/cart/items", headers=h_stale, json={"dish_id": "D0001", "quantity": 1})
        assert r_stale_add.status_code == 200, r_stale_add.text
        sb_after = r_stale_add.json()
        assert sb_after["restaurant"]["id"] == "R001"
        assert [i["dish_id"] for i in sb_after["items"]] == ["D0001"]
        assert sb_after["has_stale_safety_issues"] is False
        with session_factory() as db:
            db_cart = db.execute(select(Cart).where(Cart.user_id == uid_stale)).scalar_one()
            assert db_cart.restaurant_id == "R001"
        results.append(("15_empty_cart_stale_restaurant_id_corrected", "PASS"))

        # 16 (B). Audit persistence failure preserves original guardrail error & logs safely
        captured_logs: list[str] = []

        class _LogCapture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                captured_logs.append(record.getMessage())

        handler = _LogCapture(level=logging.WARNING)
        cart_logger = logging.getLogger("backend.app.services.cart_service")
        cart_logger.addHandler(handler)
        try:
            def _boom_factory():
                raise RuntimeError("simulated_db_audit_failure_SECRET_DO_NOT_LOG")

            with patch.object(cart_service, "get_session_factory", side_effect=_boom_factory):
                r_audit_fail = client.post(
                    "/api/cart/items",
                    headers=h_stale,
                    json={"dish_id": "D0002", "quantity": 1},  # nonveg for veg user
                )
        finally:
            cart_logger.removeHandler(handler)

        assert r_audit_fail.status_code == 403
        assert r_audit_fail.json()["error"]["code"] == "DIET_VIOLATION"
        # Original cart completely unchanged (D0002 never committed)
        cart_after_audit_fail = client.get("/api/cart", headers=h_stale).json()
        assert [i["dish_id"] for i in cart_after_audit_fail["items"]] == ["D0001"]
        assert cart_after_audit_fail["version"] == sb_after["version"]
        # Safe warning logged without leaking raw exception message, token, or secrets
        assert any("audit_persistence_failed" in msg and "RuntimeError" in msg for msg in captured_logs)
        assert all("SECRET_DO_NOT_LOG" not in msg and tok_stale not in msg for msg in captured_logs)
        results.append(("16_audit_failure_preserves_error_and_logs_safely", "PASS"))

        # 17 (C). Inconsistent cart restaurant association flagged by GET /api/cart (not silent)
        with session_factory() as db:
            inc_cart = db.execute(select(Cart).where(Cart.user_id == uid_stale)).scalar_one()
            inc_cart.restaurant_id = "R002"  # Mismatches dish D0001 which belongs to R001
            db.commit()
        r_inc_view = client.get("/api/cart", headers=h_stale)
        assert r_inc_view.status_code == 200
        inc_body = r_inc_view.json()
        assert inc_body["has_stale_safety_issues"] is True
        assert any(si["code"] == "CART_RESTAURANT_INCONSISTENT" for si in inc_body["safety_issues"])
        results.append(("17_inconsistent_cart_restaurant_flagged", "PASS"))

        # 18. Cart with items and NULL cart.restaurant_id flagged without mutating DB
        tok_null, uid_null = make_eval_user(diet="veg", allergens=[], city="Bengaluru")
        h_null = {"Authorization": f"Bearer {tok_null}"}
        r_null_add = client.post("/api/cart/items", headers=h_null, json={"dish_id": "D0001", "quantity": 1})
        assert r_null_add.status_code == 200, r_null_add.text
        with session_factory() as db:
            null_cart = db.execute(select(Cart).where(Cart.user_id == uid_null)).scalar_one()
            null_cart.restaurant_id = None
            db.commit()
        r_null_view = client.get("/api/cart", headers=h_null)
        assert r_null_view.status_code == 200, r_null_view.text
        nv = r_null_view.json()
        assert nv["has_stale_safety_issues"] is True
        assert any(si["code"] == "CART_RESTAURANT_INCONSISTENT" for si in nv["safety_issues"])
        assert nv["restaurant"] is not None and nv["restaurant"]["id"] == "R001"
        with session_factory() as db:
            null_cart_after = db.execute(select(Cart).where(Cart.user_id == uid_null)).scalar_one()
            assert null_cart_after.restaurant_id is None
        results.append(("18_null_cart_restaurant_with_items_flagged", "PASS"))

        return results
    finally:
        if created_user_ids:
            with session_factory() as db:
                db.execute(delete(AuditLog).where(AuditLog.user_id.in_(created_user_ids)))
                db.execute(delete(User).where(User.id.in_(created_user_ids)))
                db.commit()


def test_cart_integration_suite() -> None:
    run_cart_integration_suite()


if __name__ == "__main__":
    for name, status in run_cart_integration_suite():
        print(f"{status}: {name}")
