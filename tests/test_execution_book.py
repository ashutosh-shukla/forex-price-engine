"""Offline checks of the real candle listener, clock, storage and risk lifecycle."""

import asyncio
import json
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace as NS

from app.core.timeutil import IST
from app.execution.book import Book
from app.execution.rules import SYMBOL, M, decision
from app.execution.service import ExecutionService
from app.ingest.engine import CandleEngine

D = int(datetime(2026, 12, 14, tzinfo=IST).timestamp() * 1000)


def bar(i, price=100):
    return {
        "ts_ms": D + i * M,
        "open": price + 0.2,
        "high": price + 0.5,
        "low": price - 0.5,
        "close": price,
        "rv_pct": 0.05,
        "max_jump_down": 0.1,
        "max_jump_up": 0.8,
        "max_run_down": 2,
        "max_run_up": 4,
        "move_up": 3,
        "move_down": 1,
        "up_ticks": 5,
        "down_ticks": 1,
        "momentum": 0.3,
        "tick_count": 20,
        "run_id": D,
    }


def locked():
    b = Book(D)
    for i in range(330, 1018):
        b.bar(bar(i), D + (i + 1) * M + 100)
        b.records.clear()
    b.clock(D + 1019 * M)
    assert b.state["bias"]["side"] == "SELL" and b.state["bias"]["locked"]
    return b


def test_execution_bias_lock_tie_missing_and_replay():
    blank = Book(D)
    blank.clock(D + 1019 * M)
    assert blank.state["bias"]["side"] == "NEUTRAL"
    q = locked()
    for i in range(1104, 1109):
        q.bar(bar(i), D + (i + 1) * M)
    s = q.state["slots"][0]
    assert s["state"] == "READY" and s["checks"][-1]["value"] == 5
    assert len(s["evidence"]["cards"]) == 6
    q.bar(bar(1108, 310), D + 1109 * M + 3000)
    assert q.state["rows"][-1]["close"] == 100
    q.quote(D + 1110 * M, 100)
    q.quote(D + 1110 * M + 3, 97)
    assert s["state"] == "ARM" and s["trade"]["stop"] == 102.5
    q.quote(D + 1110 * M + 4, 101)
    assert s["state"] == "ARM"
    q.quote(D + 1111 * M, 100.8)
    assert s["trade"]["reason"] == "PROTECTED EXIT" and s["trade"]["net"] == -1.3
    assert s["state"] == "STOP"
    q.quote(D + 1111 * M + 6, 80)
    assert s["trade"]["net"] == -1.3
    q.clock(D + 1440 * M)
    assert not q.state["bias"]["locked"]


def test_execution_late_and_interrupted_trades_are_not_successes():
    b = locked()
    for i in range(1124, 1139):
        b.bar(bar(i), D + (i + 1) * M)
    s = b.state["slots"][1]
    assert s["state"] == "READY"
    b.quote(D + 1140 * M, 100, entry_ok=False)
    assert s["state"] == "MISSED" and not s["trade"]
    b.bar(bar(1230), D + 1231 * M)
    t = b.state["slots"][2]
    assert t["state"] == "READY"
    b.quote(D + 1232 * M, 100)
    b.interrupt(D + 1232 * M + 2000, "test gap")
    assert t["state"] == "INTERRUPTED" and t["trade"]["net"] is None


def test_execution_mirrored_filters_and_neutral():
    q = {"side": "BUY", "locked": True}
    u = [bar(i) for i in range(15)]
    assert decision(1, q, u)[1]
    u[-1]["close"] = 102
    assert not decision(1, q, u)[1]
    assert decision(2, q, u)[1]
    u[-1]["max_jump_up"] = None
    assert decision(0, q, u)[1]
    assert decision(1, {"side": "NEUTRAL", "locked": True}, u)[1]


def test_execution_settles_once_excludes_gap():
    b = Book(D)
    for i in range(30):
        b.bar(bar(i), D + (i + 1) * M + 100)
    assert b.state["scores"]["15"]["n"] == 1
    assert len(b.state["pending"]) == 2
    b.interrupt(D + 30 * M + 400, "gap")
    assert not b.state["pending"] and b.state["scores"]["15"]["n"] == 1
    assert sum(r["status"] == "UNSCORED" for r in b.records.values()) == 2


class Store:
    def __init__(self):
        self.state = None
        self.rev = 0
        self.rows = {}
        self.fail = False

    async def load(self):
        return self.rev, deepcopy(self.state)

    async def save(self, revision, state, rows):
        if self.fail:
            raise OSError("test")
        assert revision == self.rev
        self.rev += 1
        self.state = deepcopy(state)
        self.rows.update({r["id"]: deepcopy(r) for r in rows})
        return self.rev


def setup():
    now = [D + 1119 * M - 1000]
    eng = CandleEngine(
        ["1m"],
        NS(publish=lambda *x: None),
        NS(add_tick=lambda *x: None, queue_candle=lambda *x: None),
    )
    cfg = NS(
        STRATEGY_QUOTE_MAX_AGE_SECONDS=15,
        EXECUTION_ENABLED=True,
        EXECUTION_QUOTE_AUDIT=True,
    )
    svc = ExecutionService(
        cfg, NS(engine=eng, disconnect_listeners=[]), Store(), clock=lambda: now[0]
    )
    return now, eng, svc


def test_execution_live_engine_to_checkpoint_and_restart():
    async def scenario():
        now, eng, s = setup()
        await s.start()
        s.book = locked()
        for j in range(21 * 6 + 1):
            now[0] = D + 1119 * M + j * 10000
            mid = 400 - j * 0.02
            eng.on_tick(SYMBOL, now[0], mid - 0.25, mid + 0.25)
            if j == 20 * 6:
                await s.flush()
                assert s.committed_slots[1]["state"] == "READY"
                x = s.snapshot()
                assert len(x["cards"]) == 6 and len(x["forecasts"]) == 3
                assert x["quote"]["mid"] == mid
                json.dumps(x, allow_nan=False)
        assert s.book.state["slots"][1]["state"] == "OPEN"
        now[0] += 1000
        eng.on_tick(SYMBOL, now[0], 379.75, 380.25)
        assert s.book.state["slots"][1]["state"] == "TARGET"
        await s.shutdown()
        assert not eng.close_listeners and not eng.quote_listeners
        assert any(a["kind"] == "quotes" for a in s.repo.rows.values())
        await s.restore()
        assert s.book.state["slots"][1]["trade"]["net"] == 9

    asyncio.run(scenario())


def test_execution_failed_save_is_retried_before_publication():
    async def scenario():
        _, _, s = setup()
        await s.restore()
        s.book = locked()
        for i in range(1124, 1139):
            s.book.bar(bar(i), D + (i + 1) * M)
        s.repo.fail = True
        try:
            await s.flush()
        except OSError:
            pass
        else:
            raise AssertionError("expected simulated failure")
        s.storage = "offline"
        s.book.interrupt(D + 1139 * M, "storage gap")
        s.repo.fail = False
        await s.flush()
        assert s.storage == "offline" and not s.visible
        await s.flush()
        assert s.storage == "ready" and s.committed_slots[1]["state"] == "INTERRUPTED"

    asyncio.run(scenario())
