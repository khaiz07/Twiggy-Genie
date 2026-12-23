"""Server-Sent Events (SSE) formatting helpers for chat streaming."""

from __future__ import annotations

import json
from typing import Any


def format_sse(event: str, data: dict[str, Any]) -> str:
    """Format a single SSE frame with JSON-encoded payload."""
    serialized = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {serialized}\n\n"
