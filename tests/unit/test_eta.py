from __future__ import annotations

import math

from backend.app.core.geo import (
    calculate_eta_minutes,
    calculate_travel_minutes,
    haversine_distance_km,
)


def test_eta_includes_preparation_time() -> None:
    # Same origin and destination -> 0 km -> 0 travel minutes -> ETA == prep_minutes
    dist, travel, eta, reason = calculate_eta_minutes(
        preparation_minutes=18,
        origin_lat=12.9715,
        origin_lng=77.5877,
        dest_lat=12.9715,
        dest_lng=77.5877,
        travel_speed_kmh=25.0,
    )
    assert reason is None
    assert dist == 0.0
    assert travel == 0.0
    assert eta == 18


def test_distance_increases_travel_time_and_eta() -> None:
    _, travel_near, eta_near, _ = calculate_eta_minutes(
        preparation_minutes=15,
        origin_lat=12.9715,
        origin_lng=77.5877,
        dest_lat=12.9815,
        dest_lng=77.5877,
        travel_speed_kmh=25.0,
    )
    _, travel_far, eta_far, _ = calculate_eta_minutes(
        preparation_minutes=15,
        origin_lat=12.9715,
        origin_lng=77.5877,
        dest_lat=13.0715,
        dest_lng=77.5877,
        travel_speed_kmh=25.0,
    )
    assert travel_near is not None and travel_far is not None
    assert eta_near is not None and eta_far is not None
    assert travel_far > travel_near
    assert eta_far > eta_near


def test_known_coordinates_haversine_and_eta() -> None:
    # Bengaluru MG Road-ish (12.9715, 77.5877) -> R001 (13.04221, 77.61355)
    dist_km = haversine_distance_km(12.9715, 77.5877, 13.04221, 77.61355)
    assert dist_km is not None
    # Analytical check: ~8.34 km straight line
    assert 8.0 <= dist_km <= 8.7
    travel_min = calculate_travel_minutes(dist_km, travel_speed_kmh=25.0)
    assert travel_min is not None
    assert math.isclose(travel_min, dist_km / 25.0 * 60.0, rel_tol=1e-9)

    out_dist, out_travel, out_eta, reason = calculate_eta_minutes(
        preparation_minutes=30,
        origin_lat=12.9715,
        origin_lng=77.5877,
        dest_lat=13.04221,
        dest_lng=77.61355,
        travel_speed_kmh=25.0,
    )
    assert reason is None
    assert out_dist == round(dist_km, 2)
    assert out_travel == round(travel_min, 2)
    assert out_eta == math.ceil(30 + travel_min)


def test_missing_or_invalid_coordinates_handled_safely() -> None:
    for origin_lat, origin_lng, expected_reason in [
        (None, 77.5877, "USER_COORDINATES_MISSING"),
        (12.9715, None, "USER_COORDINATES_MISSING"),
        (float("nan"), 77.5877, "USER_COORDINATES_MISSING"),
        (float("inf"), 77.5877, "USER_COORDINATES_MISSING"),
        (95.0, 77.5877, "USER_COORDINATES_MISSING"),
    ]:
        dist, travel, eta, reason = calculate_eta_minutes(
            preparation_minutes=20,
            origin_lat=origin_lat,
            origin_lng=origin_lng,
            dest_lat=13.0,
            dest_lng=77.6,
        )
        assert (dist, travel, eta) == (None, None, None)
        assert reason == expected_reason

    dist, travel, eta, reason = calculate_eta_minutes(
        preparation_minutes=20,
        origin_lat=12.9715,
        origin_lng=77.5877,
        dest_lat=None,
        dest_lng=77.6,
    )
    assert (dist, travel, eta) == (None, None, None)
    assert reason == "RESTAURANT_COORDINATES_MISSING"


def test_eta_rounds_up_with_ceil() -> None:
    # 0.01 deg latitude ~= 1.11195 km -> at 60 km/h -> 1.11195 min -> ceil(10 + 1.11195) = 12
    dist, travel, eta, reason = calculate_eta_minutes(
        preparation_minutes=10,
        origin_lat=12.0,
        origin_lng=77.0,
        dest_lat=12.01,
        dest_lng=77.0,
        travel_speed_kmh=60.0,
    )
    assert reason is None
    assert dist is not None and travel is not None
    assert 1.0 < travel < 1.2
    assert eta == 12


def test_invalid_preparation_time_returns_unavailable() -> None:
    for bad_prep in (
        None,
        True,
        False,
        -1,
        -15.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        "20",
        object(),
    ):
        dist, travel, eta, reason = calculate_eta_minutes(
            preparation_minutes=bad_prep,  # type: ignore[arg-type]
            origin_lat=12.9715,
            origin_lng=77.5877,
            dest_lat=13.0,
            dest_lng=77.6,
            travel_speed_kmh=25.0,
        )
        assert (dist, travel, eta) == (None, None, None)
        assert reason == "PREPARATION_TIME_UNAVAILABLE"


def test_invalid_travel_speed_returns_unavailable() -> None:
    for bad_speed in (0, 0.0, -10, -25.5, float("nan"), float("inf"), float("-inf"), True, "25"):
        assert (
            calculate_travel_minutes(5.0, travel_speed_kmh=bad_speed)  # type: ignore[arg-type]
            is None
        )
        dist, travel, eta, reason = calculate_eta_minutes(
            preparation_minutes=15,
            origin_lat=12.9715,
            origin_lng=77.5877,
            dest_lat=13.0,
            dest_lng=77.6,
            travel_speed_kmh=bad_speed,  # type: ignore[arg-type]
        )
        assert (dist, travel, eta) == (None, None, None)
        assert reason == "INVALID_ETA_INPUT"


if __name__ == "__main__":
    for _name in (
        "test_eta_includes_preparation_time",
        "test_distance_increases_travel_time_and_eta",
        "test_known_coordinates_haversine_and_eta",
        "test_missing_or_invalid_coordinates_handled_safely",
        "test_eta_rounds_up_with_ceil",
        "test_invalid_preparation_time_returns_unavailable",
        "test_invalid_travel_speed_returns_unavailable",
    ):
        globals()[_name]()
        print(f"PASS: {_name}")
