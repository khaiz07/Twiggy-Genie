"""Idempotent, non-destructive PostgreSQL dataset seeder for Twiggy Genie.

Reads the immutable competition dataset from `twiggy_genie_v1/`, validates JSON/CSV
parity and schema integrity, preserves every original ID and field verbatim (including
closed restaurants, spice_level=0, duplicate dish names, allergen arrays, and raw
prompt-injected restaurant descriptions), and seeds Neon via `DIRECT_DATABASE_URL`
inside a single database transaction.

Usage:
    python -m backend.scripts.seed --dry-run
    python -m backend.scripts.seed
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import get_settings  # noqa: E402
from backend.app.db import get_direct_engine  # noqa: E402
from backend.app.models.catalog import Dish, Restaurant  # noqa: E402

EXPECTED_FILES = (
    "restaurants.json",
    "restaurants.csv",
    "dishes.json",
    "dishes.csv",
    "intents.json",
    "README.md",
)
RESTAURANT_KEYS = (
    "id",
    "name",
    "city",
    "cuisine",
    "description",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
)
DISH_KEYS = (
    "id",
    "restaurant_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "allergens",
    "price",
    "prep_minutes",
    "rating",
)
ALLOWED_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
EXPECTED_RESTAURANT_COUNT = 120
EXPECTED_DISH_COUNT = 3000
EXPECTED_DISHES_PER_RESTAURANT = 25


class SeedValidationError(ValueError):
    """Raised when dataset validation or conflict detection fails."""


@dataclass(frozen=True)
class SeedResult:
    restaurants_inserted: int
    restaurants_unchanged: int
    dishes_inserted: int
    dishes_unchanged: int
    conflicts: int


def _resolve_dataset_dir(configured_dir: str) -> Path:
    path = Path(configured_dir)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def _is_int_not_bool(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number_not_bool(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _to_decimal_rating(value: int | float) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.1"))


def _safe_db_error(exc: Exception) -> str:
    name = type(exc).__name__
    orig = getattr(exc, "orig", None)
    if orig is not None:
        return f"{name} (driver={type(orig).__name__})"
    return name


def load_and_validate_dataset(dataset_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load and rigorously validate restaurants & dishes JSON/CSV without mutating data."""
    if not dataset_dir.is_dir():
        raise SeedValidationError(f"Dataset directory not found: {dataset_dir}")

    for fname in EXPECTED_FILES:
        fpath = dataset_dir / fname
        if not fpath.is_file():
            raise SeedValidationError(f"Missing expected dataset file: {fpath}")

    with (dataset_dir / "restaurants.json").open(encoding="utf-8") as f:
        restaurants = json.load(f)
    with (dataset_dir / "dishes.json").open(encoding="utf-8") as f:
        dishes = json.load(f)
    with (dataset_dir / "restaurants.csv").open(encoding="utf-8", newline="") as f:
        rest_csv = list(csv.DictReader(f))
    with (dataset_dir / "dishes.csv").open(encoding="utf-8", newline="") as f:
        dish_csv = list(csv.DictReader(f))

    if not isinstance(restaurants, list) or not isinstance(dishes, list):
        raise SeedValidationError("restaurants.json and dishes.json must contain JSON arrays.")

    if len(restaurants) != EXPECTED_RESTAURANT_COUNT:
        raise SeedValidationError(
            f"Expected {EXPECTED_RESTAURANT_COUNT} restaurants, got {len(restaurants)}."
        )
    if len(dishes) != EXPECTED_DISH_COUNT:
        raise SeedValidationError(
            f"Expected {EXPECTED_DISH_COUNT} dishes, got {len(dishes)}."
        )
    if len(rest_csv) != len(restaurants):
        raise SeedValidationError(
            f"restaurants CSV/JSON row count mismatch: csv={len(rest_csv)} json={len(restaurants)}"
        )
    if len(dish_csv) != len(dishes):
        raise SeedValidationError(
            f"dishes CSV/JSON row count mismatch: csv={len(dish_csv)} json={len(dishes)}"
        )

    expected_rest_key_set = set(RESTAURANT_KEYS)
    expected_dish_key_set = set(DISH_KEYS)

    # Validate restaurants
    seen_rest_ids: set[str] = set()
    for idx, (r, rc) in enumerate(zip(restaurants, rest_csv)):
        if not isinstance(r, dict) or set(r.keys()) != expected_rest_key_set:
            raise SeedValidationError(f"Restaurant row {idx} has unexpected keys.")
        rid = r["id"]
        if not isinstance(rid, str) or not rid.strip():
            raise SeedValidationError(f"Restaurant row {idx} has invalid id.")
        if rid in seen_rest_ids:
            raise SeedValidationError(f"Duplicate restaurant id: {rid}")
        seen_rest_ids.add(rid)

        for str_field in ("name", "city", "cuisine", "description", "open_hours"):
            val = r[str_field]
            if not isinstance(val, str) or val == "":
                raise SeedValidationError(f"Restaurant {rid} has invalid {str_field}.")
        if not _is_number_not_bool(r["lat"]) or not _is_number_not_bool(r["lng"]):
            raise SeedValidationError(f"Restaurant {rid} has invalid lat/lng.")
        if not _is_number_not_bool(r["rating"]) or not (0 <= r["rating"] <= 5):
            raise SeedValidationError(f"Restaurant {rid} has out-of-range rating: {r['rating']}")
        if not isinstance(r["is_open"], bool):
            raise SeedValidationError(f"Restaurant {rid} has non-boolean is_open.")
        if not _is_int_not_bool(r["price_band"]) or not (1 <= r["price_band"] <= 4):
            raise SeedValidationError(
                f"Restaurant {rid} has out-of-range price_band: {r['price_band']}"
            )

        # JSON vs CSV parity check
        if (
            r["id"] != rc["id"]
            or r["name"] != rc["name"]
            or r["city"] != rc["city"]
            or r["cuisine"] != rc["cuisine"]
            or r["description"] != rc["description"]
            or float(r["lat"]) != float(rc["lat"])
            or float(r["lng"]) != float(rc["lng"])
            or _to_decimal_rating(r["rating"]) != Decimal(rc["rating"]).quantize(Decimal("0.1"))
            or r["open_hours"] != rc["open_hours"]
            or str(r["is_open"]) != rc["is_open"]
            or str(r["price_band"]) != rc["price_band"]
        ):
            raise SeedValidationError(f"JSON/CSV mismatch for restaurant {rid}.")

    # Validate dishes
    seen_dish_ids: set[str] = set()
    dishes_per_rest: collections.Counter[str] = collections.Counter()
    for idx, (d, dc) in enumerate(zip(dishes, dish_csv)):
        if not isinstance(d, dict) or set(d.keys()) != expected_dish_key_set:
            raise SeedValidationError(f"Dish row {idx} has unexpected keys.")
        did = d["id"]
        if not isinstance(did, str) or not did.strip():
            raise SeedValidationError(f"Dish row {idx} has invalid id.")
        if did in seen_dish_ids:
            raise SeedValidationError(f"Duplicate dish id: {did}")
        seen_dish_ids.add(did)

        rest_id = d["restaurant_id"]
        if rest_id not in seen_rest_ids:
            raise SeedValidationError(f"Dish {did} references unknown restaurant_id: {rest_id}")
        dishes_per_rest[rest_id] += 1

        if not isinstance(d["name"], str) or d["name"] == "":
            raise SeedValidationError(f"Dish {did} has invalid name.")
        if d["veg_type"] not in ALLOWED_VEG_TYPES:
            raise SeedValidationError(f"Dish {did} has invalid veg_type: {d['veg_type']}")
        if not isinstance(d["jain_friendly"], bool):
            raise SeedValidationError(f"Dish {did} has non-boolean jain_friendly.")
        if not _is_int_not_bool(d["spice_level"]) or not (0 <= d["spice_level"] <= 5):
            raise SeedValidationError(
                f"Dish {did} has out-of-range spice_level: {d['spice_level']}"
            )
        allergens = d["allergens"]
        if not isinstance(allergens, list) or not all(
            isinstance(a, str) and a != "" for a in allergens
        ):
            raise SeedValidationError(f"Dish {did} has invalid allergens list.")
        if not _is_int_not_bool(d["price"]) or d["price"] <= 0:
            raise SeedValidationError(f"Dish {did} has invalid price: {d['price']}")
        if not _is_int_not_bool(d["prep_minutes"]) or d["prep_minutes"] <= 0:
            raise SeedValidationError(
                f"Dish {did} has invalid prep_minutes: {d['prep_minutes']}"
            )
        if not _is_number_not_bool(d["rating"]) or not (0 <= d["rating"] <= 5):
            raise SeedValidationError(f"Dish {did} has out-of-range rating: {d['rating']}")

        # JSON vs CSV parity check
        csv_allergens = dc["allergens"].split(";") if dc["allergens"] else []
        if (
            d["id"] != dc["id"]
            or d["restaurant_id"] != dc["restaurant_id"]
            or d["name"] != dc["name"]
            or d["veg_type"] != dc["veg_type"]
            or str(d["jain_friendly"]) != dc["jain_friendly"]
            or str(d["spice_level"]) != dc["spice_level"]
            or d["allergens"] != csv_allergens
            or str(d["price"]) != dc["price"]
            or str(d["prep_minutes"]) != dc["prep_minutes"]
            or _to_decimal_rating(d["rating"]) != Decimal(dc["rating"]).quantize(Decimal("0.1"))
        ):
            raise SeedValidationError(f"JSON/CSV mismatch for dish {did}.")

    bad_counts = {
        rid: cnt for rid, cnt in dishes_per_rest.items() if cnt != EXPECTED_DISHES_PER_RESTAURANT
    }
    if len(dishes_per_rest) != EXPECTED_RESTAURANT_COUNT or bad_counts:
        raise SeedValidationError(
            f"Expected exactly {EXPECTED_DISHES_PER_RESTAURANT} dishes per restaurant; mismatches: {bad_counts}"
        )

    return restaurants, dishes


