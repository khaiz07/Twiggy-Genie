from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.core.errors import ValidationDomainError
from backend.app.core.geo import normalize_allergens, normalize_city, normalize_diet, normalize_email
from backend.app.core.security import (
    TOKEN_PREFIX,
    generate_bearer_token,
    hash_password,
    hash_token,
    parse_bearer_header,
    verify_password,
)
from backend.app.schemas.auth import EvalTokenRequest, ProfileUpdateRequest, RegisterRequest


def test_argon2id_password_hash_and_verify() -> None:
    pw = "StrongPass!2026"
    digest = hash_password(pw)
    assert digest.startswith("$argon2id$")
    assert pw not in digest
    assert verify_password(digest, pw) is True
    assert verify_password(digest, "WrongPassword") is False
    assert verify_password(None, pw) is False


def test_bearer_token_generation_and_hashing() -> None:
    t1 = generate_bearer_token()
    t2 = generate_bearer_token()
    assert t1.startswith(TOKEN_PREFIX)
    assert len(t1) >= 40
    assert t1 != t2
    h1 = hash_token(t1)
    assert len(h1) == 64
    assert h1 == hash_token(t1)
    assert h1 != t1
    assert h1 != hash_token(t2)


def test_parse_bearer_header() -> None:
    assert parse_bearer_header(None) == (None, "AUTH_REQUIRED")
    assert parse_bearer_header("   ") == (None, "AUTH_REQUIRED")
    assert parse_bearer_header("Basic abc") == (None, "AUTH_INVALID")
    assert parse_bearer_header("Bearer") == (None, "AUTH_INVALID")
    assert parse_bearer_header("Bearer a b") == (None, "AUTH_INVALID")
    assert parse_bearer_header("Bearer twg_abc123") == ("twg_abc123", None)
    assert parse_bearer_header("bearer twg_abc123") == ("twg_abc123", None)


def test_diet_city_allergen_email_normalization() -> None:
    for d in ("veg", "JAIN", " Eggetarian ", "NonVeg"):
        assert normalize_diet(d) in {"veg", "jain", "eggetarian", "nonveg"}
    for c in ("bengaluru", "CHENNAI", " delhi ", "Hyderabad", "mumbai", "PUNE"):
        assert normalize_city(c) in {
            "Bengaluru",
            "Chennai",
            "Delhi",
            "Hyderabad",
            "Mumbai",
            "Pune",
        }
    assert normalize_allergens([" Peanut ", "tree nut", "PEANUT", "soy-sauce", "  "]) == [
        "peanut",
        "tree_nut",
        "soy_sauce",
    ]
    assert normalize_email("  Alice@Example.COM ") == "alice@example.com"


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["peanuts"], ["peanut"]),
        (["  PEANUTS  "], ["peanut"]),
        (["peanut", "peanuts", "PeaNut"], ["peanut"]),
        (["eggs"], ["egg"]),
        ([" EGGS "], ["egg"]),
        (["egg", "eggs"], ["egg"]),
        (["tree nuts"], ["tree_nut"]),
        (["tree-nuts"], ["tree_nut"]),
        (["tree   nuts"], ["tree_nut"]),
        (["tree_nuts"], ["tree_nut"]),
        (["treenut"], ["tree_nut"]),
        (["treenuts"], ["tree_nut"]),
        (["tree nut", "Tree-Nuts", "TREENUTS"], ["tree_nut"]),
        (["soybeans"], ["soy"]),
        (["soybean"], ["soy"]),
        (["soya"], ["soy"]),
        (["soy", "Soybeans", "SOYA"], ["soy"]),
        (["milk"], ["dairy"]),
        (["  MILK  "], ["dairy"]),
        (["lactose"], ["dairy"]),
        (["milk", "lactose", "dairy"], ["dairy"]),
        (["nuts"], ["peanut", "tree_nut"]),
        (["  NUTS  "], ["peanut", "tree_nut"]),
        (["nuts", "peanut"], ["peanut", "tree_nut"]),
        (["nuts", "tree_nut"], ["peanut", "tree_nut"]),
        (["wheat"], ["gluten"]),
        (["  WHEAT  ", "gluten"], ["gluten"]),
        (
            ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"],
            ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"],
        ),
        (["sesame", "  Mustard-Seed  "], ["sesame", "mustard_seed"]),
        (["---", "___", "  "], []),
        (None, []),
    ],
)
def test_normalize_allergens_aliases_and_unknowns(
    raw: list[str] | None, expected: list[str]
) -> None:
    assert normalize_allergens(raw) == expected


def test_invalid_inputs_rejected() -> None:
    with pytest.raises(ValidationDomainError):
        normalize_diet("vegan")
    with pytest.raises(ValidationDomainError):
        normalize_city("Kolkata")
    with pytest.raises(ValidationError):
        EvalTokenRequest(diet="veg", city="Bengaluru", budget=0)
    with pytest.raises(ValidationError):
        EvalTokenRequest(diet="veg", city="Bengaluru", budget=-100)
    with pytest.raises(ValidationError):
        EvalTokenRequest(diet="veg", city="Bengaluru", budget=True)
    with pytest.raises(ValidationError):
        RegisterRequest(
            email="u@example.com",
            password="Password123!",
            city="Bengaluru",
            diet="veg",
            lat=12.97,  # missing lng
        )
    with pytest.raises(ValidationError):
        ProfileUpdateRequest(user_id="00000000-0000-0000-0000-000000000000")  # type: ignore[call-arg]
