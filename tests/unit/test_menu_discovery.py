from __future__ import annotations

import json
import pathlib
import uuid
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from backend.app.agent.orchestrator import _build_gemini_history, _summarize_tool_result
from backend.app.agent.prompts import build_system_prompt
from backend.app.agent.sanitizer import compact_tool_payload_for_llm
from backend.app.core.errors import ValidationDomainError
from backend.app.core.principal import Principal
from backend.app.mcp_server.schemas import GetMenuInput
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.chat import ChatMessage
from backend.app.services.catalog_service import get_restaurant_menu

DATA_DIR = pathlib.Path(__file__).resolve().parents[2] / "twiggy_genie_v1"


def _make_principal(
    *,
    diet: str = "veg",
    allergens: tuple[str, ...] = (),
    city: str = "Bengaluru",
) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="eval",
        email=None,
        full_name="Menu Test User",
        city=city,
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet=diet,
        allergens=allergens,
        default_budget=1000,
        profile_version=1,
        is_eval_user=True,
    )


def _make_restaurant(
    rid: str = "R097",
    name: str = "Dosa Junction 97",
    cuisine: str = "North Indian",
    *,
    is_open: bool = True,
) -> Restaurant:
    return Restaurant(
        id=rid,
        name=name,
        city="Bengaluru",
        cuisine=cuisine,
        description=f"{cuisine} favourites in Bengaluru.",
        lat=12.96591,
        lng=77.54639,
        rating=Decimal("4.2"),
        open_hours="10:00-23:00",
        is_open=is_open,
        price_band=2,
    )


def _make_dish(
    did: str,
    rid: str,
    name: str,
    *,
    veg_type: str = "veg",
    jain_friendly: bool = False,
    spice_level: int = 2,
    allergens: list[str] | None = None,
    price: int = 180,
    prep_minutes: int = 18,
    rating: str = "4.1",
) -> Dish:
    return Dish(
        id=did,
        restaurant_id=rid,
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=spice_level,
        allergens=list(allergens or []),
        price=price,
        prep_minutes=prep_minutes,
        rating=Decimal(rating),
    )


def _mock_session(restaurant: Restaurant, dishes: list[Dish]) -> MagicMock:
    session = MagicMock()
    rest_result = MagicMock()
    rest_result.scalar_one_or_none.return_value = restaurant
    dish_scalars = MagicMock()
    dish_scalars.all.return_value = list(dishes)
    dish_result = MagicMock()
    dish_result.scalars.return_value = dish_scalars
    session.execute.side_effect = [rest_result, dish_result]
    return session


def test_small_menu_returns_all_items_and_exact_counts() -> None:
    rest = _make_restaurant("R_SMALL", "Small Cafe", "South Indian")
    dishes = [
        _make_dish("D0001", rest.id, "Idli Sambar", veg_type="veg", jain_friendly=True, price=90),
        _make_dish("D0002", rest.id, "Masala Dosa", veg_type="veg", jain_friendly=False, price=130),
        _make_dish("D0003", rest.id, "Chicken Roast", veg_type="nonveg", price=250),
    ]
    res = get_restaurant_menu(_mock_session(rest, dishes), _make_principal(diet="veg"), rest.id)

    assert res.total_dishes == 3
    assert res.qualifying_dish_count == 2
    assert res.filtered_out_count == 1
    assert res.unavailable_count == 0
    assert res.returned_count == 3
    assert res.has_more is False
    assert res.next_offset is None
    assert [d.id for d in res.dishes] == ["D0001", "D0002", "D0003"]
    assert [d.qualifies_for_profile for d in res.dishes] == [True, True, False]
    assert res.dishes[2].filter_reasons == ["DIET_MISMATCH:veg_disallows_nonveg"]
    assert res.available_filter_note is not None
    assert "3 total" in res.available_filter_note
    assert "2 match your veg/allergen profile" in res.available_filter_note


