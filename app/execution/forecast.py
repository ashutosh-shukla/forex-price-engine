"""IST candle snapshots and frozen next-window estimates. No orders or network I/O.

Only closed() emits a scoreable prediction. The current candle shown by frames()
can be partial; its prediction is a preview, never evidence of performance.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

MINUTE = 60_000
IST_MINUTES = 330
INTERVALS = (15, 30, 60)
SHAPE = ("body_pct", "upper_pct", "lower_pct", "reversal_pct")
MODEL_FILE = Path(__file__).with_name("forecast_model.json")
SCHEMA = "gold-candle-ridge-v1"


@lru_cache(maxsize=1)
def _model():
    payload = json.loads(MODEL_FILE.read_text(encoding="utf-8"))
    if payload["schema"] != SCHEMA:
        raise ValueError("Unexpected candle forecast schema")
    return payload


def validation():
    """Recorded holdout diagnostics, separate from live scored predictions."""
    return _model()["validation"]


def _start(ts, size):
    step = size * MINUTE
    return ts - (ts + IST_MINUTES * MINUTE) % step


def _clock(ts):
    return (ts // MINUTE + IST_MINUTES) % 1440


def _prices(row):
    return tuple(
        float(row.get(k, row.get(k + "_px"))) for k in ("open", "high", "low", "close")
    )


def _timestamp(row):
    value = row.get("ts_ms", row.get("t"))
    return (
        int(value) if isinstance(value, (int, float)) and value % MINUTE == 0 else None
    )


def _describe(window, size, complete):
    """Input is a validated contiguous prefix of one IST-aligned candle."""
    if not window:
        return None
    start = _timestamp(window[0])
    if start is None or start != _start(start, size) or len(window) > size:
        return None
    if len({row.get("run_id") for row in window if row.get("run_id") is not None}) > 1:
        return None
    values = []
    for i, row in enumerate(window):
        if (
            _timestamp(row) != start + i * MINUTE
            or row.get("source", "live") != "live"
            or row.get("partial") in (True, 1)
        ):
            return None
        try:
            o, h, l, c = _prices(row)
        except (TypeError, ValueError):
            return None
        if (
            not all(math.isfinite(v) and v > 0 for v in (o, h, l, c))
            or not l <= min(o, c) <= max(o, c) <= h
        ):
            return None
        values.append((o, h, l, c))
    op, close = values[0][0], values[-1][3]
    high = max(r[1] for r in values)
    low = min(r[2] for r in values)
    width = high - low
    scale = 100 / width if width else 0.0
    # Weight the close's location by time spent on each side *before* the final reading.
    prior = values[:-1]
    below = sum(r[3] < op for r in prior)
    above = sum(r[3] > op for r in prior)
    reversal = (
        (below * (close - low) - above * (high - close)) * scale / max(1, len(prior))
    )
    return {
        "start_ms": start,
        "end_ms": start + size * MINUTE,
        "open": op,
        "high": high,
        "low": low,
        "close": close,
        "complete": complete,
        "observed": len(window),
        "direction": "BUY" if close > op else "SELL" if close < op else "FLAT",
        "body_pct": abs(close - op) * scale,
        "upper_pct": (high - max(op, close)) * scale,
        "lower_pct": (min(op, close) - low) * scale,
        "reversal_pct": reversal,
        "below_minutes": below,
        "above_minutes": above,
    }


def _features(candle, size):
    width = candle["high"] - candle["low"]
    net = candle["close"] - candle["open"]
    target_time = math.tau * _clock(candle["end_ms"]) / 1440
    # No statistics from the target interval enter the input vector.
    return [
        1.0,
        net / width if width else 0.0,
        candle["body_pct"] / 100,
        (candle["lower_pct"] - candle["upper_pct"]) / 100,
        candle["reversal_pct"] / 100,
        math.log1p(10_000 * width / candle["open"] / math.sqrt(size)) - 2,
        math.sin(target_time),
        math.cos(target_time),
        math.sin(2 * target_time),
        math.cos(2 * target_time),
    ]


def _phase(candle, size):
    # A partial last minute is still a preview until all minutes are final.
    if candle["complete"]:
        return "100"
    fraction = candle["observed"] / size
    return "25" if fraction < 0.375 else "50" if fraction < 0.625 else "75"


def _predict(candle, size, payload):
    x = _features(candle, size)
    group = payload["models"][str(size)]
    phase = _phase(candle, size)
    coefs = group["coefficients"][phase]
    scores = [sum(v * w for v, w in zip(x, row)) for row in coefs]
    # Direction is a regularized linear-probability score, not a calibrated guarantee.
    p_up = min(1.0, max(0.0, scores[0]))
    direction = "BUY" if p_up >= 0.5 else "SELL"
    shares = [max(0.0, value) for value in scores[1:4]]
    total = sum(shares)
    body, upper, lower = (
        [100 * x / total for x in shares] if total else [0.0, 50.0, 50.0]
    )
    # Scale a schematic candle off the last known close. Never use the next opening quote.
    op = candle["close"]
    width = op * max(0.0, scores[5]) / 10_000
    close = op + (1 if direction == "BUY" else -1) * width * body / 100
    start = candle["end_ms"]
    return {
        "start_ms": start,
        "end_ms": start + size * MINUTE,
        "open": op,
        "close": close,
        "high": max(op, close) + width * upper / 100,
        "low": min(op, close) - width * lower / 100,
        "direction": direction,
        "body_pct": body,
        "upper_pct": upper,
        "lower_pct": lower,
        "reversal_pct": max(-100.0, min(100.0, scores[4])),
        "p_up": p_up,
        "sample_size": group["train_n"],
        "model": payload["version"],
        "preview": not candle["complete"],
        "phase_pct": int(phase),
        "in_sample_clock": _clock(start) in group["target_times"],
    }


def _frame(size, rows, complete):
    current = _describe(rows, size, complete)
    return {
        "minutes": size,
        "current": current,
        "next": _predict(current, size, _model()) if current else None,
    }


def closed(bars):
    """Emit only the windows ending exactly on the last finalized minute."""
    if not bars:
        return []
    ts = _timestamp(bars[-1])
    if ts is None:
        return []
    end = ts + MINUTE
    sizes = [n for n in INTERVALS if _start(end, n) == end and len(bars) >= n]
    if not sizes:
        return []
    recent = list(bars)[-max(sizes) :]
    output = []
    for n in sizes:
        frame = _frame(n, recent[-n:], True)
        if frame["current"]:
            output.append(frame)
    return output


def frames(bars, now_ms, forming=None):
    """Latest IST-aligned candle and next preview. No bridging missing minutes."""
    minute = int(now_ms) // MINUTE * MINUTE
    recent = [
        row
        for row in list(bars)[-61:]
        if (ts := _timestamp(row)) is not None and ts < minute
    ]
    if forming and _timestamp(forming) == minute:
        recent.append(forming)
    result = []
    for n in INTERVALS:
        start = _start(minute, n)
        chunk = [row for row in recent if _timestamp(row) >= start]
        if (
            not chunk
            or _timestamp(chunk[0]) != start
            or _timestamp(chunk[-1]) < minute - MINUTE
        ):
            chunk = []
        result.append(_frame(n, chunk, False))
    return result
