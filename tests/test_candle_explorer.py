"""Exercise bound SQL, multi-day IST windows and source precedence on a local SQL fixture."""
import json
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import date, datetime
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.candle_explorer import router
from app.store.candle_explorer import ANALYSIS, ENGINE, EVIDENCE, IST, SOURCES, minute_evidence, window_params


class Cursor:
    def __init__(self, conn):
        self.cursor = conn.cursor()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.cursor.close()

    @property
    def description(self):
        return self.cursor.description

    async def execute(self, sql, binds):
        # SQLite requires LIMIT-bearing queries in a UNION to be explicitly nested.
        sql = re.sub(r"(SELECT ts_ms FROM \(SELECT ts_ms FROM PE_.*?WHERE ROWNUM<=:count_rows)",
                     r"SELECT * FROM (\1)", sql, flags=re.DOTALL)
        sql = sql.replace("WHERE ROWNUM<=:count_rows", "LIMIT :count_rows")
        self.cursor.execute(sql, binds)

    async def fetchall(self):
        return self.cursor.fetchall()


class Store:
    def __init__(self):
        self.sql = sqlite3.connect(":memory:", check_same_thread=False)
        self.sql.create_function("MOD", 2, lambda x, y: x % y)
        self.sql.create_function("FLOOR", 1, lambda x: int(x // 1))
        self.pool = SimpleNamespace(acquire=self.acquire)
        for table, (_, names) in SOURCES.items():
            fields = ["symbol", "ts_ms"] + (["tf"] if table == ANALYSIS else []) + names
            self.sql.execute(f"CREATE TABLE {table} ({', '.join(fields)})")

    @asynccontextmanager
    async def acquire(self):
        yield SimpleNamespace(cursor=lambda: Cursor(self.sql))

    async def fetchall(self, sql):
        assert "FROM user_tables" in sql
        return [{"table_name": row[0]} for row in self.sql.execute("SELECT name FROM sqlite_master WHERE type='table'")]

    async def _run(self, fn):
        return await fn()

    def seed(self, table, when, **fields):
        row = {"symbol": "XAU_USD", "ts_ms": when, **fields}
        cols = ", ".join(row)
        marks = ",".join("?" for _ in row)
        self.sql.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))


