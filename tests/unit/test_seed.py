from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.app.models.catalog import Dish, Restaurant
from backend.scripts import seed as seed_mod

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = REPO_ROOT / "twiggy_genie_v1"


def _make_restaurant(src: dict) -> Restaurant:
    return Restaurant(
        id=src["id"],
        name=src["name"],
        city=src["city"],
        cuisine=src["cuisine"],
        description=src["description"],
        lat=float(src["lat"]),
        lng=float(src["lng"]),
        rating=Decimal(str(src["rating"])).quantize(Decimal("0.1")),
        open_hours=src["open_hours"],
        is_open=src["is_open"],
        price_band=src["price_band"],
    )


def _make_dish(src: dict) -> Dish:
    return Dish(
        id=src["id"],
        restaurant_id=src["restaurant_id"],
        name=src["name"],
        veg_type=src["veg_type"],
        jain_friendly=src["jain_friendly"],
        spice_level=src["spice_level"],
        allergens=list(src["allergens"]),
        price=src["price"],
        prep_minutes=src["prep_minutes"],
        rating=Decimal(str(src["rating"])).quantize(Decimal("0.1")),
    )


def _mock_session_with_rows(restaurants: list[Restaurant], dishes: list[Dish]) -> MagicMock:
    sess = MagicMock()
    sess.execute.side_effect = [
        MagicMock(scalars=lambda: MagicMock(all=lambda: restaurants)),
        MagicMock(scalars=lambda: MagicMock(all=lambda: dishes)),
    ]
    return sess


def test_check_db_without_dry_run_rejected_before_db_connection(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch.object(seed_mod, "get_direct_engine") as mock_engine,
        patch.object(seed_mod, "load_and_validate_dataset") as mock_load,
    ):
        with pytest.raises(SystemExit) as exc_info:
            seed_mod.main(["--check-db"])

    assert exc_info.value.code == 2
    assert "--check-db requires --dry-run" in capsys.readouterr().err
    mock_engine.assert_not_called()
    mock_load.assert_not_called()


def test_offline_dry_run_opens_no_db_connection() -> None:
    with patch.object(seed_mod, "get_direct_engine") as mock_engine:
        code = seed_mod.main(["--dry-run"])

    assert code == 0
    mock_engine.assert_not_called()


def test_dry_run_check_db_never_calls_writes_or_manual_rollback() -> None:
    mock_engine = MagicMock()
    mock_session = _mock_session_with_rows([], [])
    mock_session.__enter__.return_value = mock_session
    mock_session.__exit__.return_value = False
    tx_ctx = MagicMock()
    tx_ctx.__enter__.return_value = None
    tx_ctx.__exit__.return_value = False
    mock_session.begin.return_value = tx_ctx

    with (
        patch.object(seed_mod, "get_direct_engine", return_value=mock_engine),
        patch.object(seed_mod, "Session", return_value=mock_session),
    ):
        code = seed_mod.main(["--dry-run", "--check-db"])

    assert code == 0
    mock_session.add_all.assert_not_called()
    mock_session.flush.assert_not_called()
    mock_session.rollback.assert_not_called()
    mock_session.begin.assert_called_once()
    mock_engine.dispose.assert_called_once()


def test_seed_session_aborts_on_restaurant_conflict() -> None:
    rests, dishes = seed_mod.load_and_validate_dataset(DATASET_DIR)
    tampered = _make_restaurant({**rests[0], "name": "TAMPERED"})
    sess = _mock_session_with_rows([tampered], [])

    with pytest.raises(seed_mod.SeedValidationError, match="restaurant:R001"):
        seed_mod.seed_session(sess, rests, dishes, dry_run=False)

    sess.add_all.assert_not_called()
    sess.flush.assert_not_called()


def test_seed_session_aborts_on_dish_allergen_conflict() -> None:
    rests, dishes = seed_mod.load_and_validate_dataset(DATASET_DIR)
    tampered = _make_dish({**dishes[0], "allergens": ["peanut"]})
    sess = _mock_session_with_rows([], [tampered])

    with pytest.raises(seed_mod.SeedValidationError, match="dish:D0001"):
        seed_mod.seed_session(sess, rests, dishes, dry_run=False)

    sess.add_all.assert_not_called()
    sess.flush.assert_not_called()


def test_seed_session_aborts_on_unexpected_extra_row() -> None:
    rests, dishes = seed_mod.load_and_validate_dataset(DATASET_DIR)
    extra = _make_restaurant({**rests[0], "id": "R999"})
    sess = _mock_session_with_rows([extra], [])

    with pytest.raises(seed_mod.SeedValidationError, match="unexpected_restaurants_in_db"):
        seed_mod.seed_session(sess, rests, dishes, dry_run=False)

    sess.add_all.assert_not_called()
    sess.flush.assert_not_called()


def test_seed_session_idempotent_when_all_rows_match() -> None:
    rests, dishes = seed_mod.load_and_validate_dataset(DATASET_DIR)
    existing_r = [_make_restaurant(r) for r in rests]
    existing_d = [_make_dish(d) for d in dishes]
    sess = _mock_session_with_rows(existing_r, existing_d)

    result = seed_mod.seed_session(sess, rests, dishes, dry_run=False)

    assert result.restaurants_inserted == 0
    assert result.restaurants_unchanged == 120
    assert result.dishes_inserted == 0
    assert result.dishes_unchanged == 3000
    assert result.conflicts == 0
    sess.add_all.assert_not_called()
    sess.flush.assert_not_called()
