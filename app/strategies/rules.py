"""Causal feature calculations. All reads refer to completed, contiguous one-minute candles."""

from __future__ import annotations

import math
from operator import ge, gt, le, lt

EPS = 1e-8
OPERATORS = {">": gt, "<": lt, ">=": ge, "<=": le}
PRICE = ("open", "high", "low", "close")
FIELDS = (
    "rv_pct",
    "move_up",
    "move_down",
    "up_ticks",
    "down_ticks",
    "max_run_up",
    "max_run_down",
    "max_jump",
    "momentum",
    "momentum_accel",
    "imbalance",
    "move_imbalance",
)


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def normalize(row):
    result = {key: number(row.get(key)) for key in FIELDS}
    for key in PRICE:
        result[key] = number(row.get(key + "_px", row.get(key)))
    if any(result[key] is None or result[key] <= 0 for key in PRICE):
        return None
    if result["high"] < max(result["open"], result["close"]) or result["low"] > min(
        result["open"], result["close"]
    ):
        return None
    result.update(ts_ms=int(row["ts_ms"]), run_id=row.get("run_id"))
    return result


def ratio(a, b):
    return a / b if b else None


def pooled(bars, count, up, down):
    rows = bars[-count:]
    if len(rows) < count or any(r[up] is None or r[down] is None for r in rows):
        return None
    a = sum(r[up] for r in rows)
    b = sum(r[down] for r in rows)
    return ratio(a - b, a + b)


def features(bars):
    last, n = bars[-1], len(bars)
    result = dict(last)
    result.update(
        rv5=sum(r["rv_pct"] for r in bars[-5:]) / 5
        if n >= 5 and all(r["rv_pct"] is not None for r in bars[-5:])
        else None,
        pressure5=pooled(bars, 5, "move_up", "move_down"),
        count3=pooled(bars, 3, "up_ticks", "down_ticks"),
        count15=pooled(bars, 15, "up_ticks", "down_ticks"),
        run3=pooled(bars, 3, "max_run_up", "max_run_down"),
        run1=pooled(bars, 1, "max_run_up", "max_run_down"),
        net15=last["close"] - bars[-15]["open"] if n >= 15 else None,
        pull=last["close"] - bars[-3]["open"] if n >= 3 else None,
        prev_change=bars[-2]["close"] - bars[-3]["close"] if n >= 3 else None,
        body=abs(last["close"] - last["open"]),
        mid=(last["high"] + last["low"]) / 2,
        location=ratio(last["close"] - last["low"], last["high"] - last["low"]),
        trend=None,
    )
    if n >= 15:
        older = bars[-15:-5]
        result["trend"] = ratio(
            older[-1]["close"] - older[0]["open"],
            max(r["high"] for r in older) - min(r["low"] for r in older),
        )
    for boundary, fn in (("high", max), ("low", min)):
        for key, rows, size in (
            ("five", bars[-5:], 5),
            ("prior5", bars[-6:-1], 5),
            ("box", bars[-6:], 6),
            ("three", bars[-3:], 3),
        ):
            result[key + "_" + boundary] = fn(r[boundary] for r in rows) if len(rows) == size else None
        result["prev_" + boundary] = bars[-2][boundary] if n >= 2 else None
    return result


def check(label, value, operator, threshold, unit="ratio"):
    passed = False
    if value is not None and threshold is not None:
        if operator == "between":
            passed = threshold[0] - EPS <= value <= threshold[1] + EPS
        elif operator == "inside":
            passed = threshold[0] + EPS < value < threshold[1] - EPS
        elif operator in OPERATORS:
            # Exact price equality is common on the same tick grid.
            margin = EPS if unit == "$" else 0
            adjust = {">": margin, "<": -margin, ">=": -margin, "<=": margin}
            passed = OPERATORS[operator](value, threshold + adjust[operator])
    return {
        "label": label,
        "value": value,
        "operator": operator,
        "threshold": threshold,
        "unit": unit,
        "passed": bool(passed),
    }


def aligned(label, value, cutoff, side, inclusive=False, unit="ratio"):
    op = (">=" if inclusive else ">") if side == "BUY" else ("<=" if inclusive else "<")
    return check(label, value, op, cutoff if side == "BUY" else -cutoff, unit)


def level_check(label, value, level, side):
    return check(label, value, ">" if side == "BUY" else "<", level, "$")


def watch_checks(key, side, f):
    high = side == "BUY"
    edge = "high" if high else "low"
    rv = check("5m mean rv_pct", f["rv5"], ">=", 0.040, "%")
    count = aligned("15m count imbalance", f["count15"], 0.041183 if high else 0.045699, side, True)
    if key in ("A", "A+"):
        return [
            rv,
            aligned("5m distance pressure", f["pressure5"], 0.015, side, True),
            aligned("3m count imbalance", f["count3"], 0, side),
            aligned("15m net move", f["net15"], 0, side, unit="$"),
        ], f["five_" + edge]
    if key == "B":
        return [rv, aligned("Signed maximum tick jump", f["max_jump"], 0.50, side, True, "$")], f["close"]
    if key == "C":
        return [
            rv,
            aligned("Older ten-bar trend", f["trend"], 0.25, side, True),
            check("Three-bar pullback", f["pull"], "<" if high else ">", 0, "$"),
        ], f["mid"]
    if key == "D":
        swept = "low" if high else "high"
        level = f["prior5_" + swept]
        return [rv, check("Sweep of prior five bars", f[swept], "<" if high else ">", level, "$")], level
    if key == "E":
        return [rv, count], f[edge]
    if key == "F":
        return [count], None
    raise ValueError("Unexpected rule " + key)


def confirm_checks(key, side, f, level):
    rv = check("5m mean rv_pct", f["rv5"], ">=", 0.040, "%")
    dist = aligned("1m distance imbalance", f["move_imbalance"], 0, side)
    accel = aligned("1m momentum acceleration", f["momentum_accel"], 0, side, unit="$")
    if key in ("A", "A+", "E", "F"):
        checks = watch_checks(key, side, f)[0]
    elif key == "B":
        checks = [rv, dist, aligned("3m run skew", f["run3"], 0, side, True)]
    elif key == "C":
        checks = [rv, accel, dist]
    elif key == "D":
        checks = [
            rv,
            accel,
            aligned("1m count imbalance", f["imbalance"], 0, side),
            aligned("1m run skew", f["run1"], 0, side, True),
        ]
    else:
        raise ValueError("Unexpected rule " + key)
    if key == "F":
        return checks, None
    if key == "E":
        wick = f["prev_high" if side == "BUY" else "prev_low"]
        level = (max if side == "BUY" else min)(level, wick) if wick is not None else None
        checks.extend(
            [
                aligned("Prior close change", f["prev_change"], 0, side, unit="$"),
                check("Absolute candle body", f["body"], "<=", 3, "$"),
            ]
        )
    checks.append(level_check("Closing break / reclaim", f["close"], level, side))
    return checks, level


def refinement_checks(side, f):
    return [
        check(
            "Close location in range",
            f["location"],
            ">" if side == "BUY" else "<",
            0.75 if side == "BUY" else 0.25,
        ),
        aligned("3m run skew", f["run3"], 0, side),
    ]


def all_pass(checks):
    return bool(checks) and all(c["passed"] for c in checks)
