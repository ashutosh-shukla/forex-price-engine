"""Repository transaction, cursor, immutable-event and migration contracts without a wallet."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.store.strategy_repo import CheckpointConflict, StrategyRepository, TABLES


class _Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.one = None
        self.rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def setinputsizes(self, **_sizes):
        pass

    async def fetchone(self):
        return self.one

    async def fetchall(self):
        return self.rows

    async def executemany(self, sql, rows):
        assert "INSERT INTO pe_strategy_candle_evidence" in sql
        for row in rows:
            self.conn.image[3].setdefault((row["sym"], row["ms"]), json.loads(row["body"]))

    async def execute(self, sql, p):
        sql = " ".join(sql.lower().split())
        states, events, trades, _ = self.conn.image
        sym = p["sym"]
        if sql.startswith("begin"):
            states.setdefault(sym, (0, 0, None, None))
        elif sql.startswith("select revision, last_cursor"):
            self.one = states[sym][:3] if sym in states else None
        elif sql.startswith("select revision, state_json"):
            self.one = (states[sym][0], states[sym][3]) if sym in states else None
        elif sql.startswith("insert into pe_strategy_events"):
            key = sym, p["eid"]
            if key not in events:
                events[key] = (p["seq"], p["body"])
                self.rowcount = 1
        elif sql.startswith("merge into pe_strategy_trades"):
            key = sym, p["tid"]
            old = trades.get(key)
            if old is None or json.loads(old[1])["status"] == "OPEN":
                trades[key] = (old[0] if old else p["seq"], p["body"])
        elif sql.startswith("update pe_strategy_state"):
            states[sym] = p["rev"], p["seq"], p["digest"], p["body"]
        elif sql.startswith(("select event_seq,event_json", "select entry_seq,trade_json")):
            source = events if sql.startswith("select event_seq") else trades
            rows = [(seq, body) for (symbol, _), (seq, body) in source.items()
                    if symbol == sym and ("setup" not in p or json.loads(body)["setup"] == p["setup"])]
            rows = [r for r in rows if r[0] > p.get("since_seq", -1) and r[0] < p.get("before_seq", 10**10)]
            self.rows = sorted(rows, reverse=" desc" in sql)[:p["page_limit"]]
        else:
            raise AssertionError(sql)


class _Transaction:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        self.image = deepcopy(self.db.image)
        return self

    async def __aexit__(self, *_):
        pass

    def cursor(self):
        return _Cursor(self)

    async def commit(self):
        self.db.image = self.image


class _Database:
    def __init__(self):
        self.image = ({}, {}, {}, {})
        self.pool = SimpleNamespace(acquire=lambda: _Transaction(self))

    async def _run(self, fn):
        return await fn()


def _event(eid, kind, trade=None, setup="A"):
    return {"id": eid, "ts_ms": 1, "kind": kind, "setup": setup, "side": "BUY", "symbol": "XAU_USD",
            "payload": {"trade": trade} if trade else {"checks": [{"label": "RV5", "value": .041}]}}


def test_checkpoint_atomicity_redelivery_and_cursor_pages():
    async def check():
        db = _Database()
        repo = StrategyRepository(db)
        symbol = "XAU_USD"
        state = {"version": "v1", "last_bar": 6, "history": "x" * 41000}
        assert await repo.load(symbol) == (0, None)
        trade = {"id": "t1", "setup": "A", "side": "BUY", "entry_ms": 6, "status": "OPEN", "version": "v1"}
        e1, e2 = _event("w1", "WATCH"), _event("e1", "PAPER_ENTRY", trade)
        assert await repo.save(symbol, 0, state, [e1, e2]) == 1
        # The caller missed a successful commit and resubmits the identical decision.
        assert await repo.save(symbol, 0, state, [e1, e2]) == 1
        try:
            await repo.save(symbol, 0, {"last_bar": 8}, [])
            raise AssertionError("A stale different writer replaced a newer decision")
        except CheckpointConflict:
            pass
        state2 = {**state, "last_bar": 7}
        closed = {**trade, "status": "CLOSED", "exit_ms": 9, "reason": "TARGET", "net": 7.5}
        exit_event = _event("x1", "EXIT", closed)
        try:
            await repo.save(symbol, 1, state2, [exit_event, _event("bad", "EXIT", {"id": "x"})])
            raise AssertionError("Malformed trade was accepted")
        except KeyError:
            pass
        assert await repo.load(symbol) == (1, state)
        assert (await repo.trades(symbol))["trades"][0]["status"] == "OPEN"
        assert await repo.save(symbol, 1, state2, [e2, exit_event, _event("w2", "WATCH", setup="B")]) == 2
        recovered = StrategyRepository(db)
        assert await recovered.load(symbol) == (2, state2)
        history = await recovered.events(symbol, after=0, limit=2)
        assert [e["id"] for e in history["events"]] == ["w1","e1"] and history["has_more"]
        second = await recovered.events(symbol, after=history["cursor"], limit=2)
        assert [e["cursor"] for e in second["events"]] == [3,4] and not second["has_more"]
        latest = await recovered.events(symbol, limit=2)
        assert [e["id"] for e in latest["events"]] == ["x1","w2"]
        empty = await recovered.events(symbol, after=latest["cursor"])
        assert empty == {"events": [], "cursor": 4, "has_more": False}
        assert (await recovered.events(symbol, after=0, setup="B"))["events"][0]["id"] == "w2"
        trade_row, = (await recovered.trades(symbol))["trades"]
        assert (trade_row["cursor"], trade_row["net"]) == (2,7.5)
        assert (await recovered.trades(symbol, before=trade_row["cursor"]))["trades"] == []
    asyncio.run(check())


def test_stats_rates_and_schema_readiness():
    async def check():
        db = MagicMock()
        db.fetchall = AsyncMock(side_effect=[[], [{"table_name":name} for name in TABLES],
            [{"version":"v1","setup":"A","side":"BUY","closed":4,"targets":1,"positive":2,"net_points":4.5}]])
        repo = StrategyRepository(db)
        assert not await repo.ready()
        assert await repo.ready() and await repo.ready()
        row, = (await repo.stats("XAU_USD", "A"))["stats"]
        assert row["target_pct"] == 25 and row["positive_pct"] == 50 and db.fetchall.await_count == 3
        sql, binds = db.fetchall.await_args.args
        assert "trade_status='CLOSED'" in sql and binds["setup"] == "A"
    asyncio.run(check())


def test_minute_capture_atomic_retry_and_immutable_first_reading():
    async def check():
        db = _Database()
        repo = StrategyRepository(db)
        symbol = "XAU_USD"
        minute = {"ts_ms": 60_000, "raw": {"close": 2000}, "algo": {"pressure5": .68}}
        altered = {**minute, "algo": {"pressure5": .92}}
        for _ in range(2):
            assert await repo.save(symbol, 0, {"version": "1"}, [], minutes=[minute]) == 1
        try:
            await repo.save(symbol, 0, {"version": "1"}, [], minutes=[altered])
            raise AssertionError("Wrong evidence allowed on a stale checkpoint")
        except CheckpointConflict:
            pass
        assert await repo.save(symbol, 1, {"version": "2"}, [], minutes=[altered]) == 2
        assert db.image[3] == {(symbol, 60_000): minute}
        # Discard the entire transaction if serialization of a later minute fails.
        invalid = {**minute, "ts_ms": 180_000, "raw": {"close": float("nan")}}
        try:
            await repo.save(symbol, 2, {"version": "3"}, [], minutes=[{**minute, "ts_ms": 120_000}, invalid])
            raise AssertionError("Invalid evidence committed")
        except ValueError:
            pass
        assert await repo.load(symbol) == (2, {"version": "2"})
        assert db.image[3] == {(symbol, 60_000): minute}
    asyncio.run(check())


def test_standalone_strategy_migration_is_additive_and_rerunnable():
    from app.store.schema import split_blocks
    content = (Path(__file__).resolve().parents[1] / "sql" / "oracle_strategies.sql").read_text(encoding="utf-8")
    content += (Path(__file__).resolve().parents[1] / "sql" / "oracle_candle_evidence.sql").read_text(encoding="utf-8-sig")
    blocks = split_blocks(content)
    assert len(blocks) == 7
    for block in blocks:
        assert block.startswith("BEGIN") and block.endswith("END;") and "SQLCODE != -955" in block
    assert all(f"CREATE TABLE {name.lower()}" in content for name in TABLES)
    assert "DROP TABLE" not in content.upper() and "DELETE FROM" not in content.upper()


def test_oracle_materialized_and_serialized_json():
    import asyncio
    from unittest.mock import AsyncMock
    from app.store.strategy_repo import _decode

    async def check():
        obj = {"config": {"window_minutes": 10}}
        for value in (obj, '{"config":{"window_minutes":10}}', b'{"config":{"window_minutes":10}}',
                      AsyncMock(read=AsyncMock(return_value='{"config":{"window_minutes":10}}'))):
            assert await _decode(value) == obj
        assert await _decode(None) is None
    asyncio.run(check())
