from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from backend.app.api.deps import get_current_principal
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.schemas.auth import (
    AuthSessionResponse,
    LoginRequest,
    LogoutResponse,
    ProfileUpdateRequest,
    RegisterRequest,
    UserProfileResponse,
)
from backend.app.services.auth_service import (
    get_user_profile,
    login_user,
    register_user,
    revoke_token,
    update_user_profile,
)

router = APIRouter(tags=["Authentication & Profile"])


@router.post(
    "/api/auth/register",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user account",
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> AuthSessionResponse:
    raw_token, user = register_user(db, payload)
    return AuthSessionResponse(
        token=raw_token,
        user=UserProfileResponse.model_validate(user),
    )


@router.post(
    "/api/auth/login",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate and issue a 7-day session token",
)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthSessionResponse:
    raw_token, user = login_user(db, payload)
    return AuthSessionResponse(
        token=raw_token,
        user=UserProfileResponse.model_validate(user),
    )


@router.post(
    "/api/auth/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke the active bearer token",
)
def logout(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> LogoutResponse:
    revoke_token(db, token_id=principal.token_id, user_id=principal.user_id)
    return LogoutResponse(ok=True)


@router.get(
    "/api/profile",
    response_model=UserProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve the authenticated user's profile",
)
def get_profile(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> UserProfileResponse:
    user = get_user_profile(db, principal)
    return UserProfileResponse.model_validate(user)


@router.patch(
    "/api/profile",
    response_model=UserProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Update the authenticated user's profile",
)
def patch_profile(
    payload: ProfileUpdateRequest,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> UserProfileResponse:
    user = update_user_profile(db, principal, payload)
    return UserProfileResponse.model_validate(user)
