"""Execution context uses clock candles and independent closed-minute diagnostics."""

import json
from math import isclose

from app.execution.metrics import MINUTE, cards, checklists


def minute(i, **change):
    bar = {
        "ts_ms": i * MINUTE,
        "run_id": 1,
        "open": 100,
        "high": 101,
        "low": 99,
        "close": 100,
        "max_jump_up": 0.3,
        "max_jump_down": 0.6,
        "up_ticks": 4,
        "down_ticks": 6,
        "move_up": 4,
        "move_down": 6,
        "max_run_up": 2,
        "max_run_down": 3,
        "momentum": -0.2,
        "rv_pct": 0.01,
    }
    bar.update(change)
    return bar


def indexed(results, n):
    return {m["key"]: m for m in next(r for r in results if r["minutes"] == n)["rows"]}


def test_execution_cards_empty_and_gapped_history_wait():
    groups = cards([], None, 120 * MINUTE)
    assert [c["minutes"] for c in groups] == [1, 3, 5, 10, 15, 30]
    assert all(r["signal"] == "WAIT" for c in groups for r in c["rows"])
    assert len(checklists([], "NEUTRAL")) == 4
    assert all(c["passed"] is None for g in checklists([], "SELL") for c in g["checks"])
    for failed in (
        {"run_id": 2},
        {"partial": 1},
        {"source": "historical"},
        {"low": float("nan")},
    ):
        seq = [minute(i) for i in range(60)]
        seq[-2].update(failed)
        groups = cards(seq, None, 60 * MINUTE)
        assert indexed(groups, 5)["pressure"]["value"] is None
        assert indexed(groups, 1)["count"]["signal"] == "SELL"
        assert checklists(seq, "BUY")[0]["checks"][0]["passed"] is None
        json.dumps(groups, allow_nan=False)


def test_execution_live_bucket_countdown_and_direction():
    closed = [minute(i) for i in range(64)]
    active = minute(64, rv_pct=0.06, momentum=-0.8, momentum_accel=-0.6)
    result = cards(closed, active, 64 * MINUTE + 15_000)
    assert result[2]["forming"] and not result[2]["complete"]
    assert result[2]["covered"] == 5 and result[2]["closes_ms"] == 65 * MINUTE
    assert (
        result[-1]["start_ms"] == 60 * MINUTE and result[-1]["closes_ms"] == 90 * MINUTE
    )
    m = indexed(result, 5)
    assert isclose(m["rv_pct"]["value"], 0.02)
    assert isclose(m["rv_expansion"]["value"], 1.5)
    assert m["rv_pct"]["signal"] == m["rv_expansion"]["signal"] == "NEUTRAL"
    assert isclose(m["dominance"]["value"], 0.3) and m["dominance"]["signal"] == "SELL"
    assert isclose(m["pressure"]["value"], -0.2) and m["pressure"]["signal"] == "SELL"
    assert isclose(indexed(result, 3)["run3"]["value"], -0.2)
    assert indexed(result, 1)["accel"]["value"] == -0.6
    assert "pressure" not in indexed(result, 10)
    assert "location" not in indexed(result, 1)
    # A future minute must never overwrite the current minute.
    closed.append(minute(65, max_jump_down=9))
    assert cards(closed, active, 64 * MINUTE + 15_000) == result


def test_execution_sweep_excludes_live_bucket_and_is_mirrored():
    rows = [minute(i) for i in range(90)]
    rows[80].update(high=104)
    rows[-1].update(close=99.5)
    groups = cards(rows, None, 90 * MINUTE)
    m = indexed(groups, 15)
    assert m["sell_level"]["value"] == 101
    assert m["sell_sweep"]["value"] == 3
    assert m["sell_reclaim"]["value"] == -1.5
    assert m["sell_impulse"]["value"] == 4.5
    assert m["sell_risk"]["value"] == 1.75
    assert m["sell_reclaim"]["signal"] == "SELL"
    assert m["buy_reclaim"]["signal"] == "NEUTRAL"
    assert m["location"]["value"] == 10
    assert m["sell_wick15"]["value"] == 80
    mirrored = [
        dict(b, high=200 - b["low"], low=200 - b["high"], close=200 - b["close"])
        for b in rows
    ]
    g = indexed(cards(mirrored, None, 90 * MINUTE), 15)
    assert g["buy_reclaim"]["signal"] == "BUY"
    assert g["buy_sweep"]["value"] == -3
    assert g["buy_impulse"]["value"] == 4.5
    assert g["buy_risk"]["value"] == 1.75
    assert g["buy_wick15"]["value"] == 80
    assert checklists(rows, "SELL")[0]["checks"][2]["passed"]
    assert checklists(mirrored, "BUY")[0]["checks"][2]["passed"]


def test_execution_flat_denominators_and_tick_snapshot():
    flat = [
        minute(i, low=100, high=100, up_ticks=0, down_ticks=0, rv_pct=0)
        for i in range(60)
    ]
    result = cards(flat, None, 60 * MINUTE)
    assert indexed(result, 15)["location"]["value"] is None
    assert indexed(result, 1)["count"]["signal"] == "WAIT"
    assert indexed(result, 30)["k15"]["signal"] == "WAIT"
    assert indexed(result, 1)["rv_expansion"]["value"] is None
    tick = {
        "t": 60 * MINUTE,
        "open": 100,
        "high": 101,
        "low": 99,
        "close": 100.5,
        "start_mid": 100,
        "sum_sq_move": 0.25,
        "mid_sum": 200,
        "tick_count": 2,
    }
    m = indexed(cards(flat, tick, 60 * MINUTE + 500), 1)
    assert m["rv_pct"]["value"] == 0.5 and m["momentum"]["value"] == 0.5
    assert m["pressure"]["value"] is None
    assert m["max_jump_up"]["signal"] == "WAIT"


def test_execution_pullback_does_not_reuse_the_confirmation_minute():
    rows = [minute(i) for i in range(90)]
    rows[-7].update(close=99)
    rows[-2].update(close=101)
    rows[-1].update(close=99, rv_pct=0.15)
    reversal, pull = checklists(rows, "SELL")
    assert reversal["side"] == pull["side"] == "SELL"
    assert len(pull["checks"]) == 7
    assert all(c["passed"] for c in pull["checks"])
    assert all(
        c["passed"] is not True for c in checklists(rows, "BUY")[1]["checks"][:3]
    )
