"""Causal boundaries, candle anatomy and model reproducibility without external data."""

import json
from datetime import date, datetime
from math import isclose

from app.core.timeutil import IST, ist_dt
from app.execution import forecast as f
from scripts.train_execution_forecast import train

START = int(datetime(2026, 12, 14, 10, tzinfo=IST).timestamp() * 1000)


def bar(i, close=100.0, **overrides):
    return {
        "ts_ms": START + f.MINUTE * i,
        "open": 100.0,
        "high": max(100, close),
        "low": min(100, close),
        "close": close,
        **overrides,
    }


def test_forecast_ist_hour_and_freeze():
    data = [bar(i, 100 + i / 10) for i in range(60)]
    assert f.closed(data[:14]) == []
    quarter = f.closed(data[:15])
    assert [r["minutes"] for r in quarter] == [15]
    assert ist_dt(quarter[0]["next"]["start_ms"]).strftime("%H:%M") == "10:15"
    assert not quarter[0]["next"]["preview"]
    assert [v["minutes"] for v in f.closed(data[:30])] == [15, 30]
    all_frames = f.closed(data)
    assert [v["minutes"] for v in all_frames] == [15, 30, 60]
    for row in all_frames:
        a, b = row["current"], row["next"]
        assert a["complete"] and a["observed"] == row["minutes"]
        assert a["end_ms"] == b["start_ms"] == START + 60 * f.MINUTE
        assert b["end_ms"] == b["start_ms"] + row["minutes"] * f.MINUTE
        assert b["open"] == data[-1]["close"]
        assert (
            b["high"]
            >= max(b["open"], b["close"])
            >= min(b["open"], b["close"])
            >= b["low"]
        )
        assert 0 <= b["p_up"] <= 1 and -100 <= b["reversal_pct"] <= 100
        assert isclose(sum(b[k] for k in f.SHAPE[:3]), 100)
    json.dumps(all_frames, allow_nan=False)


def test_forecast_partial_preview_never_scores():
    closed = [bar(i, 99) for i in range(14)]
    now = START + 14 * f.MINUTE + 30_000
    forming = bar(14, 103)
    previews = f.frames(closed, now, forming)
    for frame in previews:
        assert frame["current"]["close"] == 103
        assert not frame["current"]["complete"]
        assert frame["next"]["preview"] and frame["next"]["phase_pct"] < 100
    assert f.closed(closed) == []
    assert f.frames(closed, now, bar(15, 500)) == f.frames(closed, now)
    assert f.frames(closed + [bar(14, 500)], now) == f.frames(closed, now)


def test_forecast_signed_recovery_and_rejection():
    low = f.closed([bar(i, 98) for i in range(14)] + [bar(14, 102)])[0]["current"]
    high = f.closed([bar(i, 102) for i in range(14)] + [bar(14, 98)])[0]["current"]
    assert (low["body_pct"], low["lower_pct"], low["upper_pct"]) == (50, 50, 0)
    assert (high["body_pct"], high["lower_pct"], high["upper_pct"]) == (50, 0, 50)
    assert low["reversal_pct"] == 100 and high["reversal_pct"] == -100
    flat = f.closed([bar(i) for i in range(15)])[0]["current"]
    assert flat["direction"] == "FLAT" and all(flat[k] == 0 for k in f.SHAPE)


def test_forecast_rejects_missing_partial_nonlive_and_restart():
    data = [bar(i, 101) for i in range(15)]
    assert f.closed(data[1:]) == []
    assert f.closed(data[:6] + data[7:]) == []
    assert not any(r["current"] for r in f.frames(data[1:12], START + 12 * f.MINUTE))
    for changes in [
        {"partial": 1},
        {"source": "backfill"},
        {"high": float("nan")},
        {"low": 110},
        {"ts_ms": None},
        {"ts_ms": START + 8 * f.MINUTE},
        {"close": None},
    ]:
        assert f.closed([*data[:9], {**data[9], **changes}, *data[10:]]) == []
    assert f.closed([dict(row, run_id=int(i > 5)) for i, row in enumerate(data)]) == []


def test_forecast_native_and_short_keys():
    rows = [
        {
            "ts_ms": bar(i)["ts_ms"],
            "open_px": 100,
            "high_px": 102,
            "low_px": 98,
            "close_px": 101,
        }
        for i in range(15)
    ]
    assert f.closed(rows)[0]["current"]["body_pct"] == 25
    preview = f.frames(
        rows[:3],
        START + 3 * f.MINUTE,
        {"t": START + 3 * f.MINUTE, "open": 101, "close": 100, "high": 102, "low": 99},
    )
    assert preview[0]["current"]["observed"] == 4


def test_forecast_training_holdout_is_causal():
    # Four training dates, one later. Changing later prices must not change model weights.
    rows = {}
    for day in range(5):
        for i in range(9 * 60):
            ts = START + (day * 1440 + i) * f.MINUTE
            rows[ts] = {
                "open": 100,
                "high": 102,
                "low": 98,
                "close": 101,
                "source": "live",
            }
    split = date(2026, 12, 18)
    a, report = train(rows, split)
    assert len(report) == 35 + 17 + 8
    for ts, row in rows.items():
        if ist_dt(ts).date() >= split:
            row["close"] = 99
    b, later = train(rows, split)
    assert a["models"] == b["models"] and a["version"] == b["version"]
    assert (
        report[0]["actual_direction"] == "BUY"
        and later[0]["actual_direction"] == "SELL"
    )
    assert a["validation"]["frames"]["15"]["correct"] == 35
    assert b["validation"]["frames"]["15"]["correct"] == 0
