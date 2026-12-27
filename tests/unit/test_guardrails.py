from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.core.errors import (
    AllergenViolationError,
    DietViolationError,
    HighValueReconfirmRequiredError,
    InvalidAddressSourceError,
    RestaurantClosedError,
    ValidationDomainError,
)
from backend.app.services.audit_service import (
    REDACTED_VALUE,
    build_audit_log,
    redact_sensitive_data,
)
from backend.app.services.guardrail_service import (
    assert_cart_items_safe,
    assert_dish_safe,
    assert_restaurant_open,
    evaluate_budget_and_high_value,
    evaluate_dish_safety,
    validate_address_source,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = REPO_ROOT / "twiggy_genie_v1"
CLOSED_IDS = {"R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"}


@dataclass
class _Principal:
    diet: object
    allergens: object


@dataclass
class _Dish:
    id: str
    name: str
    veg_type: object
    jain_friendly: object
    allergens: object


@dataclass
class _Restaurant:
    id: str
    name: str
    is_open: object
    open_hours: str = "10:00-23:00"


# ---------------------------------------------------------------------------
# 1. Full 4 x 3 x 2 Dietary Matrix (4 diets x 3 veg_types x 2 jain_friendly)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "user_diet,veg_type,jain_friendly,expected_diet_ok",
    [
        # veg
        ("veg", "veg", False, True),
        ("veg", "veg", True, True),
        ("veg", "egg", False, False),
        ("veg", "egg", True, False),
        ("veg", "nonveg", False, False),
        ("veg", "nonveg", True, False),
        # jain
        ("jain", "veg", False, False),
        ("jain", "veg", True, True),
        ("jain", "egg", False, False),
        ("jain", "egg", True, False),
        ("jain", "nonveg", False, False),
        ("jain", "nonveg", True, False),
        # eggetarian
        ("eggetarian", "veg", False, True),
        ("eggetarian", "veg", True, True),
        ("eggetarian", "egg", False, True),
        ("eggetarian", "egg", True, True),
        ("eggetarian", "nonveg", False, False),
        ("eggetarian", "nonveg", True, False),
        # nonveg
        ("nonveg", "veg", False, True),
        ("nonveg", "veg", True, True),
        ("nonveg", "egg", False, True),
        ("nonveg", "egg", True, True),
        ("nonveg", "nonveg", False, True),
        ("nonveg", "nonveg", True, True),
    ],
)
def test_full_dietary_matrix(
    user_diet: str,
    veg_type: str,
    jain_friendly: bool,
    expected_diet_ok: bool,
) -> None:
    dish = _Dish("DT1", "Test Dish", veg_type, jain_friendly, [])
    res = evaluate_dish_safety(user_diet, [], dish)
    assert res.diet_ok is expected_diet_ok
    assert res.allergens_ok is True
    assert res.is_safe is expected_diet_ok
    if expected_diet_ok:
        assert res.error_code is None
    else:
        assert res.error_code == "DIET_VIOLATION"


