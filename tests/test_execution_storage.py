"""Execution journal and authenticated ASGI contracts, without a wallet or network."""

import asyncio
import json
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import oracledb
from fastapi import FastAPI

from app.api.routes.execution import router
from app.store.execution import BOOK, ExecutionRepository
from app.store.schema import split_blocks
from app.store.strategy_repo import CheckpointConflict


class _Lob:
    def __init__(self, tx, body):
        self.tx, self.body = tx, body

    async def read(self):
        assert self.tx.open, "LOB was read after releasing the connection"
        return self.body


class _Cursor:
    def __init__(self, tx):
        self.tx = tx
        self.sizes = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def setinputsizes(self, **sizes):
        self.sizes = sizes

    def _binds(self, sql, values):
        names = set(re.findall(r":([a-zA-Z][a-zA-Z0-9_]*)", sql))
        assert names == set(values), (sql, names, set(values))
        assert not names.intersection(
            {"date", "row", "offset", "order", "select", "count", "from", "group"}
        )
        if "body" in values:
            assert self.sizes["body"] == oracledb.DB_TYPE_CLOB
            json.loads(values["body"])

    async def executemany(self, sql, rows):
        assert "merge into pe_exec_records" in sql.lower()
        assert self.sizes["net"] == self.sizes["ok"] == oracledb.DB_TYPE_NUMBER
        for values in rows:
            self._binds(sql, values)
            assert values["book"] == BOOK
            assert values["ok"] in (None, 0, 1)
            self.tx.records[values["rid"]] = values.copy()
        if self.tx.db.fail:
            raise RuntimeError("Simulated transaction failure")

    async def execute(self, sql, args=None):
        args = args or {}
        self._binds(sql, args)
        sql = " ".join(sql.lower().split())
        tx = self.tx
        self.rows = []
        if sql.startswith("select record_id from pe_exec_records where 1=0"):
            return
        assert args["book"] == BOOK
        if sql.startswith("begin"):
            tx.states.setdefault(BOOK, (0, None, None))
        elif sql.startswith("select revision,payload"):
            if BOOK in tx.states:
                rev, _, body = tx.states[BOOK]
                self.rows = [(rev, self._payload(body))]
        elif sql.startswith("select revision,commit_id"):
            assert "for update" in sql
            if BOOK in tx.states:
                self.rows = [tx.states[BOOK][:2]]
        elif sql.startswith("update pe_exec_state"):
            tx.states[BOOK] = args["rev"], args["digest"], args["body"]
        else:
            assert "from pe_exec_records where book_id=:book" in sql
            assert "kind in ('strategy','forecast')" in sql
            assert ("kind=:k" in sql) == ("k" in args)
            assert ("day_ist=:dt" in sql) == ("dt" in args)
            rows = [
                v
                for v in tx.records.values()
                if v["book"] == BOOK
                and v["kind"] in ("strategy", "forecast")
                and v["kind"] == args.get("k", v["kind"])
                and v["day_"] == args.get("dt", v["day_"])
            ]

            def group(r):
                return (
                    r["ikey"].split("-", 1)[0] if r["kind"] == "forecast" else r["ikey"]
                )

            if "group by" in sql:
                assert "count(correct_flag)" in sql and "sum(correct_flag)" in sql
                for key in sorted({group(r) for r in rows}):
                    same = [r for r in rows if group(r) == key]
                    scores = [r["ok"] for r in same if r["ok"] is not None]
                    net = [r["net"] for r in same if r["net"] is not None]
                    skipped = sum(
                        r["st"] in ("SKIP", "INTERRUPTED", "MISSED", "UNSCORED")
                        for r in same
                    )
                    self.rows.append(
                        (
                            key,
                            len(scores),
                            sum(scores),
                            sum(net) if net else None,
                            skipped,
                        )
                    )
            else:
                assert "order by ts_ms desc,record_id desc" in sql
                assert "offset :skip_ rows fetch next :take_ rows only" in sql
                rows.sort(key=lambda v: (v["ms"], v["rid"]), reverse=True)
                for r in rows[args["skip_"] : args["skip_"] + args["take_"]]:
                    self.rows.append(
                        (
                            r["rid"],
                            r["ms"],
                            r["day_"],
                            r["kind"],
                            group(r),
                            r["side_"],
                            r["st"],
                            r["net"],
                            r["ok"],
                            self._payload(r["body"]),
                        )
                    )

    def _payload(self, body):
        return json.loads(body) if self.tx.db.materialized else _Lob(self.tx, body)

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class _Transaction:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        self.states, self.records = deepcopy(self.db.image)
        self.open = True
        return self

    async def __aexit__(self, *_):
        self.open = False

    def cursor(self):
        return _Cursor(self)

    async def commit(self):
        self.db.image = self.states, self.records
        self.db.commits += 1


class _DB:
    def __init__(self):
        self.image = {}, {}
        self.pool = SimpleNamespace(acquire=lambda: _Transaction(self))
        self.fail = self.materialized = False
        self.commits = 0

    async def _run(self, fn):
        return await fn()


def _record(kind, key, t, state, *, correct=None, net=None, day="2026-12-14"):
    return {
        "id": f"{BOOK}:{kind}:{day}:{key}",
        "key": key,
        "kind": kind,
        "day": day,
        "ts_ms": t,
        "status": state,
        "correct": correct,
        "net": net,
        "side": "SELL",
        "detail": {"status": state},
    }


