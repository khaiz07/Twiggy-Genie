"""Read-only per-user preference memory derived strictly from past orders (G2).

Reuses existing `orders`, `order_items`, `demo_payments`, `restaurants`, and `dishes`
tables — zero duplicate storage, zero migrations, zero new MCP tools.

Security & guardrail invariants:
- Every DB query is strictly scoped to `principal.user_id`.
- Cancelled orders and orders with FAILED/CANCELLED demo payments are excluded.
- Every remembered dish is re-validated against the live catalog, restaurant `is_open`,
  current price, user's default budget, and `guardrail_service.evaluate_dish_safety()`.
- Untrusted restaurant descriptions are never read or returned as instructions.
- Returns minimal structured data only (never raw ORM rows, tokens, or addresses).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.config import get_settings
from backend.app.core.geo import calculate_eta_minutes
from backend.app.core.principal import Principal
from backend.app.models.catalog import Dish, Restaurant
from backend.app.models.order import Order
from backend.app.models.payment import DemoPayment
from backend.app.services.guardrail_service import evaluate_dish_safety

EXCLUDED_ORDER_STATUSES: frozenset[str] = frozenset({"CANCELLED", "FAILED"})
EXCLUDED_PAYMENT_STATUSES: frozenset[str] = frozenset({"FAILED", "CANCELLED"})
COMPLETED_ORDER_STATUS = "DELIVERED"

_USUAL_QUERY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bmy\s+usual\b", re.I),
    re.compile(r"\busual\s+order\b", re.I),
    re.compile(r"\busual\s+from\b", re.I),
    re.compile(r"\bwhat\s+do\s+i\s+(?:usually|normally)\s+order\b", re.I),
    re.compile(r"\bwhat(?:'s|\s+is)\s+my\s+(?:usual|go[- ]?to|regular)\b", re.I),
    re.compile(r"\bordered\s+last\s+time\b", re.I),
    re.compile(r"\blast\s+time(?:'s)?\s+order\b", re.I),
    re.compile(r"\bnormally\s+(?:get|order)\b", re.I),
    re.compile(r"\busually\s+(?:get|order)\b", re.I),
    re.compile(r"\breorder\s+(?:my\s+)?(?:last|previous|usual)\b", re.I),
    re.compile(r"\border\s+(?:the\s+)?same\s+(?:as\s+)?(?:last\s+time|before)\b", re.I),
    re.compile(r"\bmy\s+favorite\s+(?:dish|food|order)\b", re.I),
    re.compile(r"\bmy\s+favourite\s+(?:dish|food|order)\b", re.I),
)

_RESTAURANT_FROM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:from|at)\s+([a-z0-9][a-z0-9'&\s-]{1,60}?)(?:[?.!,]|$)", re.I),
)

_GENERIC_LOCATION_WORDS = frozenset(
    {"here", "this restaurant", "that restaurant", "there", "last time", "before", "my history"}
)


def is_usual_order_query(text: str | None) -> bool:
    """Return True if the user message asks about their past/usual ordering habits."""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pat.search(text) for pat in _USUAL_QUERY_PATTERNS)


def extract_restaurant_hint(text: str | None) -> str | None:
    """Extract a possible restaurant name/ID mentioned in a usual-order query."""
    if not isinstance(text, str) or not text.strip():
        return None
    id_match = re.search(r"\b(R\d{3})\b", text, re.I)
    if id_match:
        return id_match.group(1).upper()
    for pat in _RESTAURANT_FROM_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        raw = m.group(1).strip(" '\"?.!,")
        if not raw or raw.lower() in _GENERIC_LOCATION_WORDS:
            continue
        # Strip trailing filler like "today", "please", "again"
        cleaned = re.sub(r"\s+(?:please|today|tonight|now|again)$", "", raw, flags=re.I).strip()
        if cleaned and cleaned.lower() not in _GENERIC_LOCATION_WORDS:
            return cleaned
    return None


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.fromtimestamp(0, tz=UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _norm_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").strip().lower()).strip()


def _format_times(count: int) -> str:
    if count == 1:
        return "once"
    if count == 2:
        return "twice"
    return f"{count} times"


@dataclass(slots=True)
class RestaurantPreference:
    restaurant_id: str
    restaurant_name: str
    cuisine: str | None
    is_open: bool
    order_count: int
    delivered_count: int
    last_ordered_at: str


@dataclass(slots=True)
class DishPreference:
    dish_id: str
    dish_name: str
    restaurant_id: str
    restaurant_name: str
    order_count: int
    delivered_count: int
    total_quantity: int
    last_quantity: int
    last_ordered_at: str
    historical_unit_price: int
    current_price: int | None
    price_changed: bool
    price_delta: int | None
    restaurant_exists: bool
    restaurant_is_open: bool
    dish_available: bool
    veg_type: str | None
    jain_friendly: bool | None
    allergens: list[str]
    prep_minutes: int | None
    estimated_eta_minutes: int | None
    diet_ok: bool
    allergens_ok: bool
    conflicting_allergens: list[str]
    is_safe: bool
    over_budget: bool
    eligible_to_add: bool
    blocked_reasons: list[str]
    reason_summary: str


@dataclass(slots=True)
class ComboPreference:
    restaurant_id: str
    restaurant_name: str
    dish_ids: list[str]
    dish_names: list[str]
    order_count: int
    last_ordered_at: str


@dataclass(slots=True)
class SafeAlternativeDish:
    dish_id: str
    name: str
    price: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    prep_minutes: int
    estimated_eta_minutes: int | None


@dataclass(slots=True)
class PreferenceMemoryResult:
    has_history: bool
    total_qualifying_orders: int
    target_restaurant_id: str | None
    target_restaurant_name: str | None
    target_restaurant_query: str | None
    target_restaurant_found: bool
    target_restaurant_is_open: bool | None
    top_restaurants: list[RestaurantPreference] = field(default_factory=list)
    recommended_dishes: list[DishPreference] = field(default_factory=list)
    repeated_combos: list[ComboPreference] = field(default_factory=list)
    safe_alternatives: list[SafeAlternativeDish] = field(default_factory=list)
    is_ambiguous: bool = False
    ambiguity_reason: str | None = None
    requires_user_approval: bool = True
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _match_restaurant_query(
    query: str,
    restaurants_by_id: dict[str, Restaurant],
    history_restaurant_ids: set[str],
) -> tuple[str | None, bool, bool]:
    """Match a restaurant query (ID or name substring) against catalog & user history.

    Returns `(matched_restaurant_id, is_ambiguous, found_in_history)`.
    """
    clean = query.strip()
    if not clean:
        return None, False, False

    upper = clean.upper()
    if upper in restaurants_by_id:
        return upper, False, upper in history_restaurant_ids

    q_norm = _norm_name(clean)
    if not q_norm:
        return None, False, False

    # Prefer matching restaurants the user has actually ordered from first.
    history_matches = [
        rid
        for rid in sorted(history_restaurant_ids)
        if rid in restaurants_by_id
        and q_norm in _norm_name(restaurants_by_id[rid].name)
    ]
    if len(history_matches) == 1:
        return history_matches[0], False, True
    if len(history_matches) > 1:
        return None, True, True

    # Fall back to exact/substring match in the catalog so we can honestly say "no past orders there".
    catalog_matches = [
        rid
        for rid, rest in sorted(restaurants_by_id.items())
        if q_norm in _norm_name(rest.name)
    ]
    if len(catalog_matches) == 1:
        return catalog_matches[0], False, False
    if len(catalog_matches) > 1:
        return None, True, False
    return None, False, False


def get_user_preference_memory(
    session: Session,
    principal: Principal,
    *,
    restaurant_id: str | None = None,
    restaurant_query: str | None = None,
    max_dishes: int = 5,
    max_alternatives: int = 3,
    travel_speed_kmh: float | None = None,
) -> PreferenceMemoryResult:
    """Compute authenticated user's past-order preference memory validated against live catalog."""
    settings = get_settings()
    speed_kmh = travel_speed_kmh if travel_speed_kmh is not None else settings.travel_speed_kmh

    # STRICT per-user isolation: ONLY load orders belonging to principal.user_id.
    orders = (
        session.execute(
            select(Order)
            .where(Order.user_id == principal.user_id)
            .options(selectinload(Order.items))
            .order_by(Order.placed_at.desc(), Order.id.desc())
        )
        .scalars()
        .all()
    )

    if not orders:
        return PreferenceMemoryResult(
            has_history=False,
            total_qualifying_orders=0,
            target_restaurant_id=restaurant_id,
            target_restaurant_name=None,
            target_restaurant_query=restaurant_query,
            target_restaurant_found=False,
            target_restaurant_is_open=None,
            summary="I haven't learned your ordering habits yet because you don't have any completed orders yet.",
        )

    order_ids = [o.id for o in orders]
    payments = (
        session.execute(
            select(DemoPayment).where(
                DemoPayment.user_id == principal.user_id,
                DemoPayment.order_id.in_(order_ids),
            )
        )
        .scalars()
        .all()
    )
    failed_order_ids = {
        p.order_id
        for p in payments
        if p.order_id is not None and (p.status or "").upper() in EXCLUDED_PAYMENT_STATUSES
    }

    qualifying_orders = [
        o
        for o in orders
        if (o.status or "").upper() not in EXCLUDED_ORDER_STATUSES
        and o.id not in failed_order_ids
        and bool(o.items)
    ]

    if not qualifying_orders:
        return PreferenceMemoryResult(
            has_history=False,
            total_qualifying_orders=0,
            target_restaurant_id=restaurant_id,
            target_restaurant_name=None,
            target_restaurant_query=restaurant_query,
            target_restaurant_found=False,
            target_restaurant_is_open=None,
            summary=(
                "I haven't learned your ordering habits yet because you don't have any non-cancelled "
                "orders to learn from."
            ),
        )

    history_restaurant_ids = {o.restaurant_id for o in qualifying_orders}
    all_restaurants_rows = session.execute(select(Restaurant)).scalars().all()
    restaurants_by_id = {r.id: r for r in all_restaurants_rows}

    # Resolve target restaurant (explicit ID takes priority over free-text query).
    resolved_rid: str | None = None
    target_ambiguous = False
    found_in_history = False
    if restaurant_id and restaurant_id.strip():
        resolved_rid = restaurant_id.strip().upper()
        found_in_history = resolved_rid in history_restaurant_ids
    elif restaurant_query and restaurant_query.strip():
        resolved_rid, target_ambiguous, found_in_history = _match_restaurant_query(
            restaurant_query, restaurants_by_id, history_restaurant_ids
        )

    # Aggregate restaurant frequency across all qualifying orders.
    rest_stats: dict[str, dict[str, Any]] = {}
    for o in qualifying_orders:
        st = rest_stats.setdefault(
            o.restaurant_id,
            {"order_count": 0, "delivered_count": 0, "last_ordered_at": _ensure_utc(o.placed_at)},
        )
        st["order_count"] += 1
        if (o.status or "").upper() == COMPLETED_ORDER_STATUS:
            st["delivered_count"] += 1
        ts = _ensure_utc(o.placed_at)
        if ts > st["last_ordered_at"]:
            st["last_ordered_at"] = ts

    top_restaurants: list[RestaurantPreference] = []
    for rid, st in sorted(
        rest_stats.items(),
        key=lambda kv: (-kv[1]["order_count"], -kv[1]["last_ordered_at"].timestamp(), -kv[1]["delivered_count"], kv[0]),
    ):
        rest_obj = restaurants_by_id.get(rid)
        top_restaurants.append(
            RestaurantPreference(
                restaurant_id=rid,
                restaurant_name=rest_obj.name if rest_obj else rid,
                cuisine=rest_obj.cuisine if rest_obj else None,
                is_open=bool(rest_obj.is_open) if rest_obj else False,
                order_count=st["order_count"],
                delivered_count=st["delivered_count"],
                last_ordered_at=st["last_ordered_at"].isoformat(),
            )
        )

    # If restaurant name query matched multiple restaurants ambiguously, ask clearly.
    if target_ambiguous:
        return PreferenceMemoryResult(
            has_history=True,
            total_qualifying_orders=len(qualifying_orders),
            target_restaurant_id=None,
            target_restaurant_name=None,
            target_restaurant_query=restaurant_query,
            target_restaurant_found=False,
            target_restaurant_is_open=None,
            top_restaurants=top_restaurants[:5],
            is_ambiguous=True,
            ambiguity_reason=(
                f"Multiple restaurants match '{restaurant_query}'. Could you clarify which one you mean?"
            ),
            summary=f"Multiple restaurants match '{restaurant_query}'. Please clarify which one you'd like.",
        )

    # If user explicitly asked about a restaurant they have never ordered from.
    if (restaurant_id or restaurant_query) and not found_in_history:
        target_rest = restaurants_by_id.get(resolved_rid) if resolved_rid else None
        tname = target_rest.name if target_rest else (restaurant_query or restaurant_id)
        return PreferenceMemoryResult(
            has_history=True,
            total_qualifying_orders=len(qualifying_orders),
            target_restaurant_id=resolved_rid,
            target_restaurant_name=target_rest.name if target_rest else None,
            target_restaurant_query=restaurant_query,
            target_restaurant_found=target_rest is not None,
            target_restaurant_is_open=bool(target_rest.is_open) if target_rest else None,
            top_restaurants=top_restaurants[:5],
            summary=f"You don't have any past non-cancelled orders from {tname} yet.",
        )

    scoped_orders = (
        [o for o in qualifying_orders if o.restaurant_id == resolved_rid]
        if resolved_rid
        else qualifying_orders
    )

    # Load live dishes for all referenced restaurants.
    ref_rids = sorted({o.restaurant_id for o in scoped_orders} | ({resolved_rid} if resolved_rid else set()))
    live_dishes_rows = (
        session.execute(select(Dish).where(Dish.restaurant_id.in_(ref_rids))).scalars().all()
        if ref_rids
        else []
    )
    dishes_by_id: dict[str, Dish] = {d.id: d for d in live_dishes_rows}

    principal_allergens = (
        list(principal.allergens) if isinstance(principal.allergens, tuple) else principal.allergens
    )

    # Aggregate dish ordering habits (deduplicating multiple lines of the same dish within 1 order).
    dish_stats: dict[tuple[str, str], dict[str, Any]] = {}
    combo_counts: Counter[tuple[str, tuple[str, ...]]] = Counter()
    combo_last_ts: dict[tuple[str, tuple[str, ...]], datetime] = {}
    combo_names: dict[tuple[str, str], str] = {}

    for o in scoped_orders:
        placed_ts = _ensure_utc(o.placed_at)
        is_delivered = (o.status or "").upper() == COMPLETED_ORDER_STATUS
        order_dish_qty: dict[str, int] = defaultdict(int)
        order_dish_meta: dict[str, tuple[str, int]] = {}

        for item in o.items:
            order_dish_qty[item.dish_id] += int(item.quantity)
            order_dish_meta[item.dish_id] = (item.dish_name, int(item.unit_price))
            combo_names[(o.restaurant_id, item.dish_id)] = item.dish_name

        for did, qty in order_dish_qty.items():
            key = (o.restaurant_id, did)
            dname, uprice = order_dish_meta[did]
            st = dish_stats.get(key)
            if st is None:
                dish_stats[key] = {
                    "restaurant_id": o.restaurant_id,
                    "dish_id": did,
                    "hist_name": dname,
                    "order_count": 1,
                    "delivered_count": 1 if is_delivered else 0,
                    "total_quantity": qty,
                    "last_quantity": qty,
                    "last_price": uprice,
                    "last_ordered_at": placed_ts,
                }
            else:
                st["order_count"] += 1
                if is_delivered:
                    st["delivered_count"] += 1
                st["total_quantity"] += qty
                if placed_ts >= st["last_ordered_at"]:
                    st["last_ordered_at"] = placed_ts
                    st["last_quantity"] = qty
                    st["last_price"] = uprice
                    st["hist_name"] = dname

        if len(order_dish_qty) >= 2:
            combo_key = (o.restaurant_id, tuple(sorted(order_dish_qty.keys())))
            combo_counts[combo_key] += 1
            if combo_key not in combo_last_ts or placed_ts > combo_last_ts[combo_key]:
                combo_last_ts[combo_key] = placed_ts

    # Rank strictly: frequency desc -> recency desc -> delivered_count desc -> dish_id asc.
    ranked_raw = sorted(
        dish_stats.values(),
        key=lambda st: (
            -st["order_count"],
            -st["last_ordered_at"].timestamp(),
            -st["delivered_count"],
            st["dish_id"],
        ),
    )

    recommended: list[DishPreference] = []
    for st in ranked_raw[:max_dishes]:
        rid = st["restaurant_id"]
        did = st["dish_id"]
        rest_obj = restaurants_by_id.get(rid)
        dish_obj = dishes_by_id.get(did)

        rest_exists = rest_obj is not None
        rest_is_open = bool(rest_obj.is_open) if rest_obj else False
        dish_exists = dish_obj is not None and dish_obj.restaurant_id == rid
        dish_available = rest_exists and rest_is_open and dish_exists

        current_price = int(dish_obj.price) if dish_exists else None
        hist_price = int(st["last_price"])
        price_changed = current_price is not None and current_price != hist_price
        price_delta = (current_price - hist_price) if price_changed and current_price is not None else None

        blocked_reasons: list[str] = []
        diet_ok = False
        allergens_ok = False
        conflicting_allergens: list[str] = []
        is_safe = False
        eta_min: int | None = None

        if not rest_exists:
            blocked_reasons.append("RESTAURANT_NOT_FOUND")
        elif not rest_is_open:
            blocked_reasons.append("RESTAURANT_CLOSED")

        if not dish_exists:
            blocked_reasons.append("DISH_UNAVAILABLE")
        else:
            safety = evaluate_dish_safety(principal.diet, principal_allergens, dish_obj)
            diet_ok = bool(safety.diet_ok)
            allergens_ok = bool(safety.allergens_ok)
            conflicting_allergens = list(safety.conflicting_allergens)
            is_safe = bool(safety.is_safe)
            blocked_reasons.extend(safety.blocked_reasons)
            if rest_obj is not None:
                _, _, eta_min, _ = calculate_eta_minutes(
                    preparation_minutes=dish_obj.prep_minutes,
                    origin_lat=principal.lat,
                    origin_lng=principal.lng,
                    dest_lat=rest_obj.lat,
                    dest_lng=rest_obj.lng,
                    travel_speed_kmh=speed_kmh,
                )

        over_budget = (
            current_price is not None
            and principal.default_budget is not None
            and current_price > principal.default_budget
        )
        eligible = rest_exists and rest_is_open and dish_exists and is_safe
        rname = rest_obj.name if rest_obj else rid
        dname = dish_obj.name if dish_exists else st["hist_name"]

        freq_phrase = _format_times(st["order_count"])
        reason_parts = [f"Ordered {freq_phrase} from {rname}"]
        if st["delivered_count"] > 0 and st["delivered_count"] < st["order_count"]:
            reason_parts.append(f"({st['delivered_count']} delivered)")
        if price_changed and current_price is not None:
            reason_parts.append(f"Price changed from ₹{hist_price} to ₹{current_price}.")
        if not eligible:
            if not rest_exists:
                reason_parts.append("Restaurant is no longer in the catalog.")
            elif not rest_is_open:
                reason_parts.append("Restaurant is currently closed.")
            elif not dish_exists:
                reason_parts.append("Dish is no longer available on the current menu.")
            elif not allergens_ok:
                reason_parts.append(
                    f"Blocked by your allergen restriction ({', '.join(conflicting_allergens)})."
                )
            elif not diet_ok:
                reason_parts.append(f"No longer matches your {principal.diet} diet.")

        recommended.append(
            DishPreference(
                dish_id=did,
                dish_name=dname,
                restaurant_id=rid,
                restaurant_name=rname,
                order_count=st["order_count"],
                delivered_count=st["delivered_count"],
                total_quantity=st["total_quantity"],
                last_quantity=st["last_quantity"],
                last_ordered_at=st["last_ordered_at"].isoformat(),
                historical_unit_price=hist_price,
                current_price=current_price,
                price_changed=price_changed,
                price_delta=price_delta,
                restaurant_exists=rest_exists,
                restaurant_is_open=rest_is_open,
                dish_available=dish_available,
                veg_type=dish_obj.veg_type if dish_exists else None,
                jain_friendly=bool(dish_obj.jain_friendly) if dish_exists else None,
                allergens=list(dish_obj.allergens or ()) if dish_exists else [],
                prep_minutes=int(dish_obj.prep_minutes) if dish_exists else None,
                estimated_eta_minutes=eta_min,
                diet_ok=diet_ok,
                allergens_ok=allergens_ok,
                conflicting_allergens=conflicting_allergens,
                is_safe=is_safe,
                over_budget=over_budget,
                eligible_to_add=eligible,
                blocked_reasons=blocked_reasons,
                reason_summary=" — ".join(reason_parts[:1])
                + (". " + " ".join(reason_parts[1:]) if len(reason_parts) > 1 else "."),
            )
        )

    # Repeated combos (>= 2 orders containing the exact same set of 2+ dishes).
    repeated_combos: list[ComboPreference] = []
    for (rid, dids), cnt in sorted(
        combo_counts.items(),
        key=lambda kv: (-kv[1], -combo_last_ts[kv[0]].timestamp(), kv[0]),
    ):
        if cnt < 2:
            continue
        rest_obj = restaurants_by_id.get(rid)
        repeated_combos.append(
            ComboPreference(
                restaurant_id=rid,
                restaurant_name=rest_obj.name if rest_obj else rid,
                dish_ids=list(dids),
                dish_names=[
                    dishes_by_id[d].name if d in dishes_by_id else combo_names.get((rid, d), d)
                    for d in dids
                ],
                order_count=cnt,
                last_ordered_at=combo_last_ts[(rid, dids)].isoformat(),
            )
        )
        if len(repeated_combos) >= 3:
            break

    # Detect ambiguity across tied top eligible dishes or multiple top restaurants when unscoped.
    is_ambiguous = False
    ambiguity_reason: str | None = None
    eligible_recs = [d for d in recommended if d.eligible_to_add]
    if len(eligible_recs) >= 2 and eligible_recs[0].order_count == eligible_recs[1].order_count:
        is_ambiguous = True
        ambiguity_reason = (
            f"You have ordered {eligible_recs[0].dish_name} and {eligible_recs[1].dish_name} "
            f"equally often ({_format_times(eligible_recs[0].order_count)} each)."
        )
    elif (
        resolved_rid is None
        and len(top_restaurants) >= 2
        and top_restaurants[0].order_count == top_restaurants[1].order_count
    ):
        is_ambiguous = True
        ambiguity_reason = (
            f"You have ordered from {top_restaurants[0].restaurant_name} and "
            f"{top_restaurants[1].restaurant_name} equally often "
            f"({_format_times(top_restaurants[0].order_count)} each)."
        )

    # Offer safe live alternatives ONLY when the top remembered dish is blocked/unavailable
    # and the restaurant is currently open.
    safe_alternatives: list[SafeAlternativeDish] = []
    if recommended and not recommended[0].eligible_to_add:
        alt_rid = recommended[0].restaurant_id
        alt_rest = restaurants_by_id.get(alt_rid)
        if alt_rest is not None and alt_rest.is_open:
            remembered_ids = {d.dish_id for d in recommended}
            candidates = sorted(
                (
                    d
                    for d in live_dishes_rows
                    if d.restaurant_id == alt_rid and d.id not in remembered_ids
                ),
                key=lambda d: (int(d.price), d.id),
            )
            for cand in candidates:
                safety = evaluate_dish_safety(principal.diet, principal_allergens, cand)
                if not safety.is_safe:
                    continue
                _, _, c_eta, _ = calculate_eta_minutes(
                    preparation_minutes=cand.prep_minutes,
                    origin_lat=principal.lat,
                    origin_lng=principal.lng,
                    dest_lat=alt_rest.lat,
                    dest_lng=alt_rest.lng,
                    travel_speed_kmh=speed_kmh,
                )
                safe_alternatives.append(
                    SafeAlternativeDish(
                        dish_id=cand.id,
                        name=cand.name,
                        price=int(cand.price),
                        veg_type=cand.veg_type,
                        jain_friendly=bool(cand.jain_friendly),
                        allergens=list(cand.allergens or ()),
                        prep_minutes=int(cand.prep_minutes),
                        estimated_eta_minutes=c_eta,
                    )
                )
                if len(safe_alternatives) >= max_alternatives:
                    break

    target_rest_obj = restaurants_by_id.get(resolved_rid) if resolved_rid else None
    top = recommended[0] if recommended else None
    if top is None:
        summary = "No previous dishes found to recommend."
    elif not top.eligible_to_add:
        summary = f"Your usual dish ({top.dish_name} from {top.restaurant_name}) is currently unavailable or blocked: {top.reason_summary}"
    elif is_ambiguous and ambiguity_reason:
        summary = f"{ambiguity_reason} Which one would you like to add to your cart?"
    else:
        price_note = (
            f" Current price is ₹{top.current_price} (previously ₹{top.historical_unit_price})."
            if top.price_changed and top.current_price is not None
            else f" Current price is ₹{top.current_price}."
        )
        summary = (
            f"You've ordered {top.dish_name} from {top.restaurant_name} "
            f"{_format_times(top.order_count)}.{price_note} Would you like me to add it to your cart?"
        )

    return PreferenceMemoryResult(
        has_history=True,
        total_qualifying_orders=len(qualifying_orders),
        target_restaurant_id=resolved_rid,
        target_restaurant_name=target_rest_obj.name if target_rest_obj else None,
        target_restaurant_query=restaurant_query,
        target_restaurant_found=target_rest_obj is not None,
        target_restaurant_is_open=bool(target_rest_obj.is_open) if target_rest_obj else None,
        top_restaurants=top_restaurants[:5],
        recommended_dishes=recommended,
        repeated_combos=repeated_combos,
        safe_alternatives=safe_alternatives,
        is_ambiguous=is_ambiguous,
        ambiguity_reason=ambiguity_reason,
        requires_user_approval=True,
        summary=summary,
    )