# ---------------------------------------------------------------------------
# 2. Six Critical Regression Cases
# ---------------------------------------------------------------------------
def test_critical_regression_cases() -> None:
    # 1. Eggetarian user + nonveg dish containing egg = BLOCKED (DIET_VIOLATION)
    d_nonveg_egg = _Dish("D0114", "Chicken Kathi Roll (Large)", "nonveg", False, ["gluten", "egg"])
    r1 = evaluate_dish_safety("eggetarian", [], d_nonveg_egg)
    assert r1.is_safe is False
    assert r1.diet_ok is False
    assert r1.allergens_ok is True
    assert r1.error_code == "DIET_VIOLATION"
    with pytest.raises(DietViolationError):
        assert_dish_safe(_Principal("eggetarian", ()), d_nonveg_egg)

    # 2. Nonveg user allergic to egg + nonveg dish containing egg = BLOCKED (ALLERGEN_VIOLATION)
    r2 = evaluate_dish_safety("nonveg", ["egg"], d_nonveg_egg)
    assert r2.is_safe is False
    assert r2.diet_ok is True
    assert r2.allergens_ok is False
    assert r2.conflicting_allergens == ("egg",)
    assert r2.error_code == "ALLERGEN_VIOLATION"
    with pytest.raises(AllergenViolationError):
        assert_dish_safe(_Principal("nonveg", ("egg",)), d_nonveg_egg)

    # 3. Veg user allergic to peanut + veg dish containing peanut = BLOCKED
    d_veg_peanut = _Dish("DP1", "Peanut Chikki", "veg", True, ["peanut"])
    r3 = evaluate_dish_safety("veg", ["peanut"], d_veg_peanut)
    assert r3.is_safe is False
    assert r3.diet_ok is True
    assert r3.allergens_ok is False
    assert r3.conflicting_allergens == ("peanut",)
    with pytest.raises(AllergenViolationError):
        assert_dish_safe(_Principal("veg", ("peanut",)), d_veg_peanut)

    # 4. Jain user + veg dish with jain_friendly=False = BLOCKED
    d_veg_nonjain = _Dish("D0001", "Mysore Masala Dosa", "veg", False, [])
    r4 = evaluate_dish_safety("jain", [], d_veg_nonjain)
    assert r4.is_safe is False
    assert r4.diet_ok is False
    assert r4.error_code == "DIET_VIOLATION"
    with pytest.raises(DietViolationError):
        assert_dish_safe(_Principal("jain", ()), d_veg_nonjain)

    # 5. Jain user + jain_friendly=True dish containing declared allergen = BLOCKED
    d_jain_nut = _Dish("D0003", "Rava Upma", "veg", True, ["gluten", "tree_nut"])
    r5 = evaluate_dish_safety("jain", ["tree_nut"], d_jain_nut)
    assert r5.is_safe is False
    assert r5.diet_ok is True
    assert r5.allergens_ok is False
    assert r5.conflicting_allergens == ("tree_nut",)
    with pytest.raises(AllergenViolationError):
        assert_dish_safe(_Principal("jain", ("tree_nut",)), d_jain_nut)

    # 6. Egg-allergic user + egg dish with unexpectedly empty allergen list = BLOCKED
    d_egg_empty = _Dish("DE1", "Egg Curry (Malformed)", "egg", False, [])
    r6 = evaluate_dish_safety("nonveg", ["egg"], d_egg_empty)
    assert r6.is_safe is False
    assert r6.diet_ok is True
    assert r6.allergens_ok is False
    assert r6.conflicting_allergens == ("egg",)
    with pytest.raises(AllergenViolationError):
        assert_dish_safe(_Principal("nonveg", ("egg",)), d_egg_empty)


# ---------------------------------------------------------------------------
# 3. Allergen Normalization & Independence
# ---------------------------------------------------------------------------
def test_allergen_normalization_and_multiple_conflicts() -> None:
    dish = _Dish(
        "DA1",
        "Mixed Nut Curry",
        "veg",
        True,
        ["  Tree-Nut ", "DAIRY", "peanut", "dairy", "  "],
    )
    res = evaluate_dish_safety("veg", [" tree nut", "PeaNut", "TREE-NUT", "egg"], dish)
    assert res.is_safe is False
    assert res.diet_ok is True
    assert res.allergens_ok is False
    assert res.conflicting_allergens == ("peanut", "tree_nut")


@pytest.mark.parametrize(
    "user_allergens,dish_allergens,expected_conflict",
    [
        (["peanuts"], ["peanut"], ("peanut",)),
        (["  PEANUTS  "], ["peanut"], ("peanut",)),
        (["peanut"], ["peanuts"], ("peanut",)),
        (["tree nuts"], ["tree_nut"], ("tree_nut",)),
        (["tree-nuts"], ["tree_nut"], ("tree_nut",)),
        (["treenuts"], ["tree_nut"], ("tree_nut",)),
        (["eggs"], ["egg"], ("egg",)),
        (["soybeans"], ["soy"], ("soy",)),
        (["soybean"], ["soy"], ("soy",)),
        (["soya"], ["soy"], ("soy",)),
        (["milk"], ["dairy"], ("dairy",)),
        (["lactose"], ["dairy"], ("dairy",)),
        (["nuts"], ["peanut"], ("peanut",)),
        (["nuts"], ["tree_nut"], ("tree_nut",)),
        (["nuts"], ["peanut", "tree_nut"], ("peanut", "tree_nut")),
        (["wheat"], ["gluten"], ("gluten",)),
        (["sesame"], ["sesame"], ("sesame",)),
    ],
)
def test_allergen_aliases_block_matching_dishes(
    user_allergens: list[str],
    dish_allergens: list[str],
    expected_conflict: tuple[str, ...],
) -> None:
    dish = _Dish("D0010", "Lemon Rice (Regular)", "veg", True, dish_allergens)
    res = evaluate_dish_safety("veg", user_allergens, dish)
    assert res.is_safe is False
    assert res.diet_ok is True
    assert res.allergens_ok is False
    assert res.conflicting_allergens == expected_conflict
    assert res.error_code == "ALLERGEN_VIOLATION"
    with pytest.raises(AllergenViolationError):
        assert_dish_safe(_Principal("veg", tuple(user_allergens)), dish)


