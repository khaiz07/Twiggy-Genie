from __future__ import annotations

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from backend.app.core.errors import AuthInvalidError, AuthRequiredError
from backend.app.core.principal import Principal
from backend.app.core.security import parse_bearer_header
from backend.app.db import get_db
from backend.app.services.auth_service import authenticate_token


def get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def get_current_principal(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
) -> Principal:
    """Resolve authenticated Principal strictly from Authorization: Bearer <token>."""
    raw_token, error_code = parse_bearer_header(authorization)
    if error_code == "AUTH_REQUIRED":
        raise AuthRequiredError()
    if error_code == "AUTH_INVALID" or raw_token is None:
        raise AuthInvalidError("Malformed Authorization header. Expected 'Bearer <token>'.")
    return authenticate_token(db, raw_token)