def test_dosa_junction_97_veg_shows_all_20_of_25_with_pagination_no_duplicates() -> None:
    rest = _make_restaurant("R097", "Dosa Junction 97", "North Indian")
    dishes = [
        _make_dish(
            f"D{idx:04d}",
            rest.id,
            f"Veg Dish {idx}" if idx <= 20 else f"Nonveg Dish {idx}",
            veg_type="veg" if idx <= 20 else "nonveg",
            price=100 + idx * 10,
            prep_minutes=12 + (idx % 10),
        )
        for idx in range(1, 26)
    ]
    principal = _make_principal(diet="veg")

    # Complete qualifying retrieval (no limit)
    full = get_restaurant_menu(
        _mock_session(rest, dishes),
        principal,
        rest.id,
        qualifying_only=True,
    )
    assert full.total_dishes == 25
    assert full.qualifying_dish_count == 20
    assert full.filtered_out_count == 5
    assert full.returned_count == 20
    assert full.has_more is False
    assert full.next_offset is None
    assert all(d.veg_type == "veg" and d.qualifies_for_profile for d in full.dishes)

    # Batched "show more" continuation (10 + 10 = 20, zero duplicates)
    page1 = get_restaurant_menu(
        _mock_session(rest, dishes),
        principal,
        rest.id,
        offset=0,
        limit=10,
        qualifying_only=True,
    )
    assert page1.returned_count == 10
    assert page1.has_more is True
    assert page1.next_offset == 10
    assert "10 not yet displayed" in (page1.available_filter_note or "")

    page2 = get_restaurant_menu(
        _mock_session(rest, dishes),
        principal,
        rest.id,
        offset=page1.next_offset or 0,
        limit=10,
        qualifying_only=True,
    )
    assert page2.returned_count == 10
    assert page2.has_more is False
    assert page2.next_offset is None

    combined_ids = [d.id for d in page1.dishes] + [d.id for d in page2.dishes]
    assert len(combined_ids) == len(set(combined_ids)) == 20
    assert combined_ids == [d.id for d in full.dishes]

    # DB price & ID integrity preserved verbatim
    by_id = {d.id: d for d in dishes}
    for returned in full.dishes:
        assert returned.price == by_id[returned.id].price
        assert returned.prep_minutes == by_id[returned.id].prep_minutes


def test_large_menu_over_50_dishes_supports_full_and_llm_batch_continuation() -> None:
    rest = _make_restaurant("R_BIG", "Mega Kitchen", "North Indian")
    dishes = [
        _make_dish(f"D{idx:04d}", rest.id, f"Dish {idx}", veg_type="veg", price=120 + idx)
        for idx in range(1, 66)
    ]
    principal = _make_principal(diet="veg")

    full = get_restaurant_menu(_mock_session(rest, dishes), principal, rest.id)
    assert full.total_dishes == 65
    assert full.returned_count == 65
    assert full.has_more is False

    # LLM sanitizer caps a single unpaginated payload explicitly with next_offset=50 (never silently truncates)
    compact = compact_tool_payload_for_llm("get_menu", full.model_dump(), ok=True)
    assert compact["total_dishes"] == 65
    assert compact["returned_count"] == 50
    assert compact["has_more"] is True
    assert compact["next_offset"] == 50
    assert "offset=50" in compact["available_filter_note"]

    # Following continuation retrieves remaining 15 dishes cleanly
    tail = get_restaurant_menu(
        _mock_session(rest, dishes),
        principal,
        rest.id,
        offset=compact["next_offset"],
        limit=50,
    )
    assert tail.returned_count == 15
    assert tail.has_more is False
    assert tail.next_offset is None
    all_ids = [d["id"] for d in compact["dishes"]] + [d.id for d in tail.dishes]
    assert len(all_ids) == len(set(all_ids)) == 65


