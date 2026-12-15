"""Exercise the reader routes through ASGI with the real admin dependency."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from fastapi import FastAPI
import httpx

from app.api.routes.strategies import router


def test_private_strategy_reader_auth_filters_and_bounds():
    async def check():
        app = FastAPI()
        app.include_router(router)
        app.state.settings = SimpleNamespace(ADMIN_API_KEY="test-workbench-key")
        app.state.strategies = SimpleNamespace(snapshot=lambda sym: {"symbol": sym, "cards": []} if sym=="XAU_USD" else None)
        repo = app.state.strategy_repo = SimpleNamespace(ready=AsyncMock(return_value=True),
            events=AsyncMock(return_value={"events":[],"cursor":9,"has_more":False}),
            trades=AsyncMock(return_value={"trades":[],"next_before":None}),
            stats=AsyncMock(return_value={"stats":[]}))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            prefix = "/v1/strategies/"
            for endpoint in ("state","events","trades","stats"):
                assert (await client.get(prefix+endpoint)).status_code == 401
            client.headers["X-Admin-Key"] = "test-workbench-key"
            assert (await client.get(prefix+"state")).json()["symbol"] == "XAU_USD"
            assert (await client.get(prefix+"state?symbol=EUR_USD")).status_code == 404
            assert (await client.get(prefix+"events?after=9&setup=A&limit=2")).json()["cursor"] == 9
            repo.events.assert_awaited_once_with("XAU_USD", after=9, limit=2, setup="A")
            assert (await client.get(prefix+"events?after=-1")).status_code == 422
            assert (await client.get(prefix+"trades?limit=9999")).status_code == 422
            assert (await client.get(prefix+"trades?before=18&limit=4")).json()["trades"] == []
            repo.trades.assert_awaited_once_with("XAU_USD", before=18, limit=4, setup=None)
            assert (await client.get(prefix+"stats?setup=A")).json() == {"stats":[]}
            repo.ready.return_value = False
            assert (await client.get(prefix+"events")).status_code == 503
    asyncio.run(check())