def test_execution_checkpoint_retry_rollback_projection_and_json():
    async def run():
        db = _DB()
        repo = ExecutionRepository(db)
        assert await repo.load() == (0, None)
        state = {"sequence": 5, "data": "x" * 48000}
        pending = _record("forecast", "15m-60000", 60_000, "PENDING")
        entries = [
            pending,
            _record("minute", "1", 1, "CLOSED"),
            _record("event", "2", 2, "READY"),
        ]
        assert await repo.save(0, state, entries) == 1
        assert await repo.save(0, state, entries) == 1
        assert db.commits == 1
        assert await repo.load() == (1, state)
        try:
            await repo.save(0, state, [])
        except CheckpointConflict:
            pass
        else:
            raise AssertionError("A stale writer committed a different batch")
        scored = _record("forecast", "15m-60000", 60_000, "WRONG", correct=False)
        new = {"sequence": 6}
        db.fail = True
        try:
            await repo.save(1, new, [scored])
        except RuntimeError as error:
            assert "Simulated transaction failure" in str(error)
        else:
            raise AssertionError("Failed record update reached the checkpoint")
        db.fail = False
        assert await repo.load() == (1, state)
        journal = await repo.history("all", None, 1, 0)
        assert not journal["more"] and journal["items"][0]["correct"] is None
        assert journal["summary"][0]["n"] == 0
        assert await repo.save(1, new, [scored]) == 2
        db.materialized = True
        recovered = ExecutionRepository(db)
        assert await recovered.load() == (2, new)
        final = await recovered.history("forecast", None, 10, 0)
        assert len(final["items"]) == 1 and final["items"][0]["correct"] is False
        assert final["items"][0]["detail"] == {"status": "WRONG"}
        assert final["summary"] == [
            {"key": "15m", "n": 1, "correct": 0, "net": None, "skipped": 0}
        ]

    asyncio.run(run())


def test_execution_auth_bounds_and_history_pagination():
    async def run():
        db = _DB()
        repo = ExecutionRepository(db)
        await repo.save(
            0,
            {"sequence": 7},
            [
                _record("strategy", "19:00", 10, "TARGET", correct=True, net=9),
                _record("strategy", "19:00", 20, "SKIP", day="2026-12-15"),
                _record("strategy", "18:30", 9, "STOP", correct=False, net=-3),
                _record("forecast", "30m-100", 10, "CORRECT", correct=True),
                _record("forecast", "30m-101", 11, "UNSCORED"),
                _record("quotes", "first", 40, "ORDERED"),
            ],
        )
        app = FastAPI()
        app.include_router(router)
        app.state.settings = SimpleNamespace(ADMIN_API_KEY="test-paper-admin")
        app.state.execution = SimpleNamespace(
            snapshot=lambda: {"mode": "PAPER"}, loaded=False, repo=repo
        )
        base = "/v1/execution"
        hist = base + "/history"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            for url in (base, hist):
                assert (await c.get(url)).status_code == 401
                assert (
                    await c.get(url, headers={"X-Admin-Key": "incorrect"})
                ).status_code == 401
            c.headers["X-Admin-Key"] = "test-paper-admin"
            assert (await c.get(base)).json() == {"mode": "PAPER"}
            assert (await c.get(hist)).status_code == 503
            app.state.execution.loaded = True
            for params in [
                "kind=minute",
                "offset=-1",
                "limit=251",
                "limit=0",
                "offset=10000001",
                "day=2026-02-30",
            ]:
                assert (await c.get(hist + "?" + params)).status_code == 422
            page = (await c.get(hist + "?limit=2")).json()
            assert page["more"] and [r["status"] for r in page["items"]] == [
                "SKIP",
                "UNSCORED",
            ]
            assert [s for s in page["summary"] if s["key"] == "19:00"] == [
                {"key": "19:00", "correct": 1, "n": 1, "net": 9, "skipped": 1}
            ]
            second = (await c.get(hist + "?limit=3&offset=2")).json()
            assert not second["more"] and second["summary"] == page["summary"]
            assert [r["status"] for r in second["items"]] == [
                "TARGET",
                "CORRECT",
                "STOP",
            ]
            detail = (await c.get(hist + "?kind=strategy&day=2026-12-14")).json()
            assert [r["net"] for r in detail["items"]] == [9, -3]
            assert all(r["skipped"] == 0 for r in detail["summary"])
            assert (await c.get(hist + "?kind=forecast&day=2026-12-15")).json() == {
                "items": [],
                "summary": [],
                "more": False,
            }

    asyncio.run(run())


def test_execution_migration_additive_and_repeatable():
    content = (
        Path(__file__).resolve().parents[1] / "sql/oracle_execution.sql"
    ).read_text(encoding="utf-8-sig")
    blocks = split_blocks(content)
    assert len(blocks) >= 4 and all(
        b.startswith("BEGIN") and b.endswith("END;") and "-955" in b for b in blocks
    )
    assert all(
        "create table " + k in content.lower()
        for k in ("pe_exec_state", "pe_exec_records")
    )
    assert not re.search(r"\b(drop|delete|truncate)\b", content, re.IGNORECASE)