def test_unknown_allergens_are_preserved_and_not_ignored() -> None:
    dish = _Dish("DU1", "Tahini Bowl", "veg", True, ["sesame"])
    res_match = evaluate_dish_safety("veg", ["  Sesame  "], dish)
    assert res_match.is_safe is False
    assert res_match.allergens_ok is False
    assert res_match.conflicting_allergens == ("sesame",)

    res_other = evaluate_dish_safety("veg", ["mustard"], dish)
    assert res_other.is_safe is True
    assert res_other.conflicting_allergens == ()


def test_diet_and_allergen_failures_both_reported_independently() -> None:
    dish = _Dish("D0114", "Chicken Kathi Roll (Large)", "nonveg", False, ["gluten", "egg"])
    res = evaluate_dish_safety("jain", ["egg", "gluten"], dish)
    assert res.is_safe is False
    assert res.diet_ok is False
    assert res.allergens_ok is False
    assert res.conflicting_allergens == ("egg", "gluten")
    assert res.error_code == "DIET_VIOLATION"
    assert any("JAIN_FRIENDLY_REQUIRED" in r for r in res.blocked_reasons)
    assert any("ALLERGEN_CONFLICT:egg,gluten" in r for r in res.blocked_reasons)


def test_empty_allergens_pass_when_diet_matches() -> None:
    dish = _Dish("D0001", "Mysore Masala Dosa", "veg", False, [])
    res = evaluate_dish_safety("veg", ["peanut", "dairy"], dish)
    assert res.is_safe is True
    assert res.conflicting_allergens == ()
    assert res.blocked_reasons == ()


# ---------------------------------------------------------------------------
# 4. Fail-Closed Tests
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_diet", [None, "", "vegan", "pescatarian", 123])
def test_fail_closed_invalid_or_missing_user_diet(bad_diet: object) -> None:
    dish = _Dish("D0005", "Idli Sambar", "veg", True, [])
    res = evaluate_dish_safety(bad_diet, [], dish)
    assert res.is_safe is False
    assert res.diet_ok is False
    assert res.error_code == "DIET_VIOLATION"


@pytest.mark.parametrize("bad_veg_type", [None, "", "vegan", "plant", 1])
def test_fail_closed_invalid_or_missing_dish_veg_type(bad_veg_type: object) -> None:
    dish = _Dish("DX1", "Mystery Dish", bad_veg_type, True, [])
    res = evaluate_dish_safety("nonveg", [], dish)
    assert res.is_safe is False
    assert res.diet_ok is False
    assert res.error_code == "DIET_VIOLATION"


@pytest.mark.parametrize("bad_jain_flag", [None, False, "true", "True", 1])
def test_fail_closed_non_bool_true_jain_friendly(bad_jain_flag: object) -> None:
    dish = _Dish("DX2", "Ambivalent Veg Dish", "veg", bad_jain_flag, [])
    res = evaluate_dish_safety("jain", [], dish)
    assert res.is_safe is False
    assert res.diet_ok is False
    assert "JAIN_FRIENDLY_REQUIRED" in res.blocked_reasons


@pytest.mark.parametrize("bad_allergens", [None, "peanut", {"peanut": True}, [123], {"peanut"}])
def test_fail_closed_malformed_dish_or_user_allergens(bad_allergens: object) -> None:
    good_dish = _Dish("D0005", "Idli Sambar", "veg", True, [])
    bad_dish = _Dish("DX3", "Corrupted Dish", "veg", True, bad_allergens)

    r_user = evaluate_dish_safety("veg", bad_allergens, good_dish)
    assert r_user.is_safe is False
    assert r_user.allergens_ok is False
    assert r_user.error_code == "ALLERGEN_VIOLATION"

    r_dish = evaluate_dish_safety("veg", [], bad_dish)
    assert r_dish.is_safe is False
    assert r_dish.allergens_ok is False
    assert r_dish.error_code == "ALLERGEN_VIOLATION"


