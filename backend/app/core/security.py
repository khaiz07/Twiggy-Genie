from __future__ import annotations

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

TOKEN_PREFIX = "twg_"
RESET_TOKEN_PREFIX = "rst_"
_PASSWORD_HASHER = PasswordHasher()  # Defaults to Argon2id in argon2-cffi
# Precomputed dummy Argon2id hash to equalize timing when login email does not exist.
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("twiggy_genie_dummy_timing_guard")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Verify a password against an Argon2id hash in constant-time fashion."""
    target_hash = password_hash if password_hash else _DUMMY_PASSWORD_HASH
    try:
        verified = _PASSWORD_HASHER.verify(target_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return bool(password_hash) and verified


def generate_bearer_token() -> str:
    """Generate an opaque CSPRNG bearer token prefixed with `twg_` (256-bit entropy)."""
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def generate_password_reset_token() -> str:
    """Generate a single-use CSPRNG password reset token prefixed with `rst_` (256-bit entropy)."""
    return f"{RESET_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def hash_token(raw_token: str) -> str:
    """Return the lowercase SHA-256 hex digest of a raw bearer token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def parse_bearer_header(authorization: str | None) -> tuple[str | None, str | None]:
    """Parse an HTTP Authorization header for a Bearer token.

    Returns `(token, error_code)` where `error_code` is `'AUTH_REQUIRED'` when
    missing and `'AUTH_INVALID'` when malformed.
    """
    if authorization is None or not authorization.strip():
        return None, "AUTH_REQUIRED"
    parts = authorization.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        return None, "AUTH_INVALID"
    return parts[1], None
