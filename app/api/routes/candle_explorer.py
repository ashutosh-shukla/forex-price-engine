"""Authenticated history for the candle explorer and the live chart."""
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.auth import require_admin
from app.api.routes.strategies import PageSize, Symbol
from app.store.candle_explorer import read_candles, window_params

router = APIRouter(prefix="/v1/strategies/candles", tags=["strategies"], dependencies=[Depends(require_admin)])


def _db(request):
    db = getattr(request.app.state, "db", None)
    if db is None or db.pool is None:
        raise HTTPException(503, "Candle history storage is unavailable.")
    return db


@router.get("")
async def candles(request: Request, start_date: date, end_date: date, start_time: str = "00:00",
                  end_time: str = "24:00", symbol: Symbol = "XAU_USD",
                  after: Annotated[int | None, Query(ge=0)] = None, limit: PageSize = 500):
    try:
        window = window_params(start_date, end_date, start_time, end_time)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await read_candles(_db(request), symbol, limit=limit, window=window, after=after)


@router.get("/recent")
async def recent(request: Request, symbol: Symbol = "XAU_USD", limit: PageSize = 120):
    return await read_candles(_db(request), symbol, limit=limit, recent=True)

