"""Private paper-strategy controls, signals and measured outcomes."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.api.auth import require_admin

router = APIRouter(
    prefix="/v1/strategies", tags=["strategies"], dependencies=[Depends(require_admin)]
)
Symbol = Annotated[
    str, Query(pattern=r"^[A-Z0-9]{2,10}_[A-Z0-9]{2,10}$", max_length=20)
]
Setup = Annotated[str | None, Query(min_length=1, max_length=40)]
PageSize = Annotated[int, Query(ge=1, le=500)]


async def _repository(request):
    repo = getattr(request.app.state, "strategy_repo", None)
    if repo is None or not await repo.ready():
        raise HTTPException(
            503,
            "Apply sql/oracle_strategies.sql and sql/oracle_candle_evidence.sql, then verify storage.",
        )
    return repo


@router.get("/state")
async def state(request: Request, symbol: Symbol = "XAU_USD"):
    service = getattr(request.app.state, "strategies", None)
    if service is None:
        raise HTTPException(503, "The strategy service is unavailable.")
    board = service.snapshot(symbol)
    if board is None:
        raise HTTPException(404, "This symbol has no configured strategy board.")
    return board


class BiasSelection(BaseModel):
    side: Literal["BUY", "SELL", "OFF"]

@router.post("/bias")
async def set_bias(selection: BiasSelection, request: Request):
    service = getattr(request.app.state, "strategies", None)
    if service is None:
        raise HTTPException(503, "The strategy service is unavailable.")
    try:
        return await service.set_bias(selection.side)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc

@router.get("/events")
async def events(
    request: Request,
    symbol: Symbol = "XAU_USD",
    setup: Setup = None,
    after: Annotated[int | None, Query(ge=0)] = None,
    limit: PageSize = 100,
):
    repo = await _repository(request)
    return await repo.events(symbol, after=after, limit=limit, setup=setup)

@router.get("/trades")
async def trades(
    request: Request,
    symbol: Symbol = "XAU_USD",
    setup: Setup = None,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: PageSize = 100,
):
    repo = await _repository(request)
    return await repo.trades(symbol, before=before, limit=limit, setup=setup)

@router.get("/stats")
async def stats(request: Request, symbol: Symbol = "XAU_USD", setup: Setup = None):
    repo = await _repository(request)
    return await repo.stats(symbol, setup=setup)