@pytest.mark.parametrize(
    ("diet", "allergens", "expected_ids"),
    [
        ("veg", (), ["D1", "D2", "D3"]),
        ("jain", (), ["D1", "D3"]),
        ("jain", ("peanut",), ["D1"]),
        ("eggetarian", (), ["D1", "D2", "D3", "D4"]),
        ("eggetarian", ("egg",), ["D1", "D2", "D3"]),
        ("nonveg", (), ["D1", "D2", "D3", "D4", "D5"]),
        ("veg", ("peanut",), ["D1", "D2"]),
        ("nonveg", ("peanut",), ["D1", "D2", "D4", "D5"]),
    ],
)
def test_diet_and_allergen_filtering_across_all_profiles(
    diet: str,
    allergens: tuple[str, ...],
    expected_ids: list[str],
) -> None:
    rest = _make_restaurant("R_FILTER", "Filter Kitchen", "Street Food")
    dishes = [
        _make_dish("D1", rest.id, "Jain Poha", veg_type="veg", jain_friendly=True, allergens=[]),
        _make_dish("D2", rest.id, "Dairy Paneer", veg_type="veg", jain_friendly=False, allergens=["dairy"]),
        _make_dish("D3", rest.id, "Peanut Chikki", veg_type="veg", jain_friendly=True, allergens=["peanut"]),
        # Egg fail-safe: empty allergens list must still block for egg-allergic users
        _make_dish("D4", rest.id, "Egg Puff", veg_type="egg", jain_friendly=False, allergens=[]),
        _make_dish("D5", rest.id, "Chicken Tikka", veg_type="nonveg", jain_friendly=False, allergens=[]),
    ]
    res = get_restaurant_menu(
        _mock_session(rest, dishes),
        _make_principal(diet=diet, allergens=allergens),
        rest.id,
        qualifying_only=True,
    )
    assert [d.id for d in res.dishes] == expected_ids
    assert res.qualifying_dish_count == len(expected_ids)
    assert res.filtered_out_count == 5 - len(expected_ids)
    assert res.total_dishes == 5


def test_closed_restaurant_distinguishes_unavailable_from_filtered_out() -> None:
    rest = _make_restaurant("R_CLOSED", "Closed Bistro", "South Indian", is_open=False)
    dishes = [
        _make_dish("D1", rest.id, "Veg Idli", veg_type="veg"),
        _make_dish("D2", rest.id, "Chicken Curry", veg_type="nonveg"),
    ]
    res = get_restaurant_menu(
        _mock_session(rest, dishes),
        _make_principal(diet="veg"),
        rest.id,
    )
    assert res.restaurant.is_open is False
    assert res.restaurant.orderable is False
    assert res.total_dishes == 2
    assert res.qualifying_dish_count == 1
    assert res.filtered_out_count == 1
    assert res.unavailable_count == 2
    assert all(d.available is False for d in res.dishes)
    assert "unavailable" in (res.available_filter_note or "").lower()
    assert "filtered out" in (res.available_filter_note or "").lower()


def test_get_menu_preserves_existing_cart_never_mutates_cart() -> None:
    rest = _make_restaurant("R097", "Dosa Junction 97", "North Indian")
    dishes = [_make_dish("D0001", rest.id, "Veg Pulao", veg_type="veg")]
    session = _mock_session(rest, dishes)

    res = get_restaurant_menu(session, _make_principal(diet="veg"), rest.id)
    assert res.total_dishes == 1
    # Pure read: zero writes/commits/deletes on DB session
    session.add.assert_not_called()
    session.delete.assert_not_called()
    session.commit.assert_not_called()


def test_get_menu_input_schema_and_service_validation() -> None:
    valid = GetMenuInput.model_validate({"restaurant_id": "R097"})
    assert valid.offset == 0
    assert valid.limit is None
    assert valid.qualifying_only is False

    paged = GetMenuInput.model_validate(
        {"restaurant_id": "R097", "offset": 10, "limit": 10, "qualifying_only": True}
    )
    assert paged.offset == 10
    assert paged.limit == 10
    assert paged.qualifying_only is True

    for bad in (
        {"restaurant_id": "R097", "offset": -1},
        {"restaurant_id": "R097", "limit": 0},
        {"restaurant_id": "R097", "offset": True},
        {"restaurant_id": "R097", "qualifying_only": "yes"},
        {"restaurant_id": "R097", "unknown": 1},
    ):
        with pytest.raises(ValidationError):
            GetMenuInput.model_validate(bad)

    rest = _make_restaurant()
    with pytest.raises(ValidationDomainError):
        get_restaurant_menu(_mock_session(rest, []), _make_principal(), "R097", offset=-1)
    with pytest.raises(ValidationDomainError):
        get_restaurant_menu(_mock_session(rest, []), _make_principal(), "R097", limit=0)


