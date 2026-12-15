"""Closed-minute evidence shared by the bias board, the minute archive and replay."""

from __future__ import annotations

from .rules import check, features, normalize, number, ratio


def candle(row):
    bar = normalize(row)
    if bar is not None:
        for key in ("tick_count", "max_jump_up", "max_jump_down"):
            value = number(row.get(key))
            bar[key] = value if value is not None and value >= 0 else None
    return bar


def _sum(rows, field):
    values = [r[field] for r in rows]
    return sum(values) if values and None not in values else None


def _quotient(a, b):
    return ratio(a, b) if a is not None and b is not None else None


def readings(bars):
    """All windows are trailing consecutive 1m candles. Context excludes the measured window."""
    if not bars:
        return {}
    f = features(bars)
    for size in (5, 15):
        rows = bars[-size:]
        lo = min(r["low"] for r in rows) if len(rows) == size else None
        hi = max(r["high"] for r in rows) if lo is not None else None
        width = hi - lo if lo is not None else None
        lower = min(rows[0]["open"], rows[-1]["close"]) - lo if lo is not None else None
        upper = hi - max(rows[0]["open"], rows[-1]["close"]) if hi is not None else None
        for key, value in (
            ("low", lo),
            ("high", hi),
            ("width", width),
            ("wick_low", _quotient(lower, width)),
            ("wick_high", _quotient(upper, width)),
        ):
            f[key + str(size)] = value
    prior = bars[-75:-15]
    f["support60"] = min(r["low"] for r in prior) if len(prior) == 60 else None
    f["resistance60"] = max(r["high"] for r in prior) if len(prior) == 60 else None
    recent = bars[-4:-1]
    for key in ("up", "down"):
        f["mean_" + key + "_step3"] = (
            _quotient(_sum(recent, "move_" + key), _sum(recent, key + "_ticks")) if len(recent) == 3 else None
        )
    # Tick volume includes flat quotes. Distance and directional count exclude flat quotes.
    previous = bars[-16:-1]
    denom = _sum(previous, "tick_count") if len(previous) == 15 else None
    f["tick_volume_ratio"] = _quotient(f["tick_count"], denom / 15 if denom else None)
    previous = bars[-20:-5]
    denom = _sum(previous, "tick_count") if len(previous) == 15 else None
    total5 = _sum(bars[-5:], "tick_count") if len(bars) >= 5 else None
    f["tick_rate_ratio"] = _quotient(
        total5 / 5 if total5 is not None else None, denom / 15 if denom else None
    )
    return f


def gauge(f, key, label, operator, threshold, stage, unit="ratio"):
    return {**check(label, f.get(key), operator, threshold, unit), "key": key, "stage": stage}


def directional(f, side, key, label, cutoff, stage, unit="ratio", inclusive=False):
    positive = side == "BUY"
    op = (">=" if inclusive else ">") if positive else ("<=" if inclusive else "<")
    return gauge(f, key, label, op, cutoff if positive else -cutoff, stage, unit)


def jump_checks(f, side, stage):
    along, against = ("up", "down") if side == "BUY" else ("down", "up")
    key = "max_jump_" + along
    return [
        gauge(f, key, "Largest with-bias tick jump", ">=", 0.50, stage, "$"),
        gauge(f, key, "With-bias jump beats opposing maximum", ">", f.get("max_jump_" + against), stage, "$"),
    ]


def reversal_watch(f, side):
    buy = side == "BUY"
    ref = f.get("support60" if buy else "resistance60")
    return [
        gauge(
            f,
            "low15" if buy else "high15",
            "15m sweep of prior 60m level",
            "<" if buy else ">",
            ref,
            "watch",
            "$",
        ),
        gauge(f, "close", "Close reclaimed prior level", ">" if buy else "<", ref, "watch", "$"),
        gauge(f, "wick_low15" if buy else "wick_high15", "15m rejection wick share", ">=", 0.50, "watch"),
    ]


def reversal_confirm(f, side, level):
    buy = side == "BUY"
    return [
        gauge(f, "wick_low5" if buy else "wick_high5", "5m rejection wick share", ">=", 0.25, "confirm"),
        gauge(f, "rv5", "5m mean realized volatility", ">=", 0.040, "confirm", "%"),
        gauge(f, "tick_volume_ratio", "Ticks versus previous 15m average", ">=", 1.20, "confirm", "x"),
        directional(f, side, "momentum_accel", "Opposing drive fading (1m acceleration)", 0, "confirm", "$"),
        directional(f, side, "imbalance", "1m count imbalance", 0, "confirm"),
        *jump_checks(f, side, "confirm"),
        gauge(f, "close", "Close beyond frozen watch wick", ">" if buy else "<", level, "confirm", "$"),
    ]


def continuation_watch(f, side):
    return [
        gauge(f, "rv5", "5m mean realized volatility", ">=", 0.040, "watch", "%"),
        directional(f, side, "pressure5", "5m move imbalance", 0.015, "watch", inclusive=True),
        directional(f, side, "count3", "3m count imbalance", 0, "watch"),
        directional(f, side, "net15", "15m net move", 0, "watch", "$"),
    ]


def continuation_confirm(f, side, level):
    buy = side == "BUY"
    counter_step = f.get("mean_down_step3" if buy else "mean_up_step3")
    return [
        *continuation_watch(f, side),
        gauge(f, "close", "Close beyond frozen 5m edge", ">" if buy else "<", level, "confirm", "$"),
        gauge(
            f,
            "location",
            "Close in outer quarter of candle",
            ">" if buy else "<",
            0.75 if buy else 0.25,
            "confirm",
        ),
        directional(f, side, "run3", "3m directional run skew", 0, "confirm"),
        *jump_checks(f, side, "confirm"),
        gauge(
            f,
            "max_jump_up" if buy else "max_jump_down",
            "Jump vs twice prior 3m mean adverse tick",
            ">=",
            2 * counter_step if counter_step is not None else None,
            "confirm",
            "$",
        ),
    ]


def box_checks(f):
    width5 = gauge(f, "width5", "5m box width ($3–4) or 15m width ($3–5)", "between", [3, 4], "watch", "$")
    width15 = gauge(f, "width15", "15m box width ($3–5) or 5m width ($3–4)", "between", [3, 5], "watch", "$")
    width = width15 if width15["passed"] and not width5["passed"] else width5
    return [
        width,
        gauge(f, "tick_rate_ratio", "Mean 5m tick rate / preceding 15m rate", "<=", 1.0, "watch", "x"),
    ]


def break_check(f, side, level, label):
    return gauge(f, "close", label, ">" if side == "BUY" else "<", level, "confirm", "$")