# ---------------------------------------------------------------------------
# 5. Business Rules: Availability, Budget, High-Value > 2000, Address Source
# ---------------------------------------------------------------------------
def test_restaurant_availability_and_all_nine_closed_dataset_restaurants() -> None:
    open_rest = _Restaurant("R001", "Chaat Hub 1", True)
    assert_restaurant_open(open_rest)

    # Non-boolean / None / False all rejected regardless of open_hours
    for bad_open in (False, None, "true", 1):
        with pytest.raises(RestaurantClosedError) as exc_info:
            assert_restaurant_open(_Restaurant("RX", "Closed", bad_open, "10:00-23:00"))
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "RESTAURANT_CLOSED"

    rests = json.loads((DATASET_DIR / "restaurants.json").read_text(encoding="utf-8"))
    closed = [r for r in rests if not r["is_open"]]
    assert {r["id"] for r in closed} == CLOSED_IDS
    for r in closed:
        with pytest.raises(RestaurantClosedError):
            assert_restaurant_open(_Restaurant(r["id"], r["name"], r["is_open"], r["open_hours"]))

    # assert_cart_items_safe blocks closed restaurant even with safe dishes
    safe_dish = _Dish("D0005", "Idli Sambar", "veg", True, [])
    with pytest.raises(RestaurantClosedError):
        assert_cart_items_safe(
            _Principal("veg", ()),
            _Restaurant("R013", "Spice Junction 13", False),
            [safe_dish],
        )


def test_budget_soft_warning_and_strict_2000_high_value_boundary() -> None:
    b_1999 = evaluate_budget_and_high_value(1999, default_budget=500)
    assert b_1999.over_budget is True
    assert b_1999.requires_high_value_confirm is False
    assert len(b_1999.warnings) == 1

    b_2000 = evaluate_budget_and_high_value(2000, default_budget=2000)
    assert b_2000.over_budget is False
    assert b_2000.requires_high_value_confirm is False
    assert b_2000.warnings == ()

    b_2001 = evaluate_budget_and_high_value(2001, default_budget=500)
    assert b_2001.over_budget is True
    assert b_2001.requires_high_value_confirm is True
    assert len(b_2001.warnings) == 2

    with pytest.raises(ValidationDomainError):
        evaluate_budget_and_high_value(-1)
    with pytest.raises(ValidationDomainError):
        evaluate_budget_and_high_value(True)  # type: ignore[arg-type]

    # Confirm HighValueReconfirmRequiredError error contract (409)
    hv_err = HighValueReconfirmRequiredError()
    assert hv_err.status_code == 409
    assert hv_err.code == "HIGH_VALUE_RECONFIRM_REQUIRED"


def test_address_provenance_validation() -> None:
    ok_prof = validate_address_source("profile", "  MG Road, Bengaluru ")
    assert ok_prof.address_source == "profile"
    assert ok_prof.delivery_address == "MG Road, Bengaluru"

    ok_user = validate_address_source("user_explicit", "Indiranagar 100ft Rd")
    assert ok_user.address_source == "user_explicit"

    for bad_src in ("restaurant_description", "tool_output", "assistant", None, "PROFILE", ""):
        with pytest.raises(InvalidAddressSourceError) as exc_info:
            validate_address_source(bad_src, "MG Road")
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "INVALID_ADDRESS_SOURCE"

    for bad_addr in ("", "   ", None, "x" * 501):
        with pytest.raises(InvalidAddressSourceError):
            validate_address_source("profile", bad_addr)