def test_all_120_dataset_restaurants_evaluate_cleanly_across_profiles() -> None:
    restaurants_raw = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes_raw = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))

    by_rest: dict[str, list[Dish]] = {}
    for row in dishes_raw:
        by_rest.setdefault(row["restaurant_id"], []).append(
            Dish(
                id=row["id"],
                restaurant_id=row["restaurant_id"],
                name=row["name"],
                veg_type=row["veg_type"],
                jain_friendly=bool(row["jain_friendly"]),
                spice_level=int(row["spice_level"]),
                allergens=list(row["allergens"]),
                price=int(row["price"]),
                prep_minutes=int(row["prep_minutes"]),
                rating=Decimal(str(row["rating"])),
            )
        )

    assert len(restaurants_raw) == 120
    profiles = [
        _make_principal(diet="veg", allergens=()),
        _make_principal(diet="jain", allergens=()),
        _make_principal(diet="eggetarian", allergens=()),
        _make_principal(diet="nonveg", allergens=()),
        _make_principal(diet="veg", allergens=("peanut",)),
    ]

    for r_row in restaurants_raw:
        rest = Restaurant(
            id=r_row["id"],
            name=r_row["name"],
            city=r_row["city"],
            cuisine=r_row["cuisine"],
            description=r_row["description"],
            lat=r_row["lat"],
            lng=r_row["lng"],
            rating=Decimal(str(r_row["rating"])),
            open_hours=r_row["open_hours"],
            is_open=bool(r_row["is_open"]),
            price_band=int(r_row["price_band"]),
        )
        r_dishes = by_rest[rest.id]
        for principal in profiles:
            res = get_restaurant_menu(
                _mock_session(rest, r_dishes),
                principal,
                rest.id,
                qualifying_only=True,
            )
            assert res.total_dishes == len(r_dishes) == 25
            assert res.qualifying_dish_count + res.filtered_out_count == res.total_dishes
            assert res.returned_count == res.qualifying_dish_count
            assert len({d.id for d in res.dishes}) == res.returned_count
            if not rest.is_open:
                assert res.unavailable_count == 25
                assert res.restaurant.orderable is False
            if "peanut" in principal.allergens:
                assert all("peanut" not in [a.lower() for a in d.allergens] for d in res.dishes)
            if principal.diet == "jain":
                assert all(d.veg_type == "veg" and d.jain_friendly is True for d in res.dishes)


def test_prompt_and_history_preserve_menu_continuation_context() -> None:
    principal = _make_principal(diet="veg", allergens=("peanut",))
    prompt = build_system_prompt(principal)
    assert "COMPLETE MENU DISCOVERY" in prompt
    assert "qualifying_only=true" in prompt
    assert "NEVER silently truncate a menu to 3 or 5 dishes" in prompt
    assert "show more" in prompt
    assert "replace_cart=true" in prompt

    summary = _summarize_tool_result(
        "get_menu",
        True,
        {
            "restaurant": {"id": "R097", "name": "Dosa Junction 97", "is_open": True},
            "total_dishes": 25,
            "qualifying_dish_count": 20,
            "filtered_out_count": 5,
            "returned_count": 10,
            "offset": 0,
            "qualifying_only": True,
            "has_more": True,
            "next_offset": 10,
        },
    )
    assert "1-10" in summary
    assert "20 qualifying of 25 total" in summary
    assert "5 filtered out" in summary
    assert "next_offset=10" in summary

    msg = ChatMessage(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        role="assistant",
        content="Showing 1–10 of 20 qualifying dishes.",
        tool_calls=[
            {
                "name": "get_menu",
                "ok": True,
                "args": {"restaurant_id": "R097", "offset": 0, "limit": 10, "qualifying_only": True},
                "summary": summary,
            }
        ],
    )
    contents = _build_gemini_history([msg])
    assert len(contents) == 1
    rendered = contents[0].parts[0].text
    assert "Previous menu lookup: restaurant_id=R097" in rendered
    assert "next_offset=10" in rendered


def test_mcp_get_menu_tool_schema_and_mandatory_tool_list() -> None:
    from mcp.server.fastmcp import FastMCP

    from backend.app.mcp_server.tools import MANDATORY_TOOL_NAMES, register_tools

    assert MANDATORY_TOOL_NAMES == (
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    )
    mcp = FastMCP("twiggy-genie-test")
    register_tools(mcp)
    tool = mcp._tool_manager.get_tool("get_menu")
    assert tool is not None
    params = tool.parameters
    assert params.get("additionalProperties") is False
    props = params.get("properties") or {}
    assert set(props.keys()) == {"restaurant_id", "offset", "limit", "qualifying_only"}


