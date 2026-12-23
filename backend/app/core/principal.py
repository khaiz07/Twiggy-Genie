from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Principal:
    """Immutable authenticated caller context shared by REST routes and MCP tools."""

    user_id: uuid.UUID
    token_id: uuid.UUID
    token_type: str
    email: str | None
    full_name: str
    city: str
    address: str
    lat: float
    lng: float
    diet: str
    allergens: tuple[str, ...]
    default_budget: int | None
    profile_version: int
    is_eval_user: bool
