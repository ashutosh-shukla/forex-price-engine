"""Informational Execution readings. Slot decisions never read forming candles.

The six display buckets align to clock boundaries. All their periods divide
IST's 330-minute offset, so epoch flooring also gives the correct IST start.
The two diagnostic checklists use only a continuous suffix of closed minutes.
"""

from __future__ import annotations

from math import sqrt

from app.strategies.rules import number, ratio

from .rules import DISTANCE as MAX_DISTANCE

MINUTE = 60_000
PERIODS = (1, 3, 5, 10, 15, 30)
STOP_BUFFER = 0.25
EPS = 1e-8


def _minute(raw):
    """Accept native analysis, replay or CandleState fields, without mutating any."""
    stamp = number(raw.get("ts_ms", raw.get("t")))
    if stamp is None or stamp % MINUTE or raw.get("source", "live") != "live":
        return None
    r = dict(raw, ts_ms=int(stamp))
    for key in ("open", "high", "low", "close"):
        v = number(raw.get(key, raw.get(key + "_px")))
        if v is None or v <= 0:
            return None
        r[key] = v
    if r["low"] > min(r["open"], r["close"]) or r["high"] < max(r["open"], r["close"]):
        return None
    mid = number(raw.get("mid_sum"))
    count = number(raw.get("tick_count"))
    sq = number(raw.get("sum_sq_move"))
    if (
        number(raw.get("rv_pct")) is None
        and mid
        and mid > 0
        and count
        and count > 0
        and sq is not None
        and sq >= 0
    ):
        r["rv_pct"] = 100 * sqrt(sq) * count / mid
    return r


def _tail(rows, until=None):
    end, run, result = None, None, []
    for r in reversed(rows):
        if until is not None and (r.get("ts_ms", r.get("t", 0)) or 0) >= until:
            continue
        r = _minute(r)
        if (
            r is None
            or r.get("partial")
            or (end is not None and r["ts_ms"] != end - MINUTE)
        ):
            break
        if run is not None and r.get("run_id") is not None and run != r["run_id"]:
            break
        if run is None:
            run = r.get("run_id")
        result.append(r)
        end = r["ts_ms"]
        if len(result) >= 100:
            break
    return result[::-1]


def _window(rows, n, skip=0):
    end = len(rows) - skip
    return rows[end - n : end] if end >= n else []


def _agg(rows, key, op):
    values = [number(r.get(key)) for r in rows]
    return op(values) if values and None not in values else None


def _delta(a, b):
    return a - b if a is not None and b is not None else None


def _rv(rows):
    total = _agg(rows, "rv_pct", sum)
    return total / len(rows) if total is not None else None


def _ratio(a, b):
    return ratio(a, b) if a is not None and b is not None else None


def _skew(rows, up, down):
    u, d = _agg(rows, up, sum), _agg(rows, down, sum)
    if u is not None and d is not None and u >= 0 and d >= 0:
        return ratio(u - d, u + d)


def _momentum(rows):
    if rows:
        first = rows[0]
        start = number(first.get("start_mid"))
        if start is None:
            start = _delta(first["close"], number(first.get("momentum")))
        return _delta(rows[-1]["close"], start)


def _span(rows):
    if rows:
        return (
            rows[0]["open"],
            max(r["high"] for r in rows),
            min(r["low"] for r in rows),
            rows[-1]["close"],
        )
    return None, None, None, None


def _k(rows):
    _, high, low, close = _span(rows)
    if high is not None and high > low:
        return 100 * (close - low) / (high - low)


def _wick(rows, upper):
    op, high, low, close = _span(rows)
    if high is not None and high > low:
        length = high - max(op, close) if upper else min(op, close) - low
        return 100 * length / (high - low)


def _item(
    key, label, value, unit, buy, sell, meaning, priority, formula, up=False, down=False
):
    if value is None or up is None or down is None:
        signal = "WAIT"
    else:
        signal = "NEUTRAL" if up == down else "BUY" if up else "SELL"
    return {
        "key": key,
        "label": label,
        "value": value,
        "unit": unit,
        "buy": buy,
        "sell": sell,
        "meaning": meaning,
        "priority": priority,
        "formula": formula,
        "signal": signal,
    }


