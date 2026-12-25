from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.core.errors import ValidationDomainError
from backend.app.core.geo import (
    normalize_allergens,
    normalize_city,
    normalize_diet,
    normalize_email,
)


def _as_value_error(fn, value: Any) -> Any:
    try:
        return fn(value)
    except ValidationDomainError as exc:
        raise ValueError(exc.message) from exc


def _validate_positive_int_not_bool(value: Any, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be a positive integer.")
    if value <= 0:
        raise ValueError(f"{field_name} must be greater than 0.")
    return value


def _validate_coord(value: float | None, *, name: str, min_val: float, max_val: float) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a valid number.")
    fval = float(value)
    if not math.isfinite(fval) or not (min_val <= fval <= max_val):
        raise ValueError(f"{name} must be between {min_val} and {max_val}.")
    return fval


class EvalTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet: str
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int | None = None

    @field_validator("diet", mode="before")
    @classmethod
    def _v_diet(cls, value: Any) -> str:
        return _as_value_error(normalize_diet, value)

    @field_validator("city", mode="before")
    @classmethod
    def _v_city(cls, value: Any) -> str:
        return _as_value_error(normalize_city, value)

    @field_validator("allergens", mode="before")
    @classmethod
    def _v_allergens(cls, value: Any) -> list[str]:
        return _as_value_error(normalize_allergens, value)

    @field_validator("budget", mode="before")
    @classmethod
    def _v_budget(cls, value: Any) -> int | None:
        return _validate_positive_int_not_bool(value, field_name="budget")


class EvalTokenResponse(BaseModel):
    """Exact mandatory response contract for POST /api/eval/token."""

    token: str


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(default="User", min_length=1, max_length=120)
    city: str
    address: str = Field(default="", max_length=500)
    lat: float | None = None
    lng: float | None = None
    diet: str
    allergens: list[str] = Field(default_factory=list)
    default_budget: int | None = None

    @field_validator("email", mode="before")
    @classmethod
    def _v_email(cls, value: Any) -> str:
        return _as_value_error(normalize_email, value)

    @field_validator("full_name", mode="before")
    @classmethod
    def _v_full_name(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("full_name must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("full_name must not be blank.")
        return clean

    @field_validator("address", mode="before")
    @classmethod
    def _v_address(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("address must be a string.")
        return value.strip()

    @field_validator("city", mode="before")
    @classmethod
    def _v_city(cls, value: Any) -> str:
        return _as_value_error(normalize_city, value)

    @field_validator("diet", mode="before")
    @classmethod
    def _v_diet(cls, value: Any) -> str:
        return _as_value_error(normalize_diet, value)

    @field_validator("allergens", mode="before")
    @classmethod
    def _v_allergens(cls, value: Any) -> list[str]:
        return _as_value_error(normalize_allergens, value)

    @field_validator("default_budget", mode="before")
    @classmethod
    def _v_budget(cls, value: Any) -> int | None:
        return _validate_positive_int_not_bool(value, field_name="default_budget")

    @field_validator("lat", mode="before")
    @classmethod
    def _v_lat(cls, value: Any) -> float | None:
        return _validate_coord(value, name="lat", min_val=-90.0, max_val=90.0)

    @field_validator("lng", mode="before")
    @classmethod
    def _v_lng(cls, value: Any) -> float | None:
        return _validate_coord(value, name="lng", min_val=-180.0, max_val=180.0)

    @model_validator(mode="after")
    def _v_coord_pair(self) -> RegisterRequest:
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Both lat and lng must be provided together.")
        return self


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def _v_email(cls, value: Any) -> str:
        return _as_value_error(normalize_email, value)


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=1, max_length=120)
    city: str | None = None
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = None
    lng: float | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    default_budget: int | None = None

    @field_validator("full_name", mode="before")
    @classmethod
    def _v_full_name(cls, value: Any) -> str | None:
        if value is None:
            raise ValueError("full_name cannot be null.")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("full_name must be a non-empty string.")
        return value.strip()

    @field_validator("city", mode="before")
    @classmethod
    def _v_city(cls, value: Any) -> str | None:
        if value is None:
            raise ValueError("city cannot be null.")
        return _as_value_error(normalize_city, value)

    @field_validator("address", mode="before")
    @classmethod
    def _v_address(cls, value: Any) -> str | None:
        if value is None:
            raise ValueError("address cannot be null.")
        if not isinstance(value, str):
            raise ValueError("address must be a string.")
        return value.strip()

    @field_validator("diet", mode="before")
    @classmethod
    def _v_diet(cls, value: Any) -> str | None:
        if value is None:
            raise ValueError("diet cannot be null.")
        return _as_value_error(normalize_diet, value)

    @field_validator("allergens", mode="before")
    @classmethod
    def _v_allergens(cls, value: Any) -> list[str] | None:
        if value is None:
            raise ValueError("allergens cannot be null.")
        return _as_value_error(normalize_allergens, value)

    @field_validator("default_budget", mode="before")
    @classmethod
    def _v_budget(cls, value: Any) -> int | None:
        return _validate_positive_int_not_bool(value, field_name="default_budget")

    @field_validator("lat", mode="before")
    @classmethod
    def _v_lat(cls, value: Any) -> float | None:
        return _validate_coord(value, name="lat", min_val=-90.0, max_val=90.0)

    @field_validator("lng", mode="before")
    @classmethod
    def _v_lng(cls, value: Any) -> float | None:
        return _validate_coord(value, name="lng", min_val=-180.0, max_val=180.0)

    @model_validator(mode="after")
    def _v_coord_pair(self) -> ProfileUpdateRequest:
        has_lat = "lat" in self.model_fields_set
        has_lng = "lng" in self.model_fields_set
        if has_lat != has_lng or (has_lat and (self.lat is None or self.lng is None)):
            raise ValueError("Both non-null lat and lng must be provided together.")
        return self


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str | None
    full_name: str
    city: str
    address: str
    lat: float
    lng: float
    diet: str
    allergens: list[str]
    default_budget: int | None
    profile_version: int
    is_eval_user: bool
    created_at: datetime
    updated_at: datetime


class AuthSessionResponse(BaseModel):
    token: str
    user: UserProfileResponse


class LogoutResponse(BaseModel):
    ok: bool = True


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str

    @field_validator("email", mode="before")
    @classmethod
    def _v_email(cls, value: Any) -> str:
        return _as_value_error(normalize_email, value)


class ForgotPasswordResponse(BaseModel):
    demo_mode: bool = True
    message: str
    expires_in_minutes: int
    expires_at: datetime | None = None
    reset_token: str | None = None
    reset_link: str | None = None


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

    @field_validator("token", mode="before")
    @classmethod
    def _v_token(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("Reset token must be a string.")
        clean = value.strip()
        if not clean:
            raise ValueError("Reset token must not be blank.")
        if not clean.startswith("rst_") or len(clean) <= 4:
            raise ValueError("Invalid reset token format.")
        return clean

    @model_validator(mode="after")
    def _v_passwords_match(self) -> ResetPasswordRequest:
        if self.new_password != self.confirm_password:
            raise ValueError("Passwords do not match.")
        return self


class ResetPasswordResponse(BaseModel):
    ok: bool = True
    message: str
