"""Private paper Execution board and persisted forecast/strategy results."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.auth import require_admin
from app.core import logs

router = APIRouter(
    prefix="/v1/execution", tags=["execution"], dependencies=[Depends(require_admin)]
)


@router.get("")
async def board(request: Request):
    return request.app.state.execution.snapshot()


@router.get("/history")
async def history(
    request: Request,
    kind: Literal["all", "strategy", "forecast"] = "all",
    day: date | None = None,
    limit: int = Query(100, ge=1, le=250),
    offset: int = Query(0, ge=0, le=10_000_000),
):
    service = request.app.state.execution
    if not service.loaded:
        raise HTTPException(
            503,
            "Execution storage unavailable. Check Oracle and sql/oracle_execution.sql.",
        )
    try:
        return await service.repo.history(
            kind, day.isoformat() if day else None, limit, offset
        )
    except Exception as exc:
        logs.error_throttled("execution-history", "Execution history unavailable.", exc)
        raise HTTPException(
            503, "Could not read Execution history. Check database availability."
        ) from exc
