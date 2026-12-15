"""Authenticated operator journal for trades executed separately at the broker."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.auth import require_admin
from app.api.routes.strategies import Symbol, _repository
from app.store.manual_fills import FillConflict, UnknownPaperTrade, journal

router = APIRouter(prefix="/v1/strategies/manual-fills", dependencies=[Depends(require_admin)])
TradeId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Amount = Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=8)]


class ManualFill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: Literal["XAU_USD"] = "XAU_USD"
    trade_id: TradeId
    fill_id: UUID
    leg: Literal["ENTRY", "EXIT"]
    ts_ms: Annotated[int, Field(gt=0, le=253402300799999)]
    price: Amount
    quantity: Amount
    fee_usd: Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=8)] = Decimal(0)


async def _report(request, symbol, trade_id, new_fill=None):
    repo = await _repository(request)
    try:
        return await journal(repo, symbol, trade_id, new_fill)
    except UnknownPaperTrade as exc:
        raise HTTPException(404, "The linked paper trade does not exist.") from exc
    except FillConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("")
async def read_fills(
    request: Request, trade_id: Annotated[str, Query(pattern=r"^[a-f0-9]{32}$")], symbol: Symbol = "XAU_USD"
):
    return await _report(request, symbol, trade_id)


@router.post("")
async def record_fill(request: Request, body: ManualFill):
    fill = body.model_dump(exclude={"symbol", "trade_id"})
    fill["fill_id"] = str(body.fill_id)
    return await _report(request, body.symbol, body.trade_id, fill)