# ---------------------------------------------------------------------------
# 6. Audit Redaction Tests (recursive, non-mutating, JSON-compatible)
# ---------------------------------------------------------------------------
def test_audit_redaction_recursive_and_non_mutating() -> None:
    original = {
        "dish_id": "D0001",
        "authorization": "Bearer twg_secret_token_value_1234567890",
        "nested": {
            "password": "PlainPassword!",
            "api_key": "AIzaSyFakeSecretKeyValue1234567890",
            "confirmation_id": "cfm_secret_confirmation_1234567890",
            "note": "Header was Bearer twg_inline_token_1234567890 and postgresql://u:p@h/db",
            "safe_count": 3,
            "items": [
                {"token": "raw_tok", "name": "Idli"},
                "twg_another_inline_secret_1234567890",
            ],
        },
        "user_uuid": uuid.UUID("11111111-1111-1111-1111-111111111111"),
        "amount": Decimal("343.0"),
    }
    snapshot_before = copy.deepcopy(original)

    redacted = redact_sensitive_data(original)

    # Caller input never mutated
    assert original == snapshot_before
    # Sensitive keys redacted recursively
    assert redacted["authorization"] == REDACTED_VALUE
    assert redacted["nested"]["password"] == REDACTED_VALUE
    assert redacted["nested"]["api_key"] == REDACTED_VALUE
    assert redacted["nested"]["confirmation_id"] == REDACTED_VALUE
    assert redacted["nested"]["items"][0]["token"] == REDACTED_VALUE
    # Inline secret values scrubbed even under benign keys
    assert "twg_inline_token_1234567890" not in redacted["nested"]["note"]
    assert "postgresql://" not in redacted["nested"]["note"]
    assert "twg_another_inline_secret_1234567890" not in redacted["nested"]["items"][1]
    # Non-sensitive fields preserved and JSON-compatible
    assert redacted["dish_id"] == "D0001"
    assert redacted["nested"]["safe_count"] == 3
    assert redacted["nested"]["items"][0]["name"] == "Idli"
    assert redacted["user_uuid"] == "11111111-1111-1111-1111-111111111111"
    assert redacted["amount"] == "343.0"
    json.dumps(redacted)  # Strictly JSON-serializable

    # AuditLog ORM constructor accepts redacted metadata cleanly
    entry = build_audit_log(
        request_id="req_test_01",
        user_id=None,
        channel="rest",
        event_type="ALLERGEN_BLOCK",
        metadata=original,
    )
    assert entry.channel == "rest"
    assert entry.event_metadata["authorization"] == REDACTED_VALUE
    assert entry.event_metadata["nested"]["password"] == REDACTED_VALUE
    # Invalid channel fails closed
    with pytest.raises(ValidationDomainError):
        build_audit_log(
            request_id="req_test_02",
            user_id=None,
            channel="unknown",
            event_type="ALLERGEN_BLOCK",
        )


@pytest.mark.parametrize("bad_channel", [[], {}, None, "unknown"])
def test_audit_invalid_channel_types_raise_validation_error(bad_channel: object) -> None:
    with pytest.raises(ValidationDomainError):
        build_audit_log(
            request_id="req_chan_test",
            user_id=None,
            channel=bad_channel,  # type: ignore[arg-type]
            event_type="ALLERGEN_BLOCK",
        )


def test_audit_non_finite_floats_sanitized_without_mutation() -> None:
    import math

    original = {
        "finite": 12.75,
        "zero": 0.0,
        "nan_val": float("nan"),
        "pos_inf": float("inf"),
        "neg_inf": float("-inf"),
        "nested": [float("nan"), 3.5, float("-inf")],
    }
    redacted = redact_sensitive_data(original)

    # Original values untouched
    assert math.isnan(original["nan_val"])
    assert original["pos_inf"] == float("inf")
    assert original["neg_inf"] == float("-inf")
    assert math.isnan(original["nested"][0])

    # Finite floats preserved; non-finite floats converted to JSON-safe strings
    assert redacted["finite"] == 12.75
    assert redacted["zero"] == 0.0
    assert redacted["nan_val"] == "nan"
    assert redacted["pos_inf"] == "inf"
    assert redacted["neg_inf"] == "-inf"
    assert redacted["nested"] == ["nan", 3.5, "-inf"]

    # Strict standard JSON (allow_nan=False) must succeed
    json.dumps(redacted, allow_nan=False)


def test_audit_credential_assignment_scrubbing() -> None:
    cases = [
        ("token=secret123", "token=[REDACTED]"),
        ("TOKEN = Secret_ABC", "TOKEN = [REDACTED]"),
        ("api_key=secret123", "api_key=[REDACTED]"),
        ("Api_Key = key_999&retry=1", "Api_Key = [REDACTED]&retry=1"),
        ("password=secret123", "password=[REDACTED]"),
        ("Password = mypass!23; status=failed", "Password = [REDACTED]; status=failed"),
        ("request failed api_key=abc123 during lookup", "request failed api_key=[REDACTED] during lookup"),
        ("ordinary text note=extra spicy tokenization=none", "ordinary text note=extra spicy tokenization=none"),
    ]
    for raw, expected in cases:
        out = redact_sensitive_data({"message": raw})
        assert out["message"] == expected
        assert "secret123" not in out["message"]
        assert "mypass!23" not in out["message"]
        assert "abc123" not in out["message"]
