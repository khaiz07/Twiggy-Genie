from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CreateChatSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=120)

    @field_validator("title", mode="before")
    @classmethod
    def _v_title(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("title must be a string.")
        clean = value.strip()
        return clean if clean else None


class ChatUiAction(BaseModel):
    """Explicit user-initiated UI confirmation action (cannot be forged by the LLM)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["confirm_order", "cancel_order", "track_order"]
    confirmation_id: str | None = Field(default=None, max_length=256)
    high_value_confirmed: bool = False
    order_id: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("high_value_confirmed", mode="before")
    @classmethod
    def _v_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("high_value_confirmed must be a boolean.")
        return value

    @field_validator("confirmation_id", "order_id", "reason", mode="before")
    @classmethod
    def _v_opt_str(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Value must be a string.")
        clean = value.strip()
        return clean if clean else None


class SendChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(default="", max_length=2000)
    ui_action: ChatUiAction | None = None

    @field_validator("content", mode="before")
    @classmethod
    def _v_content(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("content must be a string.")
        return value.strip()

    def validate_action_or_content(self) -> None:
        if not self.content and self.ui_action is None:
            raise ValueError("Either non-empty message content or a ui_action is required.")


class ChatSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    ui_payload: dict[str, Any] | None = None
    latency_ms: int | None = None
    token_usage: dict[str, Any] | None = None
    created_at: datetime


class ChatSessionDetailResponse(BaseModel):
    session: ChatSessionResponse
    messages: list[ChatMessageResponse]


class TranscriptionResponse(BaseModel):
    text: str
    mime_type: str
    max_duration_seconds: int = 30
