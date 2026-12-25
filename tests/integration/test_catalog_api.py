from __future__ import annotations

import math
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select

from backend.app.api.deps import get_current_principal
from backend.app.core.principal import Principal
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import app
from backend.app.models.user import AuthToken, User
from backend.app.services.catalog_service import search_restaurants

CLOSED_IDS = {"R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"}
SUPPORTED_CITIES = ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune")


def run_catalog_integration_suite() -> list[tuple[str, str]]:
    """Run all 21 Phase 2C.2 catalog/menu integration checks against live Neon PostgreSQL."""
    client = TestClient(app)
    session_factory = get_session_factory()
    created_user_ids: list[uuid.UUID] = []
    results: list[tuple[str, str]] = []

    def make_eval_token(
        city: str = "Bengaluru",
        diet: str = "veg",
        allergens: list[str] | None = None,
    ) -> str:
        r = client.post(
            "/api/eval/token",
            json={"diet": diet, "allergens": allergens or [], "city": city},
        )
        assert r.status_code == 200, r.text
        tok = r.json()["token"]
        digest = hash_token(tok)
        with session_factory() as db:
            uid = db.execute(
                select(AuthToken.user_id).where(AuthToken.token_hash == digest)
            ).scalar_one()
            created_user_ids.append(uid)
        return tok

    try:
        tok_blr = make_eval_token(city="Bengaluru", diet="veg")
        headers = {"Authorization": f"Bearer {tok_blr}"}

        # 1. Search each of the six supported cities (also verifies default city = profile city)
        r_default = client.get("/api/restaurants", headers=headers)
        assert r_default.status_code == 200, r_default.text
        assert r_default.json()["city_used"] == "Bengaluru"
        all_returned_ids: set[str] = set()
        for city in SUPPORTED_CITIES:
            rc = client.get("/api/restaurants", headers=headers, params={"city": city, "page_size": 50})
            assert rc.status_code == 200, rc.text
            body = rc.json()
            assert body["city_used"] == city
            assert body["total"] > 0
            assert len(body["items"]) == body["total"]
            for item in body["items"]:
                assert item["city"] == city
                assert item["is_open"] is True
                all_returned_ids.add(item["id"])
        results.append(("01_search_all_six_cities_and_default", "PASS"))

        # 2. Cuisine filtering (case + whitespace)
        r_cuis = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "cuisine": "  south indian  "},
        )
        assert r_cuis.status_code == 200, r_cuis.text
        cuis_items = r_cuis.json()["items"]
        assert len(cuis_items) > 0
        assert all(i["cuisine"] == "South Indian" for i in cuis_items)
        results.append(("02_cuisine_filtering_case_and_whitespace", "PASS"))

        # 3. Vegetarian availability filtering
        r_veg = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "veg_only": "true", "page_size": 50},
        )
        assert r_veg.status_code == 200, r_veg.text
        veg_items = r_veg.json()["items"]
        assert len(veg_items) > 0
        assert all(i["has_veg_dish"] is True for i in veg_items)
        results.append(("03_veg_only_availability_filtering", "PASS"))

        # 4. Maximum price filtering (at least one dish <= max_price)
        r_price = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "max_price": 150, "page_size": 50},
        )
        assert r_price.status_code == 200, r_price.text
        price_items = r_price.json()["items"]
        assert len(price_items) > 0
        assert all(i["min_price"] <= 150 for i in price_items)
        results.append(("04_max_price_filtering", "PASS"))

        # 5. Minimum rating filtering
        r_rating = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "min_rating": 4.2, "page_size": 50},
        )
        assert r_rating.status_code == 200, r_rating.text
        rating_items = r_rating.json()["items"]
        assert len(rating_items) > 0
        assert all(i["rating"] >= 4.2 for i in rating_items)
        results.append(("05_min_rating_filtering", "PASS"))

        # 6. Maximum ETA filtering
        r_eta = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "max_eta": 50, "page_size": 50},
        )
        assert r_eta.status_code == 200, r_eta.text
        eta_items = r_eta.json()["items"]
        assert len(eta_items) > 0
        assert all(
            i["estimated_eta_minutes"] is not None and i["estimated_eta_minutes"] <= 50
            for i in eta_items
        )
        results.append(("06_max_eta_filtering", "PASS"))

        # 7. Combined filters + pagination metadata
        r_combo = client.get(
            "/api/restaurants",
            headers=headers,
            params={
                "city": "Bengaluru",
                "cuisine": "South Indian",
                "veg_only": "true",
                "max_price": 350,
                "min_rating": 4.0,
                "max_eta": 90,
                "page": 1,
                "page_size": 2,
            },
        )
        assert r_combo.status_code == 200, r_combo.text
        combo_body = r_combo.json()
        assert combo_body["page"] == 1 and combo_body["page_size"] == 2
        assert len(combo_body["items"]) <= 2
        assert all(
            i["cuisine"] == "South Indian"
            and i["has_veg_dish"] is True
            and i["min_price"] <= 350
            and i["rating"] >= 4.0
            and i["estimated_eta_minutes"] <= 90
            for i in combo_body["items"]
        )
        results.append(("07_combined_filters_and_pagination", "PASS"))

        # 8. No matching results
        r_empty = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "cuisine": "Martian Cuisine"},
        )
        assert r_empty.status_code == 200, r_empty.text
        empty_body = r_empty.json()
        assert empty_body["total"] == 0
        assert empty_body["total_pages"] == 0
        assert empty_body["items"] == []
        results.append(("08_no_matching_results", "PASS"))

        # 9. Closed restaurants excluded from orderable search across ALL 6 cities
        assert all_returned_ids.isdisjoint(CLOSED_IDS), f"Closed restaurant leaked: {all_returned_ids & CLOSED_IDS}"
        # Explicitly verify total open restaurants across 6 cities == 111
        assert len(all_returned_ids) == 111
        results.append(("09_closed_restaurants_excluded", "PASS"))

        # 10. No duplicate restaurant results
        blr_ids = [i["id"] for i in r_default.json()["items"]]
        assert len(blr_ids) == len(set(blr_ids))
        results.append(("10_no_duplicate_restaurants", "PASS"))

        # 11. Invalid city rejected
        r_bad_city = client.get("/api/restaurants", headers=headers, params={"city": "Kolkata"})
        assert r_bad_city.status_code == 422
        assert r_bad_city.json()["error"]["code"] == "VALIDATION_ERROR"
        results.append(("11_invalid_city_rejected", "PASS"))

        # 12. Invalid pagination rejected
        for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}, {"min_rating": 5.5}, {"max_price": 0}):
            rp = client.get("/api/restaurants", headers=headers, params=params)
            assert rp.status_code == 422, f"Expected 422 for {params}, got {rp.status_code}"
        results.append(("12_invalid_pagination_and_bounds_rejected", "PASS"))

        # 13. Missing authentication rejected on restaurant search
        assert client.get("/api/restaurants").status_code == 401
        results.append(("13_search_missing_auth_rejected", "PASS"))

        # 14–18. Menu retrieval: R001, restaurant association, dish IDs, duplicate names, attributes
        r_menu = client.get("/api/restaurants/R001/menu", headers=headers)
        assert r_menu.status_code == 200, r_menu.text
        m_body = r_menu.json()
        assert m_body["restaurant"]["id"] == "R001"
        assert m_body["restaurant"]["name"] == "Chaat Hub 1"
        assert m_body["restaurant"]["city"] == "Bengaluru"
        assert m_body["restaurant"]["is_open"] is True
        assert m_body["restaurant"]["orderable"] is True
        assert m_body["total_dishes"] == 25
        assert len(m_body["dishes"]) == 25
        results.append(("14_existing_restaurant_menu_retrieval", "PASS"))

        assert all(d["restaurant_id"] == "R001" for d in m_body["dishes"])
        results.append(("15_correct_restaurant_association", "PASS"))

        dish_ids = [d["id"] for d in m_body["dishes"]]
        assert "D0001" in dish_ids and len(dish_ids) == len(set(dish_ids))
        results.append(("16_dish_ids_preserved_and_unique", "PASS"))

        dish_names = [d["name"] for d in m_body["dishes"]]
        assert len(dish_names) > len(set(dish_names)), "Expected duplicate dish names preserved in R001"
        results.append(("17_duplicate_dish_names_preserved", "PASS"))

        d0001 = next(d for d in m_body["dishes"] if d["id"] == "D0001")
        assert d0001["name"] == "Mysore Masala Dosa"
        assert d0001["veg_type"] == "veg"
        assert d0001["jain_friendly"] is False
        assert d0001["spice_level"] == 4
        assert d0001["allergens"] == []
        assert d0001["price"] == 343
        assert d0001["prep_minutes"] == 10
        assert d0001["estimated_eta_minutes"] is not None and d0001["estimated_eta_minutes"] >= 10
        assert "description" not in d0001  # No invented dish description column
        results.append(("18_actual_dish_attributes_returned", "PASS"))

        # 19. Unknown restaurant returns 404 RESOURCE_NOT_FOUND
        r_404 = client.get("/api/restaurants/R999/menu", headers=headers)
        assert r_404.status_code == 404
        assert r_404.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
        results.append(("19_unknown_restaurant_returns_404", "PASS"))

        # 20. Closed restaurant menu clearly indicates closed status
        r_closed = client.get("/api/restaurants/R013/menu", headers=headers)
        assert r_closed.status_code == 200, r_closed.text
        c_body = r_closed.json()
        assert c_body["restaurant"]["id"] == "R013"
        assert c_body["restaurant"]["is_open"] is False
        assert c_body["restaurant"]["orderable"] is False
        assert c_body["restaurant"]["status_note"] is not None
        assert c_body["total_dishes"] == 25
        results.append(("20_closed_restaurant_menu_shows_closed", "PASS"))

        # 21. Missing authentication rejected on menu endpoint
        assert client.get("/api/restaurants/R001/menu").status_code == 401
        results.append(("21_menu_missing_auth_rejected", "PASS"))

        # 22. Unavailable ETA filtering (authenticated principal without delivery coordinates)
        with session_factory() as db:
            tok_row, user_row = db.execute(
                select(AuthToken, User)
                .join(User, User.id == AuthToken.user_id)
                .where(AuthToken.token_hash == hash_token(tok_blr))
            ).one()
            no_coords_principal = Principal(
                user_id=user_row.id,
                token_id=tok_row.id,
                token_type=tok_row.token_type,
                email=user_row.email,
                full_name=user_row.full_name,
                city=user_row.city,
                address=user_row.address,
                lat=None,  # type: ignore[arg-type]
                lng=None,  # type: ignore[arg-type]
                diet=user_row.diet,
                allergens=tuple(user_row.allergens or ()),
                default_budget=user_row.default_budget,
                profile_version=user_row.profile_version,
                is_eval_user=user_row.is_eval_user,
            )

        app.dependency_overrides[get_current_principal] = lambda: no_coords_principal
        try:
            r_no_coord_normal = client.get("/api/restaurants", headers=headers, params={"city": "Bengaluru"})
            assert r_no_coord_normal.status_code == 200, r_no_coord_normal.text
            nc_body = r_no_coord_normal.json()
            assert nc_body["total"] == 18  # 20 Bengaluru - 2 closed (R013, R091)
            assert all(
                item["estimated_eta_minutes"] is None
                and item["eta_unavailable_reason"] == "USER_COORDINATES_MISSING"
                for item in nc_body["items"]
            )

            r_no_coord_max_eta = client.get(
                "/api/restaurants",
                headers=headers,
                params={"city": "Bengaluru", "max_eta": 60},
            )
            assert r_no_coord_max_eta.status_code == 200, r_no_coord_max_eta.text
            nc_filtered = r_no_coord_max_eta.json()
            assert nc_filtered["total"] == 0
            assert nc_filtered["items"] == []
            assert nc_filtered["total_pages"] == 0
        finally:
            app.dependency_overrides.pop(get_current_principal, None)
        results.append(("22_unavailable_eta_excluded_by_max_eta", "PASS"))

        # 23. Pagination consistency & deterministic ordering
        r_p1 = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "page": 1, "page_size": 5},
        )
        r_p2 = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "page": 2, "page_size": 5},
        )
        r_p1_repeat = client.get(
            "/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "page": 1, "page_size": 5},
        )
        assert r_p1.status_code == 200 and r_p2.status_code == 200 and r_p1_repeat.status_code == 200
        p1, p2, p1r = r_p1.json(), r_p2.json(), r_p1_repeat.json()
        assert p1["total"] == 18 and p2["total"] == 18
        assert p1["total_pages"] == 4 and p2["total_pages"] == 4
        assert p1["page_size"] == 5 and p2["page_size"] == 5
        assert len(p1["items"]) == 5 and len(p2["items"]) == 5
        p1_ids = [i["id"] for i in p1["items"]]
        p2_ids = [i["id"] for i in p2["items"]]
        assert set(p1_ids).isdisjoint(set(p2_ids))
        assert p1_ids == [i["id"] for i in p1r["items"]]
        # Verify deterministic sort order: rating DESC, id ASC
        combined_order = [(i["rating"], i["id"]) for i in p1["items"] + p2["items"]]
        assert combined_order == sorted(combined_order, key=lambda x: (-x[0], x[1]))
        results.append(("23_pagination_consistency_and_determinism", "PASS"))

        # 24. Bengaluru qualifying-dish ETA: veg, max_price=300, max_eta=30 -> 14 restaurants, 95 dishes
        r_qual = client.get(
            "/api/restaurants",
            headers=headers,
            params={
                "city": "Bengaluru",
                "veg_only": "true",
                "max_price": 300,
                "max_eta": 30,
                "page_size": 50,
            },
        )
        assert r_qual.status_code == 200, r_qual.text
        qual_body = r_qual.json()
        assert "fastest_qualifying_dish" in qual_body["eta_basis"]
        assert qual_body["total"] == 14, f"Expected 14 restaurants, got {qual_body['total']}"
        qual_items = qual_body["items"]
        assert sum(i["qualifying_dish_count"] for i in qual_items) == 95
        qual_order = [(i["rating"], i["id"]) for i in qual_items]
        assert qual_order == sorted(qual_order, key=lambda x: (-x[0], x[1]))
        assert all(i["id"] not in CLOSED_IDS for i in qual_items)
        assert all(
            i["estimated_eta_minutes"] is not None
            and i["estimated_eta_minutes"] <= 30
            and i["min_qualifying_prep_minutes"] is not None
            and i["min_qualifying_prep_minutes"] <= i["max_prep_minutes"]
            and i["qualifying_dish_count"] >= 1
            for i in qual_items
        )
        # Spot-check R085 fastest qualifying dish matches get_menu ETA calculation.
        r085 = next(i for i in qual_items if i["id"] == "R085")
        assert r085["min_qualifying_prep_minutes"] == 12
        assert r085["estimated_eta_minutes"] == 17
        assert r085["qualifying_dish_count"] == 10
        r085_menu = client.get("/api/restaurants/R085/menu", headers=headers).json()
        r085_fast_dishes = [
            d
            for d in r085_menu["dishes"]
            if d["veg_type"] == "veg"
            and d["price"] <= 300
            and d["estimated_eta_minutes"] is not None
            and d["estimated_eta_minutes"] <= 30
        ]
        assert len(r085_fast_dishes) == 10
        assert min(d["prep_minutes"] for d in r085_fast_dishes) == 12
        assert min(d["estimated_eta_minutes"] for d in r085_fast_dishes) == 17
        results.append(("24_bengaluru_qualifying_dish_eta_14_and_95", "PASS"))

        # 25. Peanut allergen and alias filtering (excludes R061, shifts R109 20m -> 22m)
        for alg_list in (["peanut"], ["Peanuts"]):
            tok_peanut = make_eval_token(city="Bengaluru", diet="veg", allergens=alg_list)
            h_peanut = {"Authorization": f"Bearer {tok_peanut}"}
            r_peanut = client.get(
                "/api/restaurants",
                headers=h_peanut,
                params={
                    "city": "Bengaluru",
                    "veg_only": "true",
                    "max_price": 300,
                    "max_eta": 30,
                    "page_size": 50,
                },
            )
            assert r_peanut.status_code == 200, r_peanut.text
            p_items = r_peanut.json()["items"]
            assert len(p_items) == 13, f"Expected 13 restaurants for {alg_list}, got {len(p_items)}"
            p_ids = {i["id"] for i in p_items}
            assert "R061" not in p_ids
            r109 = next(i for i in p_items if i["id"] == "R109")
            assert r109["min_qualifying_prep_minutes"] == 12
            assert r109["estimated_eta_minutes"] == 22
        results.append(("25_peanut_allergen_and_alias_filtering", "PASS"))

        # 26. Jain restriction & egg fail-safe filtering
        tok_jain = make_eval_token(city="Bengaluru", diet="jain")
        h_jain = {"Authorization": f"Bearer {tok_jain}"}
        r_jain = client.get(
            "/api/restaurants",
            headers=h_jain,
            params={"city": "Bengaluru", "page_size": 50},
        )
        assert r_jain.status_code == 200, r_jain.text
        for item in r_jain.json()["items"]:
            menu = client.get(f"/api/restaurants/{item['id']}/menu", headers=h_jain).json()
            jain_dishes = [
                d for d in menu["dishes"] if d["veg_type"] == "veg" and d["jain_friendly"] is True
            ]
            assert len(jain_dishes) == item["qualifying_dish_count"]
            assert min(d["prep_minutes"] for d in jain_dishes) == item["min_qualifying_prep_minutes"]

        tok_egg_alg = make_eval_token(city="Bengaluru", diet="eggetarian", allergens=["egg"])
        h_egg_alg = {"Authorization": f"Bearer {tok_egg_alg}"}
        r_egg_alg = client.get(
            "/api/restaurants",
            headers=h_egg_alg,
            params={"city": "Bengaluru", "max_eta": 40, "page_size": 50},
        )
        assert r_egg_alg.status_code == 200, r_egg_alg.text
        for item in r_egg_alg.json()["items"][:5]:
            menu = client.get(f"/api/restaurants/{item['id']}/menu", headers=h_egg_alg).json()
            safe_dishes = [
                d
                for d in menu["dishes"]
                if d["veg_type"] == "veg"
                and "egg" not in d["allergens"]
                and d["estimated_eta_minutes"] is not None
                and d["estimated_eta_minutes"] <= 40
            ]
            assert len(safe_dishes) == item["qualifying_dish_count"]
            assert min(d["prep_minutes"] for d in safe_dishes) == item["min_qualifying_prep_minutes"]
        results.append(("26_jain_and_egg_failsafe_filtering", "PASS"))

        # 27. Fail-closed on invalid/malformed safety profile
        with session_factory() as db:
            tok_row, user_row = db.execute(
                select(AuthToken, User)
                .join(User, User.id == AuthToken.user_id)
                .where(AuthToken.token_hash == hash_token(tok_blr))
            ).one()
            bad_diet_principal = Principal(
                user_id=user_row.id,
                token_id=tok_row.id,
                token_type=tok_row.token_type,
                email=user_row.email,
                full_name=user_row.full_name,
                city=user_row.city,
                address=user_row.address,
                lat=user_row.lat,
                lng=user_row.lng,
                diet="raw_vegan",  # invalid
                allergens=(),
                default_budget=user_row.default_budget,
                profile_version=user_row.profile_version,
                is_eval_user=user_row.is_eval_user,
            )
        app.dependency_overrides[get_current_principal] = lambda: bad_diet_principal
        try:
            r_bad = client.get("/api/restaurants", headers=headers, params={"city": "Bengaluru"})
            assert r_bad.status_code == 200, r_bad.text
            assert r_bad.json()["total"] == 0
            assert r_bad.json()["items"] == []
        finally:
            app.dependency_overrides.pop(get_current_principal, None)
        # Print-safe malformed allergens fail-closed verification too.
        with session_factory() as db:
            tok_row, user_row = db.execute(
                select(AuthToken, User)
                .join(User, User.id == AuthToken.user_id)
                .where(AuthToken.token_hash == hash_token(tok_blr))
            ).one()
            bad_alg_principal = Principal(
                user_id=user_row.id,
                token_id=tok_row.id,
                token_type=tok_row.token_type,
                email=user_row.email,
                full_name=user_row.full_name,
                city=user_row.city,
                address=user_row.address,
                lat=user_row.lat,
                lng=user_row.lng,
                diet=user_row.diet,
                allergens=("bad", 123),  # type: ignore[arg-type]
                default_budget=user_row.default_budget,
                profile_version=user_row.profile_version,
                is_eval_user=user_row.is_eval_user,
            )
        app.dependency_overrides[get_current_principal] = lambda: bad_alg_principal
        try:
            r_bad_alg = client.get("/api/restaurants", headers=headers, params={"city": "Bengaluru"})
            assert r_bad_alg.status_code == 200, r_bad_alg.text
            assert r_bad_alg.json()["total"] == 0
            assert r_bad_alg.json()["items"] == []
        finally:
            app.dependency_overrides.pop(get_current_principal, None)
        results.append(("27_fail_closed_invalid_safety_profile", "PASS"))

        # 28. Single SQL query assertion (no N+1)
        with session_factory() as db:
            tok_row, user_row = db.execute(
                select(AuthToken, User)
                .join(User, User.id == AuthToken.user_id)
                .where(AuthToken.token_hash == hash_token(tok_blr))
            ).one()
            blr_principal = Principal(
                user_id=user_row.id,
                token_id=tok_row.id,
                token_type=tok_row.token_type,
                email=user_row.email,
                full_name=user_row.full_name,
                city=user_row.city,
                address=user_row.address,
                lat=user_row.lat,
                lng=user_row.lng,
                diet=user_row.diet,
                allergens=tuple(user_row.allergens or ()),
                default_budget=user_row.default_budget,
                profile_version=user_row.profile_version,
                is_eval_user=user_row.is_eval_user,
            )
            executed_selects: list[str] = []

            def _count_queries(_conn, _cursor, statement, _params, _ctx, _executemany):
                if statement.lstrip().upper().startswith("SELECT"):
                    executed_selects.append(statement)

            bind = db.get_bind()
            event.listen(bind, "before_cursor_execute", _count_queries)
            try:
                res = search_restaurants(
                    db,
                    blr_principal,
                    city="Bengaluru",
                    veg_only=True,
                    max_price=300,
                    max_eta=30,
                    page_size=50,
                )
            finally:
                event.remove(bind, "before_cursor_execute", _count_queries)
            assert res.total == 14
            assert len(executed_selects) == 1, f"Expected 1 SELECT, got {len(executed_selects)}"
        results.append(("28_single_sql_query_no_n_plus_1", "PASS"))

        # 29. Cart and order preview ETA still use MAX(prep_minutes) across selected dishes
        r085_dishes = sorted(
            [d for d in r085_menu["dishes"] if d["veg_type"] == "veg"],
            key=lambda d: d["prep_minutes"],
        )
        fast_dish = r085_dishes[0]
        slow_dish = r085_dishes[-1]
        assert fast_dish["prep_minutes"] < slow_dish["prep_minutes"]
        assert client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": fast_dish["id"], "quantity": 1},
        ).status_code == 200
        cart_resp = client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": slow_dish["id"], "quantity": 1},
        )
        assert cart_resp.status_code == 200, cart_resp.text
        cart_body = cart_resp.json()
        assert cart_body["max_prep_minutes"] == slow_dish["prep_minutes"]
        expected_cart_eta = math.ceil(
            slow_dish["prep_minutes"] + r085_menu["restaurant"]["estimated_travel_minutes"]
        )
        # Allow +/-1 min tolerance if rounded travel differs slightly from unrounded raw travel.
        assert abs(cart_body["estimated_eta_minutes"] - expected_cart_eta) <= 1
        assert cart_body["estimated_eta_minutes"] > r085["estimated_eta_minutes"]

        preview_resp = client.post("/api/orders/preview", headers=headers, json={})
        assert preview_resp.status_code == 200, preview_resp.text
        pv_body = preview_resp.json()
        assert pv_body["prep_minutes"] == slow_dish["prep_minutes"]
        assert pv_body["eta_minutes"] == cart_body["estimated_eta_minutes"]
        results.append(("29_cart_and_order_eta_uses_max_prep", "PASS"))

        return results
    finally:
        if created_user_ids:
            with session_factory() as db:
                db.execute(delete(User).where(User.id.in_(created_user_ids)))
                db.commit()


def test_catalog_integration_suite() -> None:
    run_catalog_integration_suite()


if __name__ == "__main__":
    for name, status in run_catalog_integration_suite():
        print(f"{status}: {name}")