def test_calendar_bounds_historical_source_priority_and_paging():
    db = Store()
    def ms(day, hr, minute):
        return int(datetime(2026, 12, day, hr, minute, tzinfo=IST).timestamp() * 1000)

    # Each source spans different minutes. A single minute may occur in three tables.
    for day in (10, 11):
        for i in range(40):
            db.seed(ENGINE, ms(day, 12, i), close_px=4000+i, max_jump_up=i)
        for hr, minute in ((0, 0), (23, 59)):
            db.seed(ENGINE, ms(day, hr, minute), close_px=4100)
    db.seed(ANALYSIS, ms(10, 12, 0), tf="1m", close_px=4002, rv_pct=.02)
    db.seed(ANALYSIS, ms(10, 12, 1), tf="1m", close_px=4003, rv_pct=.03)
    db.seed(ANALYSIS, ms(10, 12, 2), tf="5m", close_px=9900)
    evidence = minute_evidence({"ts_ms": ms(10, 12, 0), "close_px": 4001, "max_jump_down": .22},
        {"confirmed_features": {"pressure5": .6}, "bias": "BUY", "version": "v2",
         "cards": [{"id": "reversal", "state": "WATCH", "phase": "armed", "level": 4000,
                    "checks": [{"key": "pressure", "stage": "watch", "value": .6,
                                "operator": ">=", "threshold": .55, "unit": "ratio", "passed": True}]}]})
    db.seed(EVIDENCE, ms(10, 12, 0), evidence_json=json.dumps(evidence))
    db.seed(EVIDENCE, ms(9, 12, 0), evidence_json=json.dumps(evidence))

    app = FastAPI()
    app.include_router(router)
    app.state.settings = SimpleNamespace(ADMIN_API_KEY="local-test")
    app.state.db = db
    client = TestClient(app)
    url = "/v1/strategies/candles"
    dates = {"start_date": "2026-12-10", "end_date": "2026-12-11"}
    params = {**dates, "start_time": "12:00", "end_time": "12:30", "limit": 17}
    assert client.get(url, params=params).status_code == 401
    client.headers["X-Admin-Key"] = "local-test"
    reads = []
    for _ in range(4):
        page = client.get(url, params=params)
        assert page.status_code == 200, page.text
        payload = page.json()
        reads.extend(payload["rows"])
        params["after"] = payload["next_after"]
    assert params["after"] is None
    assert [r["ts_ms"] for r in reads] == [ms(d,12,i) for d in (10,11) for i in range(30)]
    assert reads[0]["source"] == "strategy"
    assert reads[0]["raw"]["close"] == 4001 and reads[0]["raw"]["rv_pct"] == .02
    assert reads[0]["raw"]["max_jump_up"] == 0 and reads[0]["raw"]["max_jump_down"] == .22
    actual = reads[0]["algo"]
    assert actual["pressure5"] == .6 and actual["reversal.watch.pressure.threshold"] == .55
    assert actual["reversal.watch.pressure.passed"] is True and actual["bias"] == "BUY"
    assert reads[1]["source"] == "native_analysis" and reads[1]["raw"]["close"] == 4003
    assert reads[2]["source"] == "engine" and reads[2]["raw"]["close"] == 4002 and reads[2]["algo"] == {}

    night = client.get(url, params={**dates, "start_time": "23:59", "end_time": "00:01"}).json()["rows"]
    assert [r["ts_ms"] for r in night] == [ms(d,h,m) for d in (10,11) for h,m in ((0,0),(23,59))]
    latest = client.get(url + "/recent", params={"limit": 2}).json()
    assert [r["ts_ms"] for r in latest["rows"]] == [ms(11,12,39),ms(11,23,59)]
    assert latest["next_after"] is None
    db.sql.execute("DROP TABLE PE_STRATEGY_CANDLE_EVIDENCE")
    assert client.get(url, params=dates).json()["rows"][1]["source"] == "native_analysis"
    for invalid in ({"start_time":"25:00"}, {"end_time":"12:61"}, {"end_date":"2026-12-09"},
                    {"start_time":"12:00","end_time":"12:00"}, {"limit":501}):
        assert client.get(url, params={**dates, **invalid}).status_code == 422


def test_ist_date_bounds_are_epoch_milliseconds():
    day = date(2026, 12, 10)
    bounds = window_params(day, day, "00:00", "24:00")
    assert bounds["hi"] - bounds["lo"] == 86_400_000
    assert bounds["lo"] == int(datetime.fromisoformat("2026-12-09T18:30:00+00:00").timestamp()*1000)


def test_snapshot_keeps_each_comparison_and_actual_decision_checks():
    first = {"key": "max_jump_up", "stage": "confirm", "label": "Jump above floor",
             "operator": ">=", "threshold": .5, "passed": True, "value": .55, "unit": "$"}
    second = {**first, "label": "Jump above opposing jump", "operator": ">", "threshold": .6, "passed": False}
    board = {"cards":[{"id":"continuation", "checks":[first,second]}], "tick_meter":{"counter_ticks":2},
             "box":{"low":100.0}, "confirmed_features":{"pressure5":.2}}
    events = [{"id":"example", "side":"BUY", "kind":"WATCH", "setup":"continuation",
               "payload":{"checks":[first,second]}}]
    capture = minute_evidence({"ts_ms":60_000}, board, events)["algo"]
    assert capture["continuation.confirm.max_jump_up.threshold"] == .5
    assert capture["continuation.confirm.max_jump_up.2.passed"] is False
    assert capture["decision.1.confirm.max_jump_up.2.label"] == "Jump above opposing jump"
    assert capture["tick_meter.counter_ticks"] == 2 and capture["box.low"] == 100.