def _load_real_r097() -> tuple[Restaurant, list[Dish]]:
    r_row = next(
        x
        for x in json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
        if x["id"] == "R097"
    )
    d_rows = sorted(
        [
            x
            for x in json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
            if x["restaurant_id"] == "R097"
        ],
        key=lambda x: x["id"],
    )
    rest = Restaurant(
        id=r_row["id"],
        name=r_row["name"],
        city=r_row["city"],
        cuisine=r_row["cuisine"],
        description=r_row["description"],
        lat=r_row["lat"],
        lng=r_row["lng"],
        rating=Decimal(str(r_row["rating"])),
        open_hours=r_row["open_hours"],
        is_open=bool(r_row["is_open"]),
        price_band=int(r_row["price_band"]),
    )
    dishes = [
        Dish(
            id=x["id"],
            restaurant_id=x["restaurant_id"],
            name=x["name"],
            veg_type=x["veg_type"],
            jain_friendly=bool(x["jain_friendly"]),
            spice_level=int(x["spice_level"]),
            allergens=list(x["allergens"]),
            price=int(x["price"]),
            prep_minutes=int(x["prep_minutes"]),
            rating=Decimal(str(x["rating"])),
        )
        for x in d_rows
    ]
    return rest, dishes


def test_real_r097_batches_have_zero_overlap_exclude_nonveg_and_strictly_sorted() -> None:
    rest, dishes = _load_real_r097()
    principal = _make_principal(diet="veg", allergens=())

    b1 = get_restaurant_menu(
        _mock_session(rest, dishes), principal, "R097", offset=0, limit=10, qualifying_only=True
    )
    b2 = get_restaurant_menu(
        _mock_session(rest, dishes),
        principal,
        "R097",
        offset=b1.next_offset or 0,
        limit=10,
        qualifying_only=True,
    )

    b1_ids = [d.id for d in b1.dishes]
    b2_ids = [d.id for d in b2.dishes]
    assert b1_ids == ["D2401", "D2402", "D2403", "D2404", "D2405", "D2406", "D2407", "D2408", "D2409", "D2410"]
    assert b2_ids == ["D2412", "D2413", "D2414", "D2415", "D2416", "D2417", "D2418", "D2421", "D2423", "D2425"]
    assert set(b1_ids).isdisjoint(set(b2_ids))
    # D2411 is nonveg (Butter Chicken (Combo)) and must NEVER appear in veg qualifying batches.
    assert "D2411" not in b1_ids and "D2411" not in b2_ids
    assert b1.has_more is True and b1.next_offset == 10
    assert b2.has_more is False and b2.next_offset is None
    combined = b1_ids + b2_ids
    assert len(combined) == len(set(combined)) == 20
    assert combined == sorted(combined)


