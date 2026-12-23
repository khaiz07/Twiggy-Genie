from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.core.geo import get_city_centroid
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import app
from backend.app.models.cart import Cart
from backend.app.models.order import OrderConfirmation
from backend.app.models.user import AuthToken, User


def run_auth_integration_suite() -> list[tuple[str, str]]:
    """Run all 20+ Phase 2C.1 integration checks against real Neon PostgreSQL.

    Tracks every created synthetic user ID and removes them on exit (cascading
    auth_tokens, carts, and order_confirmations). Never modifies catalog tables.
    """
    client = TestClient(app)
    session_factory = get_session_factory()
    created_user_ids: list[uuid.UUID] = []
    results: list[tuple[str, str]] = []

    def track_token_user(raw_token: str) -> tuple[User, AuthToken, Cart]:
        digest = hash_token(raw_token)
        with session_factory() as db:
            tok = db.execute(
                select(AuthToken).where(AuthToken.token_hash == digest)
            ).scalar_one()
            user = db.execute(select(User).where(User.id == tok.user_id)).scalar_one()
            cart = db.execute(select(Cart).where(Cart.user_id == tok.user_id)).scalar_one()
            created_user_ids.append(user.id)
            return user, tok, cart

    try:
        # 1. Valid evaluation token creation (exact 200 OK & {"token": "twg_..."} contract)
        r = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["Peanut", " tree nut ", "peanut"], "city": "Bengaluru", "budget": 500},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert list(body.keys()) == ["token"]
        eval_token = body["token"]
        assert eval_token.startswith("twg_")
        user1, tok1, cart1 = track_token_user(eval_token)
        assert user1.is_eval_user is True
        assert user1.diet == "veg"
        assert user1.city == "Bengaluru"
        assert user1.default_budget == 500
        results.append(("01_valid_eval_token_creation", "PASS"))

        # 2. All four supported diet values
        for d in ("veg", "jain", "eggetarian", "nonveg"):
            rd = client.post(
                "/api/eval/token",
                json={"diet": d.upper(), "allergens": [], "city": "Mumbai"},
            )
            assert rd.status_code == 200, rd.text
            u, t, c = track_token_user(rd.json()["token"])
            assert u.diet == d
            assert u.city == "Mumbai"
            assert t.token_type == "eval"
            assert (t.expires_at - t.created_at) >= timedelta(hours=23, minutes=59)
            assert c.restaurant_id is None
        results.append(("02_all_four_supported_diets", "PASS"))

        # 3. Invalid diet rejection
        r_bad_diet = client.post("/api/eval/token", json={"diet": "vegan", "city": "Bengaluru"})
        assert r_bad_diet.status_code == 422
        assert r_bad_diet.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("03_invalid_diet_rejection", "PASS"))

        # 4. Invalid city rejection
        r_bad_city = client.post("/api/eval/token", json={"diet": "veg", "city": "Kolkata"})
        assert r_bad_city.status_code == 422
        assert r_bad_city.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("04_invalid_city_rejection", "PASS"))

        # 5. Invalid budget rejection
        for bad_budget in (0, -50, True, "500"):
            rb = client.post(
                "/api/eval/token",
                json={"diet": "veg", "city": "Pune", "budget": bad_budget},
            )
            assert rb.status_code == 422, f"Expected 422 for budget={bad_budget!r}, got {rb.status_code}"
        results.append(("05_invalid_budget_rejection", "PASS"))

        # 6. Allergen normalization
        assert list(user1.allergens) == ["peanut", "tree_nut"]
        results.append(("06_allergen_normalization", "PASS"))

        # 7. Fresh isolated user creation on repeated identical requests
        r_dup1 = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Delhi"})
        r_dup2 = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Delhi"})
        assert r_dup1.status_code == 200 and r_dup2.status_code == 200
        u_dup1, _, c_dup1 = track_token_user(r_dup1.json()["token"])
        u_dup2, _, c_dup2 = track_token_user(r_dup2.json()["token"])
        assert u_dup1.id != u_dup2.id
        assert c_dup1.id != c_dup2.id
        results.append(("07_fresh_isolated_eval_users", "PASS"))

        # 8. Empty cart creation verified
        assert cart1.user_id == user1.id and cart1.restaurant_id is None and cart1.version == 1
        results.append(("08_empty_cart_creation", "PASS"))

        # 9. Token hash storage rather than raw token storage
        with session_factory() as db:
            raw_match = db.execute(
                select(AuthToken).where(AuthToken.token_hash == eval_token)
            ).scalar_one_or_none()
            assert raw_match is None
            assert tok1.token_hash == hash_token(eval_token)
            assert tok1.token_hash != eval_token
        results.append(("09_token_hash_only_storage", "PASS"))

        # 10. Valid token authentication
        r_prof = client.get("/api/profile", headers={"Authorization": f"Bearer {eval_token}"})
        assert r_prof.status_code == 200, r_prof.text
        assert r_prof.json()["id"] == str(user1.id)
        results.append(("10_valid_token_authentication", "PASS"))

        # 11. Missing & invalid token rejection
        r_missing = client.get("/api/profile")
        assert r_missing.status_code == 401
        assert r_missing.json()["error"]["code"] == "AUTH_REQUIRED"
        r_bad = client.get("/api/profile", headers={"Authorization": "Bearer twg_not_a_real_token"})
        assert r_bad.status_code == 401
        assert r_bad.json()["error"]["code"] == "AUTH_INVALID"
        results.append(("11_missing_and_invalid_token_rejection", "PASS"))

        # 12. Expired token rejection
        with session_factory() as db:
            t_exp = db.execute(select(AuthToken).where(AuthToken.id == tok1.id)).scalar_one()
            t_exp.expires_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()
        r_exp = client.get("/api/profile", headers={"Authorization": f"Bearer {eval_token}"})
        assert r_exp.status_code == 401
        assert r_exp.json()["error"]["code"] == "AUTH_EXPIRED"
        results.append(("12_expired_token_rejection", "PASS"))

        # 13. Revoked token rejection
        rev_token = r_dup1.json()["token"]
        r_rev_out = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {rev_token}"})
        assert r_rev_out.status_code == 200 and r_rev_out.json() == {"ok": True}
        r_rev_use = client.get("/api/profile", headers={"Authorization": f"Bearer {rev_token}"})
        assert r_rev_use.status_code == 401
        assert r_rev_use.json()["error"]["code"] == "AUTH_INVALID"
        results.append(("13_revoked_token_rejection", "PASS"))

        # 14. Successful registration
        email_a = f"alice_{uuid.uuid4().hex[:10]}@example.com"
        password_a = "AliceSecure!2026"
        r_reg = client.post(
            "/api/auth/register",
            json={
                "email": email_a,
                "password": password_a,
                "full_name": "Alice Test",
                "city": "Bengaluru",
                "address": "MG Road, Bengaluru",
                "diet": "jain",
                "allergens": ["dairy"],
                "default_budget": 600,
            },
        )
        assert r_reg.status_code == 201, r_reg.text
        tok_a = r_reg.json()["token"]
        user_a, db_tok_a, _ = track_token_user(tok_a)
        assert user_a.password_hash is not None and user_a.password_hash.startswith("$argon2id$")
        assert password_a not in user_a.password_hash
        assert db_tok_a.token_type == "session"
        assert "password_hash" not in r_reg.json()["user"]
        results.append(("14_successful_registration", "PASS"))

        # 15. Duplicate email rejection (case-insensitive)
        r_dup_email = client.post(
            "/api/auth/register",
            json={
                "email": email_a.upper(),
                "password": "AnotherPassword!2026",
                "city": "Pune",
                "diet": "veg",
            },
        )
        assert r_dup_email.status_code == 409
        assert r_dup_email.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"
        results.append(("15_duplicate_email_rejection", "PASS"))

        # 16. Successful login
        r_login = client.post(
            "/api/auth/login",
            json={"email": email_a.upper(), "password": password_a},
        )
        assert r_login.status_code == 200, r_login.text
        tok_a2 = r_login.json()["token"]
        assert tok_a2 != tok_a
        assert r_login.json()["user"]["id"] == str(user_a.id)
        results.append(("16_successful_login", "PASS"))

        # 17. Incorrect password rejection
        r_bad_pw = client.post(
            "/api/auth/login",
            json={"email": email_a, "password": "WrongPassword!"},
        )
        assert r_bad_pw.status_code == 401
        assert r_bad_pw.json()["error"]["code"] == "AUTH_INVALID"
        results.append(("17_incorrect_password_rejection", "PASS"))

        # 18. Logout and subsequent token rejection
        r_out = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok_a}"})
        assert r_out.status_code == 200
        r_after_out = client.get("/api/profile", headers={"Authorization": f"Bearer {tok_a}"})
        assert r_after_out.status_code == 401
        # Second login token remains valid (per-token revocation!)
        assert client.get("/api/profile", headers={"Authorization": f"Bearer {tok_a2}"}).status_code == 200
        results.append(("18_logout_and_subsequent_rejection", "PASS"))

        # 19. Profile isolation between two users (client-supplied user_id ignored/rejected)
        email_b = f"bob_{uuid.uuid4().hex[:10]}@example.com"
        r_reg_b = client.post(
            "/api/auth/register",
            json={
                "email": email_b,
                "password": "BobSecure!2026",
                "full_name": "Bob Test",
                "city": "Hyderabad",
                "diet": "nonveg",
                "allergens": ["shellfish"],
            },
        )
        assert r_reg_b.status_code == 201
        tok_b = r_reg_b.json()["token"]
        user_b, _, _ = track_token_user(tok_b)
        assert user_a.id != user_b.id
        assert client.get("/api/profile", headers={"Authorization": f"Bearer {tok_b}"}).json()["id"] == str(user_b.id)
        # Attempt to pass Alice's user_id in PATCH body -> forbidden extra field
        r_idor = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_b}"},
            json={"user_id": str(user_a.id), "diet": "veg"},
        )
        assert r_idor.status_code == 422
        assert r_idor.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("19_profile_isolation_between_users", "PASS"))

        # 20. Profile update persistence + profile_version bump + confirmation invalidation
        with session_factory() as db:
            conf = OrderConfirmation(
                confirmation_hash=hash_token(f"cfm_test_{uuid.uuid4().hex}"),
                user_id=user_a.id,
                restaurant_id="R001",
                cart_version=1,
                profile_version=user_a.profile_version,
                snapshot_hash="0" * 64,
                address_source="profile",
                delivery_address=user_a.address,
                delivery_lat=user_a.lat,
                delivery_lng=user_a.lng,
                subtotal_amount=343,
                delivery_fee=0,
                tax_amount=0,
                total_amount=343,
                eta_minutes=20,
                items_snapshot=[],
                requires_high_value_confirm=False,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            db.add(conf)
            db.commit()
            conf_id = conf.id

        r_patch = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_a2}"},
            json={"diet": "veg", "allergens": ["Dairy", "Peanut"], "city": "Chennai", "default_budget": 900},
        )
        assert r_patch.status_code == 200, r_patch.text
        updated = r_patch.json()
        assert updated["diet"] == "veg"
        assert updated["allergens"] == ["dairy", "peanut"]
        assert updated["city"] == "Chennai"
        assert updated["default_budget"] == 900
        assert updated["profile_version"] == 2
        # Persists on subsequent GET
        r_get_again = client.get("/api/profile", headers={"Authorization": f"Bearer {tok_a2}"})
        assert r_get_again.status_code == 200
        assert r_get_again.json()["profile_version"] == 2
        # Confirmation was invalidated immediately
        with session_factory() as db:
            conf_after = db.execute(
                select(OrderConfirmation).where(OrderConfirmation.id == conf_id)
            ).scalar_one()
            assert conf_after.invalidated_at is not None
            assert conf_after.invalidation_reason == "PROFILE_CHANGED"
        # Bob's profile remains completely untouched
        r_bob_after = client.get("/api/profile", headers={"Authorization": f"Bearer {tok_b}"})
        assert r_bob_after.json()["diet"] == "nonveg"
        assert r_bob_after.json()["city"] == "Hyderabad"
        results.append(("20_profile_update_persistence_and_confirmation_invalidation", "PASS"))

        # 21. Changing city without coordinates updates lat/lng to new city's centroid
        chennai_lat, chennai_lng = get_city_centroid("Chennai")
        assert updated["lat"] == chennai_lat
        assert updated["lng"] == chennai_lng
        pune_lat, pune_lng = get_city_centroid("Pune")
        r_city_centroid = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_a2}"},
            json={"city": "Pune"},
        )
        assert r_city_centroid.status_code == 200, r_city_centroid.text
        c_data = r_city_centroid.json()
        assert c_data["city"] == "Pune"
        assert c_data["lat"] == pune_lat
        assert c_data["lng"] == pune_lng
        assert c_data["profile_version"] == 3
        results.append(("21_city_change_without_coords_updates_to_centroid", "PASS"))

        # 22. Changing city with custom coordinates preserves the supplied coordinates
        custom_lat, custom_lng = 19.1234, 72.8321
        r_city_custom = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_a2}"},
            json={"city": "Mumbai", "lat": custom_lat, "lng": custom_lng},
        )
        assert r_city_custom.status_code == 200, r_city_custom.text
        cc_data = r_city_custom.json()
        assert cc_data["city"] == "Mumbai"
        assert cc_data["lat"] == custom_lat
        assert cc_data["lng"] == custom_lng
        assert cc_data["profile_version"] == 4
        results.append(("22_city_change_with_custom_coords_preserves_supplied", "PASS"))

        # 23. Changing only the address leaves existing coordinates unchanged
        r_addr_only = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_a2}"},
            json={"address": "Bandra West, Mumbai"},
        )
        assert r_addr_only.status_code == 200, r_addr_only.text
        a_data = r_addr_only.json()
        assert a_data["address"] == "Bandra West, Mumbai"
        assert a_data["city"] == "Mumbai"
        assert a_data["lat"] == custom_lat
        assert a_data["lng"] == custom_lng
        assert a_data["profile_version"] == 5
        results.append(("23_address_only_change_preserves_coords", "PASS"))

        # 24. Supplying only latitude returns HTTP 422
        r_lat_only = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_a2}"},
            json={"city": "Delhi", "lat": 28.6000},
        )
        assert r_lat_only.status_code == 422, r_lat_only.text
        assert r_lat_only.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("24_lat_only_returns_422", "PASS"))

        # 25. Supplying only longitude returns HTTP 422
        r_lng_only = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {tok_a2}"},
            json={"city": "Delhi", "lng": 77.2000},
        )
        assert r_lng_only.status_code == 422, r_lng_only.text
        assert r_lng_only.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("25_lng_only_returns_422", "PASS"))

        # 26. Supplying explicit null coordinates returns HTTP 422
        for null_payload in (
            {"lat": None, "lng": None},
            {"lat": None},
            {"lng": None},
            {"city": "Delhi", "lat": None, "lng": None},
        ):
            r_null = client.patch(
                "/api/profile",
                headers={"Authorization": f"Bearer {tok_a2}"},
                json=null_payload,
            )
            assert r_null.status_code == 422, f"Expected 422 for {null_payload}, got {r_null.status_code}"
            assert r_null.json()["error"]["code"] == "VALIDATION_ERROR"
        # Confirm rejected payloads did not mutate persisted profile
        r_verify_unchanged = client.get("/api/profile", headers={"Authorization": f"Bearer {tok_a2}"})
        assert r_verify_unchanged.status_code == 200
        vu = r_verify_unchanged.json()
        assert vu["city"] == "Mumbai"
        assert vu["lat"] == custom_lat
        assert vu["lng"] == custom_lng
        assert vu["profile_version"] == 5
        results.append(("26_null_coords_return_422_and_leave_profile_unchanged", "PASS"))

        return results
    finally:
        if created_user_ids:
            with session_factory() as db:
                db.execute(delete(User).where(User.id.in_(created_user_ids)))
                db.commit()


def test_auth_integration_suite() -> None:
    run_auth_integration_suite()


if __name__ == "__main__":
    for name, status in run_auth_integration_suite():
        print(f"{status}: {name}")
