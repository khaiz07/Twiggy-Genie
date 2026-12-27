from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from backend.app.api.deps import get_current_principal
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.schemas.suggestions import SmartSuggestionsResponse
from backend.app.services.suggestions_service import get_smart_suggestions

router = APIRouter(prefix="/api/suggestions", tags=["Suggestions"])


@router.get(
    "",
    response_model=SmartSuggestionsResponse,
    status_code=status.HTTP_200_OK,
    summary="Time-of-day and weather-aware dish suggestions guarded by user profile",
)
def fetch_smart_suggestions(
    hour: int | None = Query(default=None, ge=0, le=23, description="User local hour (0-23)."),
    limit: int = Query(default=6, ge=1, le=12),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> SmartSuggestionsResponse:
    return get_smart_suggestions(db, principal, local_hour=hour, limit=limit)