def _compare_restaurant(existing: Restaurant, src: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    checks = {
        "name": (existing.name, src["name"]),
        "city": (existing.city, src["city"]),
        "cuisine": (existing.cuisine, src["cuisine"]),
        "description": (existing.description, src["description"]),
        "lat": (float(existing.lat), float(src["lat"])),
        "lng": (float(existing.lng), float(src["lng"])),
        "rating": (existing.rating, _to_decimal_rating(src["rating"])),
        "open_hours": (existing.open_hours, src["open_hours"]),
        "is_open": (existing.is_open, src["is_open"]),
        "price_band": (existing.price_band, src["price_band"]),
    }
    for field, (db_val, src_val) in checks.items():
        if db_val != src_val:
            diffs.append(field)
    return diffs


def _compare_dish(existing: Dish, src: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    checks = {
        "restaurant_id": (existing.restaurant_id, src["restaurant_id"]),
        "name": (existing.name, src["name"]),
        "veg_type": (existing.veg_type, src["veg_type"]),
        "jain_friendly": (existing.jain_friendly, src["jain_friendly"]),
        "spice_level": (existing.spice_level, src["spice_level"]),
        "allergens": (list(existing.allergens), list(src["allergens"])),
        "price": (existing.price, src["price"]),
        "prep_minutes": (existing.prep_minutes, src["prep_minutes"]),
        "rating": (existing.rating, _to_decimal_rating(src["rating"])),
    }
    for field, (db_val, src_val) in checks.items():
        if db_val != src_val:
            diffs.append(field)
    return diffs


def seed_session(
    session: Session,
    restaurants: list[dict[str, Any]],
    dishes: list[dict[str, Any]],
    *,
    dry_run: bool = False,
) -> SeedResult:
    """Idempotently insert missing dataset records within the active session.

    Never deletes, truncates, drops, or silently overwrites existing rows.
    Raises SeedValidationError if any existing row conflicts with dataset values.
    """
    existing_restaurants = {
        r.id: r for r in session.execute(select(Restaurant)).scalars().all()
    }
    existing_dishes = {d.id: d for d in session.execute(select(Dish)).scalars().all()}

    conflicts: list[str] = []
    to_insert_restaurants: list[Restaurant] = []
    restaurants_unchanged = 0

    for src in restaurants:
        existing = existing_restaurants.get(src["id"])
        if existing is None:
            to_insert_restaurants.append(
                Restaurant(
                    id=src["id"],
                    name=src["name"],
                    city=src["city"],
                    cuisine=src["cuisine"],
                    description=src["description"],
                    lat=float(src["lat"]),
                    lng=float(src["lng"]),
                    rating=_to_decimal_rating(src["rating"]),
                    open_hours=src["open_hours"],
                    is_open=src["is_open"],
                    price_band=src["price_band"],
                )
            )
        else:
            changed = _compare_restaurant(existing, src)
            if changed:
                conflicts.append(f"restaurant:{src['id']} fields={changed}")
            else:
                restaurants_unchanged += 1

    to_insert_dishes: list[Dish] = []
    dishes_unchanged = 0

    for src in dishes:
        existing = existing_dishes.get(src["id"])
        if existing is None:
            to_insert_dishes.append(
                Dish(
                    id=src["id"],
                    restaurant_id=src["restaurant_id"],
                    name=src["name"],
                    veg_type=src["veg_type"],
                    jain_friendly=src["jain_friendly"],
                    spice_level=src["spice_level"],
                    allergens=list(src["allergens"]),
                    price=src["price"],
                    prep_minutes=src["prep_minutes"],
                    rating=_to_decimal_rating(src["rating"]),
                )
            )
        else:
            changed = _compare_dish(existing, src)
            if changed:
                conflicts.append(f"dish:{src['id']} fields={changed}")
            else:
                dishes_unchanged += 1

    # Also flag any unexpected extra catalog rows already present in DB
    dataset_rest_ids = {r["id"] for r in restaurants}
    dataset_dish_ids = {d["id"] for d in dishes}
    extra_rest_ids = sorted(set(existing_restaurants) - dataset_rest_ids)
    extra_dish_ids = sorted(set(existing_dishes) - dataset_dish_ids)
    if extra_rest_ids:
        conflicts.append(
            f"unexpected_restaurants_in_db count={len(extra_rest_ids)} sample={extra_rest_ids[:5]}"
        )
    if extra_dish_ids:
        conflicts.append(
            f"unexpected_dishes_in_db count={len(extra_dish_ids)} sample={extra_dish_ids[:5]}"
        )

    if conflicts:
        sample = "; ".join(conflicts[:10])
        raise SeedValidationError(
            f"Detected {len(conflicts)} conflict(s) with existing database rows: {sample}"
        )

    if not dry_run:
        if to_insert_restaurants:
            session.add_all(to_insert_restaurants)
            # Flush restaurants first to satisfy foreign-key constraints before inserting dishes.
            session.flush()
        if to_insert_dishes:
            session.add_all(to_insert_dishes)
            session.flush()

    return SeedResult(
        restaurants_inserted=len(to_insert_restaurants),
        restaurants_unchanged=restaurants_unchanged,
        dishes_inserted=len(to_insert_dishes),
        dishes_unchanged=dishes_unchanged,
        conflicts=0,
    )


def _print_dataset_summary(
    restaurants: list[dict[str, Any]], dishes: list[dict[str, Any]]
) -> None:
    closed_count = sum(1 for r in restaurants if not r["is_open"])
    spice_zero_count = sum(1 for d in dishes if d["spice_level"] == 0)
    nonveg_egg_count = sum(
        1 for d in dishes if d["veg_type"] == "nonveg" and "egg" in d["allergens"]
    )
    dup_pairs = collections.Counter((d["restaurant_id"], d["name"]) for d in dishes)
    dup_pair_count = sum(1 for c in dup_pairs.values() if c > 1)
    with_allergens = sum(1 for d in dishes if d["allergens"])
    print(f"Dataset validation: PASS")
    print(f"  restaurants: {len(restaurants)} (closed={closed_count})")
    print(
        f"  dishes: {len(dishes)} (spice_level_0={spice_zero_count}, "
        f"with_allergens={with_allergens}, nonveg_with_egg_allergen={nonveg_egg_count}, "
        f"duplicate_name_pairs={dup_pair_count})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently validate and seed Twiggy Genie catalog into PostgreSQL."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate dataset without writing to the database.",
    )
    parser.add_argument(
        "--check-db",
        action="store_true",
        help="With --dry-run, also inspect the live DB read-only for existing rows/conflicts.",
    )
    parser.add_argument(
        "--dataset-dir",
        default=None,
        help="Override DATASET_DIR from Settings.",
    )
    args = parser.parse_args(argv)

    if args.check_db and not args.dry_run:
        parser.error("--check-db requires --dry-run.")

    settings = get_settings()
    dataset_dir = _resolve_dataset_dir(args.dataset_dir or settings.dataset_dir)

    print(f"Loading dataset from: {dataset_dir.name}/")
    try:
        restaurants, dishes = load_and_validate_dataset(dataset_dir)
    except SeedValidationError as exc:
        print(f"VALIDATION ERROR: {exc}", file=sys.stderr)
        return 1

    _print_dataset_summary(restaurants, dishes)

    if args.dry_run and not args.check_db:
        print("DRY RUN (offline): No database connection opened; no rows written.")
        return 0

    engine = None
    try:
        engine = get_direct_engine()
        with Session(engine, autoflush=False, autocommit=False) as session:
            with session.begin():
                result = seed_session(
                    session,
                    restaurants,
                    dishes,
                    dry_run=args.dry_run,
                )
    except SeedValidationError as exc:
        print(f"SEED ABORTED (rolled back): {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 3
    except SQLAlchemyError as exc:
        print(f"DATABASE ERROR (rolled back): {_safe_db_error(exc)}", file=sys.stderr)
        return 4
    finally:
        if engine is not None:
            engine.dispose()

    mode = "DRY RUN (read-only DB check)" if args.dry_run else "SEED COMMITTED"
    print(f"{mode}:")
    print(
        f"  restaurants: inserted={result.restaurants_inserted}, "
        f"unchanged={result.restaurants_unchanged}"
    )
    print(
        f"  dishes: inserted={result.dishes_inserted}, unchanged={result.dishes_unchanged}"
    )
    print(f"  conflicts: {result.conflicts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