def _short(bucket, previous, n):
    up = _agg(bucket, "max_jump_up", max)
    down = _agg(bucket, "max_jump_down", max)
    gap = _delta(down, up)
    pressure = _skew(bucket, "move_up", "move_down")
    count = _skew(bucket, "up_ticks", "down_ticks")
    momentum = _momentum(bucket)
    accel = _delta(momentum, _momentum(previous))
    if n == 1 and bucket and number(bucket[0].get("momentum_accel")) is not None:
        accel = bucket[0]["momentum_accel"]
    cutoff = 0.015 if n == 5 else 0
    result = [
        _item(
            "max_jump_down",
            "Max jump down",
            down,
            "$",
            "-",
            "≥ 0.50",
            "Largest downward tick step.",
            10,
            "max(max_jump_down)",
            down=down is not None and down >= 0.5,
        ),
        _item(
            "max_jump_up",
            "Max jump up",
            up,
            "$",
            "≥ 0.50",
            "-",
            "Largest upward tick step.",
            10,
            "max(max_jump_up)",
            up=up is not None and up >= 0.5,
        ),
        _item(
            "dominance",
            "Down minus up",
            gap,
            "$",
            "< 0",
            "> 0",
            "Positive favours downward jumps. The 18:30 vote uses the reverse sign.",
            10,
            "max down jump − max up jump",
            gap is not None and gap < -EPS,
            gap is not None and gap > EPS,
        ),
        _item(
            "pressure",
            "Move imbalance",
            pressure,
            "",
            "≥ +0.015" if cutoff else "> 0",
            "≤ −0.015" if cutoff else "< 0",
            "Directional share of distance travelled.",
            9.5,
            "(Σ move up − Σ move down) / (Σ move up + Σ move down)",
            pressure is not None and (pressure >= cutoff if cutoff else pressure > 0),
            pressure is not None and (pressure <= -cutoff if cutoff else pressure < 0),
        ),
    ]
    for key, label, v, unit, rank, formula, msg in (
        (
            "count",
            "Count imbalance",
            count,
            "",
            9,
            "(Σ up ticks − Σ down ticks) / Σ directional ticks",
            "Participation by count. Flat quotes are excluded.",
        ),
        (
            "accel",
            "Acceleration",
            accel,
            "$",
            8.5,
            "Current momentum − preceding bucket momentum",
            "A developing candle is being compared with a full previous candle.",
        ),
        (
            "momentum",
            "Momentum",
            momentum,
            "$",
            8,
            "Last close − starting midpoint",
            "Distance from the midpoint at the start of the bucket.",
        ),
    ):
        result.append(
            _item(
                key,
                label,
                v,
                unit,
                "> 0",
                "< 0",
                msg,
                rank,
                formula,
                v is not None and v > EPS,
                v is not None and v < -EPS,
            )
        )
    if n == 3:
        skew = _skew(bucket, "max_run_up", "max_run_down")
        result.append(
            _item(
                "run3",
                "Run imbalance",
                skew,
                "",
                "> 0",
                "< 0",
                "Balance of the longest upward and downward tick runs.",
                None,
                "(Σ max up runs − Σ max down runs) / (Σ max up runs + Σ max down runs)",
                skew is not None and skew > EPS,
                skew is not None and skew < -EPS,
            )
        )
    return result


