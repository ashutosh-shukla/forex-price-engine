"""Operator broker-fill journal through the real HTTP router and an in-memory Oracle double."""

import asyncio
from copy import deepcopy
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi import FastAPI

from app.api.routes.manual_fills import router
from app.store.manual_fills import summarize


class MemoryDB:
    def __init__(self, trade_id):
        self.trade_id = trade_id
        self.rows = []
        self.pool = self

    def acquire(self):
        return Connection(self)

    async def _run(self, fn):
        return await fn()


class Connection:
    def __init__(self, db):
        self.db, self.rows, self.result = db, deepcopy(db.rows), []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    async def commit(self):
        self.db.rows = self.rows

    async def execute(self, sql, params):
        if "SELECT side_code" in sql:
            self.result = [("BUY",)] if params["trade"] == self.db.trade_id else []
        elif "SELECT fill_id" in sql:
            self.result = self.rows
        elif "INSERT INTO pe_strategy_manual_fills" in sql:
            self.rows.append(
                tuple(params[k] for k in ("fill_id", "leg", "ts_ms", "price", "quantity", "fee_usd"))
            )
        else:
            raise AssertionError(sql)

    async def fetchone(self):
        return next(iter(self.result), None)

    async def fetchall(self):
        return self.result


def test_manual_journal_http_idempotence_partial_exit_and_invalid_quantities():
    async def exercise():
        tid = "f" * 32
        db = MemoryDB(tid)

        async def ready():
            return True

        app = FastAPI()
        app.include_router(router)
        app.state.settings = SimpleNamespace(ADMIN_API_KEY="test-only")
        app.state.strategy_repo = SimpleNamespace(db=db, ready=ready)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            url = "/v1/strategies/manual-fills"
            entry = dict(
                trade_id=tid,
                fill_id=str(uuid4()),
                leg="ENTRY",
                ts_ms=1000,
                price="2500.10",
                quantity="2",
                fee_usd="0.40",
            )
            assert (await client.post(url, json=entry)).status_code == 401
            client.headers.update({"X-Admin-Key": "test-only"})
            for _ in range(2):
                res = await client.post(url, json=entry)
                assert res.status_code == 200, res.text
                assert len(res.json()["fills"]) == 1
            assert (await client.post(url, json={**entry, "price": "2600"})).status_code == 409
            exit_fill = dict(
                entry,
                fill_id=str(uuid4()),
                leg="EXIT",
                price="2503.10",
                quantity="1",
                fee_usd=".10",
                ts_ms=1001,
            )
            res = await client.post(url, json=exit_fill)
            assert res.json()["summary"]["open_qty"] == 1
            assert res.json()["summary"]["realized_net_usd"] == 2.7
            assert (
                await client.post(url, json={**exit_fill, "fill_id": str(uuid4()), "quantity": "2"})
            ).status_code == 409
            assert (await client.post(url, json={**entry, "quantity": "0"})).status_code == 422
            assert (await client.get(url, params={"trade_id": "a" * 32})).status_code == 404
            assert len((await client.get(url, params={"trade_id": tid})).json()["fills"]) == 2

    asyncio.run(exercise())


def test_short_journal_average_basis_and_actual_fees():
    rows = [
        dict(fill_id="a", leg="ENTRY", ts_ms=1, price=101, quantity=1, fee_usd=1),
        dict(fill_id="b", leg="ENTRY", ts_ms=2, price=103, quantity=1, fee_usd=0),
        dict(fill_id="c", leg="EXIT", ts_ms=3, price=100, quantity=1, fee_usd=D(".25")),
    ]
    data = summarize(rows, "SELL")
    assert data["entry_vwap"] == 102 and data["realized_net_usd"] == D("1.25")
