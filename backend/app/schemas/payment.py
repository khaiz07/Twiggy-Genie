from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.schemas.order import OrderResponse

PaymentMethod = Literal["upi", "card", "netbanking", "cod"]


def _validate_confirmation_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("confirmation_id must be a string.")
    clean = value.strip()
    if not clean or not clean.startswith("cfm_") or len(clean) <= 4:
        raise ValueError("confirmation_id must be a valid 'cfm_' token.")
    return clean


def _sanitize_provider_label(value: Any, *, method: str) -> str:
    defaults = {
        "upi": "Demo UPI · demo.user@twiggyupi",
        "card": "Demo Card · •••• 4242",
        "netbanking": "Demo Net Banking · Demo National Bank",
        "cod": "Cash on Delivery",
    }
    if value is None:
        return defaults.get(method, "Demo Payment")
    if not isinstance(value, str):
        raise ValueError("provider_label must be a string.")
    clean = " ".join(value.strip().split())
    if not clean:
        return defaults.get(method, "Demo Payment")
    # Block accidental entry of full card-like digit sequences (12+ contiguous digits).
    digits_only = "".join(ch for ch in clean if ch.isdigit())
    if len(digits_only) >= 12:
        raise ValueError("Do not enter real card or account numbers in demo mode.")
    return clean[:80]


class InitiateDemoPaymentRequest(BaseModel):
    """Strict demo payment initiation payload.

    Amount, total, currency, and user_id are NEVER accepted from the client.
    """

    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(min_length=1, max_length=256)
    method: PaymentMethod
    provider_label: str | None = Field(default=None, max_length=80)
    high_value_confirmed: bool = False

    @field_validator("confirmation_id", mode="before")
    @classmethod
    def _v_confirmation_id(cls, value: Any) -> str:
        return _validate_confirmation_id(value)

    @field_validator("provider_label", mode="before")
    @classmethod
    def _v_provider_label(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("provider_label must be a string.")
        clean = " ".join(value.strip().split())
        if not clean:
            return None
        digits_only = "".join(ch for ch in clean if ch.isdigit())
        if len(digits_only) >= 12:
            raise ValueError("Do not enter real card or account numbers in demo mode.")
        return clean[:80]

    @field_validator("high_value_confirmed", mode="before")
    @classmethod
    def _v_hv(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("high_value_confirmed must be a boolean.")
        return value

    def resolved_provider_label(self) -> str:
        return _sanitize_provider_label(self.provider_label, method=self.method)


class ConfirmDemoPaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(min_length=1, max_length=256)
    simulate_failure: bool = False

    @field_validator("confirmation_id", mode="before")
    @classmethod
    def _v_confirmation_id(cls, value: Any) -> str:
        return _validate_confirmation_id(value)

    @field_validator("simulate_failure", mode="before")
    @classmethod
    def _v_sim_fail(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("simulate_failure must be a boolean.")
        return value


class DemoPaymentResponse(BaseModel):
    id: uuid.UUID
    transaction_ref: str
    method: str
    provider_label: str
    amount: int
    currency: str
    status: str
    order_id: uuid.UUID | None = None
    failure_reason: str | None = None
    demo_mode: bool = True
    created_at: datetime
    completed_at: datetime | None = None


class ConfirmDemoPaymentResponse(BaseModel):
    payment: DemoPaymentResponse
    order: OrderResponse | None = None
    already_processed: bool = False
    demo_mode: bool = True