def cards(rows, forming, now_ms):
    """Six provisional clock candles. A gap leaves the affected bucket unscored."""
    current = now_ms - now_ms % MINUTE
    closed = _tail(rows, current)
    if closed and closed[-1]["ts_ms"] < current - MINUTE:
        closed = []
    live = _minute(forming) if forming else None
    if live and live["ts_ms"] != current:
        live = None
    if (
        live
        and closed
        and live.get("run_id") is not None
        and closed[-1].get("run_id") not in (None, live["run_id"])
    ):
        closed = []
    data = closed + ([live] if live else [])
    sample = data[-1]["ts_ms"] if data else current
    expansion = _ratio(_rv(_window(data, 5)), _rv(_window(data, 15)))
    groups = []
    for n in PERIODS:
        width = n * MINUTE
        start = sample - sample % width
        count = int((sample - start) // MINUTE + 1)
        bucket = _window(data, count)
        before = data[:-count]
        observed = min(len(data), count)
        score = _rv(bucket)
        threshold = "≥ 0.040% active" if n == 5 else "Activity only"
        metrics = [
            _item(
                "rv_pct",
                "RV %",
                score,
                "%",
                threshold,
                threshold,
                "Mean one-minute volatility so far. The 5m reference is 0.040%. This is directionless.",
                None,
                "Mean of 100 × √Σ(midpoint changes²) / mean midpoint across available minutes",
            ),
            _item(
                "rv_expansion",
                "RV5 / RV15",
                expansion,
                "x",
                "> 1 active",
                "> 1 active",
                "Both sides use the same trailing measure. Above 1 means volatility is expanding.",
                None,
                "Trailing mean of 5 one-minute RV percentages / trailing mean of 15",
            ),
        ]
        if n <= 5:
            metrics.extend(_short(bucket, _window(before, n), n))
        else:
            metrics.extend(_structure(bucket, before, data, closed, n))
        groups.append(
            {
                "minutes": n,
                "start_ms": start,
                "closes_ms": now_ms - now_ms % width + width,
                "sample_end_ms": start + width,
                "covered": observed,
                "forming": bool(live),
                "complete": bool(bucket) and len(bucket) == n and live is None,
                "rows": metrics,
            }
        )
    return groups


def checklists(rows, side):
    """Closed-data context only. A missing value is unknown, not a pass."""
    seq = _tail(rows)
    results = []
    recent = _window(seq, 15)
    anchors = _window(seq, 30, 15)
    latest = seq[-1] if seq else {}
    c = latest.get("close")
    step = _delta(c, seq[-2]["close"] if len(seq) >= 2 else None)
    rv5, rv15 = _rv(_window(seq, 5)), _rv(recent)
    expansion = _ratio(rv5, rv15)
    count = _skew(seq[-1:], "up_ticks", "down_ticks")
    k, previous = _k(recent), _k(_window(seq, 15, 1))
    dk = _delta(k, previous)
    # Non-overlapping legs ending before the newest confirmation candle.
    trend, pull = _window(seq, 15, 6), _window(seq, 5, 1)
    trend_net = trend[-1]["close"] - trend[0]["open"] if trend else None
    pull_net = pull[-1]["close"] - pull[0]["open"] if pull else None

    def check(label, value, required, ok, digits=3):
        return {
            "label": label,
            "required": required,
            "passed": bool(ok) if value is not None and ok is not None else None,
            "value": "—" if value is None else f"{value:.{digits}f}",
        }

    for direction in [side] if side in ("BUY", "SELL") else ["BUY", "SELL"]:
        sell = direction == "SELL"
        sign = 1 if sell else -1
        edge, op = ("high", max) if sell else ("low", min)
        along, against = ("down", "up") if sell else ("up", "down")
        jump = number(latest.get("max_jump_" + along))
        other = number(latest.get("max_jump_" + against))
        ref = _agg(anchors, edge, op)
        cross = _delta(_agg(recent, edge, op), ref)
        reclaim = _delta(c, ref)
        earlier = _agg(recent[:-1], edge, op)
        impulse = (earlier - c) * sign if earlier is not None else None
        enough = cross is not None and sign * cross > EPS
        stop_edge = _agg(_window(seq, 5), edge, op)
        risk = sign * (stop_edge - c) + STOP_BUFFER if stop_edge is not None else None
        risk_check = check(
            "Structural distance",
            risk,
            "0 < risk ≤ 2.50",
            risk is not None and 0 < risk <= MAX_DISTANCE + EPS,
        )
        rv_check = check(
            "RV5 / RV15", expansion, "> 1.00", expansion is not None and expansion > 1
        )
        with_side = "< 0" if sell else "> 0"
        counter = "> 0" if sell else "< 0"
        results.append(
            {
                "name": "Reversal",
                "side": direction,
                "checks": [
                    check(
                        f"Prior 30m {edge}", ref, "Before trailing 15m", ref is not None
                    ),
                    check(f"15m {edge} sweep", cross, counter, enough),
                    check(
                        "Reclaim after sweep",
                        reclaim,
                        with_side,
                        enough and reclaim * sign < -EPS,
                    ),
                    check(
                        "Subsequent impulse",
                        impulse,
                        "≥ 2 and " + ("lower" if sell else "higher") + " close",
                        impulse is not None
                        and impulse >= 2 - EPS
                        and step * sign < -EPS,
                    ),
                    risk_check,
                    check(
                        f"Max jump {along}",
                        jump,
                        "≥ 0.50 and dominant",
                        None
                        if other is None
                        else jump is not None and jump >= 0.5 and jump > other,
                    ),
                    rv_check,
                ],
            }
        )
        turn = (
            dk is not None and sign * (previous - 50) >= -EPS and sign * dk <= -5 + EPS
        )
        results.append(
            {
                "name": "Pullback",
                "side": direction,
                "checks": [
                    check(
                        "Initial 15m net",
                        trend_net,
                        with_side,
                        trend_net is not None and sign * trend_net < -EPS,
                    ),
                    check(
                        "Next 5m net",
                        pull_net,
                        counter,
                        pull_net is not None and sign * pull_net > EPS,
                    ),
                    check(
                        "Change in K15",
                        dk,
                        "Prev ≥ 50 and Δ ≤ −5" if sell else "Prev ≤ 50 and Δ ≥ 5",
                        turn,
                    ),
                    check(
                        "1m count imbalance",
                        count,
                        with_side,
                        count is not None and count * sign < -EPS,
                        5,
                    ),
                    rv_check,
                    check(
                        "Close change",
                        step,
                        with_side,
                        step is not None and step * sign < -EPS,
                    ),
                    risk_check,
                ],
            }
        )
    return results


def _swing_change(closed, sell):
    # Require a closed neighbour on each side of a pivot. No future bars.
    key, mult = ("high", 1) if sell else ("low", -1)
    points = [r[key] for r in closed[-60:]]
    pivots = [
        v
        for a, v, b in zip(points, points[1:], points[2:])
        if mult * v > max(mult * a, mult * b)
    ]
    if len(pivots) >= 2:
        return pivots[-1] - pivots[-2]


def _structure(bucket, before, all_rows, closed, n):
    _, high, low, close = _span(bucket)
    pos = _k(bucket)
    result = [
        _item(
            "location",
            "Close location",
            pos,
            "%",
            "> 50 / strong > 75",
            "< 50 / strong < 25",
            "Position of the close within this candle.",
            9,
            "100 × (C − L) / (H − L)",
            pos is not None and pos > 50,
            pos is not None and pos < 50,
        )
    ]
    for sell in (True, False):

        def put(
            key, label, x, threshold, msg, rank, formula, ok=False, unit="$", sell=sell
        ):
            result.append(
                _item(
                    ("sell_" if sell else "buy_") + key,
                    label,
                    x,
                    unit,
                    "-" if sell else threshold,
                    threshold if sell else "-",
                    msg,
                    rank,
                    formula,
                    False if sell else ok,
                    ok if sell else False,
                )
            )

        extreme = "high" if sell else "low"
        opposite = "low" if sell else "high"
        sign = 1 if sell else -1
        op = max if sell else min
        edge = high if sell else low
        ref = _agg(_window(before, 30), extreme, op)
        cross = _delta(edge, ref)
        swept = cross is not None and sign * cross > EPS
        reclaim = _delta(close, ref)
        put(
            "level",
            f"Prior 30m {extreme}",
            ref,
            "H > level" if sell else "L < level",
            "Reference before this candle opened.",
            10,
            f"Extreme {extreme} of preceding 30 closed minutes",
            swept,
        )
        put(
            "sweep",
            f"{extreme.title()} sweep",
            cross,
            "> 0" if sell else "< 0",
            "How far this candle crossed the reference.",
            10,
            f"Current {extreme} − prior 30m {extreme}",
            swept,
        )
        put(
            "reclaim",
            "Resistance reclaim" if sell else "Support reclaim",
            reclaim,
            "< 0 after sweep" if sell else "> 0 after sweep",
            "Price returned inside the level after crossing.",
            10,
            f"Close − prior 30m {extreme}",
            swept and sign * reclaim < -EPS,
        )
        edge5 = _agg(_window(all_rows, 5), extreme, op)
        risk = (
            sign * (edge5 - close) + STOP_BUFFER
            if edge5 is not None and close is not None
            else None
        )
        put(
            "risk",
            "Short stop distance" if sell else "Long stop distance",
            risk,
            "0 < risk ≤ 2.50",
            "Distance from current price. Reserves $0.50 for modeled costs.",
            10,
            "Trailing 5m high + 0.25 − C" if sell else "C − trailing 5m low + 0.25",
            risk is not None and 0 < risk <= MAX_DISTANCE + EPS,
        )
        rejection = sign * (edge - close) if edge is not None else None
        put(
            "rejection",
            f"From {extreme}",
            rejection,
            "≥ 1",
            "Distance back from the extreme.",
            9.5,
            f"Absolute distance from {extreme} to close",
            rejection is not None and rejection >= 1 - EPS,
        )
        prior = _agg(bucket[:-1], extreme, op)
        impulse = sign * (prior - close) if prior is not None else None
        put(
            "impulse",
            "Down impulse" if sell else "Up impulse",
            impulse,
            "≥ 2 + lower close" if sell else "≥ 2 + higher close",
            "A later minute confirms the rejection.",
            9.5,
            "Earlier candle high − C" if sell else "C − earlier candle low",
            impulse is not None
            and impulse >= 2 - EPS
            and sign * (close - bucket[-2]["close"]) < -EPS,
        )
        for length, cutoff, priority in ((5, 25, 9), (15, 50, 8.5)):
            value = _wick(_window(all_rows, length), sell)
            put(
                f"wick{length}",
                f"{length}m {'upper' if sell else 'lower'} wick",
                value,
                f"≥ {cutoff}%",
                f"Share of the trailing {length}m range.",
                priority,
                "100 × (H − max(O, C)) / range"
                if sell
                else "100 × (min(O, C) − L) / range",
                value is not None and value >= cutoff - EPS,
                "%",
            )
        delta = _swing_change(closed, sell)
        put(
            "swing",
            "Lower high" if sell else "Higher low",
            delta,
            "< 0" if sell else "> 0",
            "Two confirmed one-minute pivots in the last 60 closed minutes.",
            8.5,
            f"Latest swing {extreme} − preceding swing {extreme}",
            delta is not None and sign * delta < -EPS,
        )
        prev = _agg(_window(before, n), opposite, min if sell else max)
        gap = _delta(close, prev)
        put(
            "break",
            f"Prior {opposite} break",
            gap,
            "< 0" if sell else "> 0",
            "Prior full candle boundary.",
            8,
            f"Close − previous {n}m {opposite}",
            gap is not None and sign * gap < -EPS,
        )
        other = _agg(_window(before, 15), opposite, min if sell else max)
        distance = (
            sign * (edge - other) if edge is not None and other is not None else None
        )
        put(
            "excursion",
            "Prior rise" if sell else "Prior fall",
            distance,
            "≥ 3",
            "Room before a possible reversal.",
            8,
            "H − preceding 15m low" if sell else "Preceding 15m high − L",
            distance is not None and distance >= 3 - EPS,
        )
    for length, weight in ((15, 9.5), (5, 8.5), (30, 8)):
        k = _k(_window(all_rows, length))
        previous = _k(_window(all_rows, length, 1))
        diff = _delta(k, previous)
        up = None if diff is None else diff > EPS and (length != 15 or previous <= 50)
        down = (
            None if diff is None else diff < -EPS and (length != 15 or previous >= 50)
        )
        result.append(
            _item(
                f"k{length}",
                f"Stochastic K{length}",
                k,
                "%",
                "Prev ≤ 50, rising" if length == 15 else "Rising",
                "Prev ≥ 50, falling" if length == 15 else "Falling",
                "Trailing location compared with one minute earlier.",
                weight,
                f"100 × (C − L{length}) / (H{length} − L{length})",
                up,
                down,
            )
        )
        if length == 15:
            result.append(
                _item(
                    "delta_k15",
                    "Change in K15",
                    diff,
                    "pp",
                    "≥ +5",
                    "≤ −5",
                    "Speed of the turn in percentage points.",
                    9.5,
                    "K15 − K15 one minute ago",
                    diff is not None and diff >= 5 - EPS,
                    diff is not None and diff <= -5 + EPS,
                )
            )
    return result
