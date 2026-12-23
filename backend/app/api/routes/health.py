from __future__ import annotations

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from backend.app.db import check_database_connectivity

router = APIRouter(prefix="/api", tags=["Health"])


@router.get(
    "/health",
    status_code=status.HTTP_200_OK,
    summary="Liveness and database readiness probe (no secrets exposed)",
)
def health_check() -> JSONResponse:
    db_ok, reason = check_database_connectivity()
    if db_ok:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok", "db": "ok", "service": "twiggy-genie"},
        )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "degraded",
            "db": "unavailable",
            "reason": reason or "DATABASE_CONNECTION_FAILED",
            "service": "twiggy-genie",
        },
    )