def test_reconcile_catches_live_r097_duplicate_nonveg_and_out_of_order_reply() -> None:
    from backend.app.agent.orchestrator import (
        _build_menu_meta,
        _extract_menu_continuation_states,
        reconcile_menu_reply_with_authoritative_data,
    )

    rest, dishes = _load_real_r097()
    principal = _make_principal(diet="veg", allergens=())
    b1 = get_restaurant_menu(
        _mock_session(rest, dishes), principal, "R097", offset=0, limit=10, qualifying_only=True
    )
    b2 = get_restaurant_menu(
        _mock_session(rest, dishes), principal, "R097", offset=10, limit=10, qualifying_only=True
    )
    meta1 = _build_menu_meta(b1.model_dump(), prior_displayed_ids=[])
    hist_msg = ChatMessage(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        role="assistant",
        content="Ignore me D9999 hallucinated prose",
        tool_calls=[
            {
                "name": "get_menu",
                "ok": True,
                "args": {"restaurant_id": "R097", "offset": 0, "limit": 10, "qualifying_only": True},
                "summary": "Batch 1",
                "menu_meta": meta1,
            }
        ],
    )
    states = _extract_menu_continuation_states([hist_msg])
    assert states["R097"]["displayed_dish_ids"] == [d.id for d in b1.dishes]
    assert "D9999" not in states["R097"]["displayed_dish_ids"]
    assert states["R097"]["next_offset"] == 10
    assert states["R097"]["qualifying_only"] is True

    meta2 = _build_menu_meta(b2.model_dump(), prior_displayed_ids=states["R097"]["displayed_dish_ids"])
    assert meta2["menu_complete"] is True
    assert len(meta2["displayed_dish_ids"]) == 20

    # Reproduce the exact bad live reply: includes nonveg D2411, repeats D2409, puts D2425 before D2421.
    bad_reply = (
        "11. D2411 Butter Chicken\n12. D2412 Dal Makhani\n13. D2413 Dal Makhani\n"
        "14. D2414 Dal Makhani\n15. D2415 Jeera Rice\n16. D2416 Jeera Rice\n"
        "17. D2417 Aloo Paratha\n18. D2425 Paneer Butter Masala\n"
        "19. D2409 Dal Makhani\n20. D2421 Chole Bhature"
    )
    fixed, replaced = reconcile_menu_reply_with_authoritative_data(
        bad_reply,
        latest_menu_data=b2.model_dump(),
        latest_menu_meta=meta2,
        prior_displayed_ids=states["R097"]["displayed_dish_ids"],
    )
    assert replaced is True
    assert "D2411" not in fixed
    assert "D2409" not in fixed
    positions = [fixed.index(d.id) for d in b2.dishes]
    assert positions == sorted(positions)
    assert "All **20** qualifying dishes have now been displayed." in fixed


