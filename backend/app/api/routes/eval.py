from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.auth import EvalTokenRequest, EvalTokenResponse
from backend.app.services.auth_service import create_eval_user_and_token

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post(
    "/token",
    response_model=EvalTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Create an isolated evaluation user and return a 24h bearer token",
)
def issue_eval_token(
    payload: EvalTokenRequest,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    raw_token = create_eval_user_and_token(db, payload)
    return EvalTokenResponse(token=raw_token)
