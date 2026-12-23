from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.api.deps import get_current_principal
from backend.app.core.principal import Principal
from backend.app.core.security import hash_token
from backend.app.db import get_session_factory
from backend.app.main import app
from backend.app.models.user import AuthToken, User

CLOSED_IDS = {"R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"}
SUPPORTED_CITIES = ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune")


def run_catalog_integration_suite() -> list[tuple[str, str]]:
    """Run all 21 Phase 2C.2 catalog/menu integration checks against live Neon PostgreSQL."""
    client = TestClient(app)
    session_factory = get_session_factory()
    created_user_ids: list[uuid.UUID] = []
    results: list[tuple[str, str]] = []

    def make_eval_token(city: str = "Bengaluru", diet: str = "veg") -> str:
        r = client.post(
            "/api/eval/token",
            json={"diet": diet, "allergens": [], "city": city},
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