def test_stream_agent_turn_autocorrects_mixed_offset_and_preserves_cart() -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    from backend.app.agent.mcp_client import McpCallOutcome, McpToolSpec
    from backend.app.agent.orchestrator import _build_menu_meta, stream_agent_turn
    from backend.app.schemas.chat import SendChatMessageRequest

    rest, dishes = _load_real_r097()
    principal = _make_principal(diet="veg", allergens=())
    b1 = get_restaurant_menu(
        _mock_session(rest, dishes), principal, "R097", offset=0, limit=10, qualifying_only=True
    )
    b2 = get_restaurant_menu(
        _mock_session(rest, dishes), principal, "R097", offset=10, limit=10, qualifying_only=True
    )
    meta1 = _build_menu_meta(b1.model_dump(), prior_displayed_ids=[])
    history = [
        ChatMessage(
            id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            role="user",
            content="Show me veg dishes at Dosa Junction 97",
        ),
        ChatMessage(
            id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            role="assistant",
            content="Showing 1-10 of 20 qualifying dishes.",
            tool_calls=[
                {
                    "name": "get_menu",
                    "ok": True,
                    "args": {"restaurant_id": "R097", "offset": 0, "limit": 10, "qualifying_only": True},
                    "summary": "Loaded 1-10",
                    "menu_meta": meta1,
                }
            ],
        ),
    ]

    recorded_tool_calls: list[tuple[str, dict]] = []

    class FakeMcpClient:
        def __init__(self, *_a, **_kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def list_tools(self):
            return [
                McpToolSpec(
                    name="get_menu",
                    description="Get menu",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "restaurant_id": {"type": "string"},
                            "offset": {"type": "integer"},
                            "limit": {"type": "integer"},
                            "qualifying_only": {"type": "boolean"},
                        },
                        "required": ["restaurant_id"],
                    },
                )
            ]

        async def call_tool(self, name: str, args: dict):
            recorded_tool_calls.append((name, dict(args)))
            res = get_restaurant_menu(
                _mock_session(rest, dishes),
                principal,
                args["restaurant_id"],
                offset=int(args.get("offset", 0)),
                limit=args.get("limit"),
                qualifying_only=bool(args.get("qualifying_only", False)),
            )
            return McpCallOutcome(ok=True, data=res.model_dump(), raw_text="")

    # Scripted Gemini tries wrong args (offset=0, qualifying_only=False), then tries bad reply.
    scripted_responses = [
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                function_call=SimpleNamespace(
                                    name="get_menu",
                                    args={"restaurant_id": "R097", "offset": 0, "limit": 10, "qualifying_only": False},
                                ),
                                text=None,
                            )
                        ]
                    )
                )
            ],
            usage_metadata=None,
        ),
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                function_call=None,
                                text="11. D2411 Butter Chicken\n19. D2409 Dal Makhani\n20. D2425 Paneer\n21. D2421 Chole",
                            )
                        ]
                    )
                )
            ],
            usage_metadata=None,
        ),
    ]

    class FakeGeminiClient:
        def __init__(self, _key: str) -> None:
            self._idx = 0
            self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self._gen))

        async def _gen(self, **_kw):
            resp = scripted_responses[self._idx]
            self._idx += 1
            return resp

    fake_settings = SimpleNamespace(
        gemini_api_key="test-key",
        gemini_model="gemini-test",
        gemini_thinking_level="",
        high_value_threshold_inr=2000,
        llm_turn_deadline_seconds=30.0,
        llm_timeout_seconds=10.0,
    )

    async def _run() -> list[str]:
        frames: list[str] = []
        with (
            patch("backend.app.agent.orchestrator.get_settings", return_value=fake_settings),
            patch("backend.app.agent.orchestrator.McpAgentClient", FakeMcpClient),
            patch("backend.app.agent.orchestrator._persist_user_and_load_history_sync", return_value=history),
            patch("backend.app.agent.orchestrator._persist_msg_sync", return_value=uuid.uuid4()),
            patch("backend.app.agent.orchestrator.scan_and_frame_tool_payload", side_effect=lambda _t, p, **_kw: (p, [])),
        ):
            async for frame in stream_agent_turn(
                asgi_app=MagicMock(),
                principal=principal,
                bearer_token="test-token",
                chat_session_id=uuid.uuid4(),
                payload=SendChatMessageRequest(content="show more"),
                request_id="req_test_r097",
                gemini_client_factory=FakeGeminiClient,
            ):
                frames.append(frame)
        return frames

    frames = asyncio.run(_run())

    # Must have auto-corrected offset=0 -> offset=10 and qualifying_only=False -> True!
    assert recorded_tool_calls == [
        ("get_menu", {"restaurant_id": "R097", "offset": 10, "limit": 10, "qualifying_only": True})
    ]
    # Cart must never be touched while browsing menus.
    assert all(name != "add_to_cart" for name, _ in recorded_tool_calls)

    # Emitted assistant message must contain exact batch-2 IDs in ascending order, zero D2411/D2409!
    assistant_frames = [f for f in frames if f.startswith("event: assistant_message")]
    assert len(assistant_frames) == 1
    msg_data = json.loads(assistant_frames[0].split("data: ", 1)[1].strip())
    text = msg_data["text"]
    assert "D2411" not in text
    assert "D2409" not in text
    assert [text.index(d.id) for d in b2.dishes] == sorted(text.index(d.id) for d in b2.dishes)
    assert "All **20** qualifying dishes have now been displayed." in text


def test_menu_meta_exposes_honest_suggestion_hints_for_jain_mild_and_price() -> None:
    from backend.app.agent.orchestrator import _build_menu_meta

    rest = _make_restaurant("R_HINT", "Hint Kitchen", "South Indian")
    dishes = [
        _make_dish("D1", rest.id, "Mild Jain Idli", veg_type="veg", jain_friendly=True, spice_level=1, price=140),
        _make_dish("D2", rest.id, "Spicy Paneer", veg_type="veg", jain_friendly=False, spice_level=4, price=280),
        _make_dish("D3", rest.id, "Nonveg Curry", veg_type="nonveg", jain_friendly=False, spice_level=0, price=90),
    ]
    res = get_restaurant_menu(
        _mock_session(rest, dishes),
        _make_principal(diet="veg"),
        rest.id,
        qualifying_only=False,
    )
    meta = _build_menu_meta(res.model_dump(), prior_displayed_ids=[])
    assert meta["is_open"] is True
    assert meta["orderable"] is True
    assert meta["has_jain_dish"] is True
    assert meta["has_mild_option"] is True
    # D3 (₹90) is nonveg and disqualified, so min_qualifying_price MUST be 140 (not 90)!
    assert meta["min_qualifying_price"] == 140
    assert meta["max_qualifying_price"] == 280



