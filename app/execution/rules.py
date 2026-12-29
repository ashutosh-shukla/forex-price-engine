"""Fixed IST windows, causal inputs and immutable paper-plan definitions."""

from __future__ import annotations

from app.core.timeutil import ist_dt

M = 60_000
SYMBOL = "XAU_USD"
VERSION = "evening-1"
COST = 0.50
DISTANCE = 3 - COST
GOAL = 9 + COST
ARM = 3
STARTS = (1110, 1140, 1230)
WEEK = [
    "Monday · Late half-hour down on 4/5 dates.",
    "Tuesday · 4/5 subsequent Wednesday evenings reversed Tuesday.",
    "Wednesday · 20:30 half-hour down on 5/6 dates. Sensitive to entry time.",
    "Thursday · 18:30 half-hour up on 4/4 dates, only one raw BUY target.",
    "Friday · 5/5 early drops and late rebounds. No late entry rule.",
    "Weekend · No scheduled trades.",
    "Weekend · No scheduled trades.",
]
SPECS = (
    (
        "Opposing pressure",
        "A short pullback sometimes reversed at the volatility burst. The first minute had a $3 range on 24/25 dates. Its direction varied.",
        "After the 18:28 candle, sum the five signs. A positive total requires a SELL lock and a negative total requires BUY. A tie skips.",
    ),
    (
        "15-minute continuation",
        "Momentum held up better here than at 18:30. The prior 15-minute sign matched the next half-hour on 18/25 dates.",
        "After the 18:58 candle, compare its close with the 18:44 open. Positive requires BUY and negative requires SELL.",
    ),
    (
        "Late selling confirmation",
        "After a red first minute, 12/13 ended lower from 20:32. Only six reached the raw target first.",
        "Require a SELL lock and a red 20:30 candle. Read it after 20:31. No mirrored BUY setup.",
    ),
)
EXIT = "Stop 2.50 • target 9.50 • at +3 move stop to entry next minute • round-trip cost 0.50 • close by deadline."


def midnight(t):
    return ((t // M + 330) // 1440 * 1440 - 330) * M


def sessions(t):
    d = ist_dt(t)

    def leg(n):
        return {"count": 0, "expected": n, "net": None, "first": None, "last": None}

    return {
        "day": d.date().isoformat(),
        "side": "NEUTRAL",
        "locked": False,
        "reason": "Collecting session candles",
        "tokyo": leg(360),
        "london": leg(328),
        "opening30": None,
        "opening": leg(30),
        "weekday": d.strftime("%A"),
        "weekday_note": WEEK[d.weekday()] + " Nov-Dec 2026 • zero entry weight.",
    }


def add_session(bias, bar):
    m = (bar["ts_ms"] // M + 330) % 1440
    for lo, hi, k in [
        (330, 690, "tokyo"),
        (690, 1018, "london"),
        (1020, 1050, "opening"),
    ]:
        if lo <= m < hi and (not bias["locked"] or k == "opening"):
            v = bias[k]
            if not v["count"]:
                v["first"] = bar["open"]
            v["count"] += 1
            v["last"] = bar["close"]
            v["net"] = round(v["last"] - v["first"], 8)
            if k == "opening" and v["count"] == 30:
                bias["opening30"] = v["net"]
    if not bias["locked"]:
        resolve(bias, False)


def resolve(bias, final):
    a, b = bias["tokyo"], bias["london"]
    side = "NEUTRAL"
    if final and any(s["count"] != s["expected"] for s in (a, b)):
        reason = "Missing session minutes. No entries today."
    elif not a["net"] or not b["net"]:
        reason = "A session is flat or still waiting for data."
    elif a["net"] * b["net"] < 0:
        reason = "Tokyo and London disagree."
    else:
        side = "BUY" if a["net"] > 0 else "SELL"
        reason = "Both sessions agree." if final else "Provisional until 16:59 IST."
    bias.update(locked=final, side=side, reason=reason)


def slots(t):
    day = midnight(t)
    items = []
    for i, m in enumerate(STARTS):
        entry = day + (m + (2 if i == 2 else 0)) * M
        name, description, rule = SPECS[i]
        items.append(
            {
                "slot": f"{m // 60:02d}:{m % 60:02d}",
                "name": name,
                "description": description,
                "rule": rule,
                "exit_rule": EXIT,
                "side": "NEUTRAL",
                "state": "WAIT",
                "reason": "Waiting for the scheduled reading.",
                "checks": [],
                "prepare_ms": day + (m - 5) * M,
                "alert_ms": entry - M,
                "entry_ms": entry,
                "deadline_ms": day + (m + 30) * M,
                "trade": None,
            }
        )
    return items


def sign(v):
    return None if v is None else 1 if v > 1e-7 else -1 if v < -1e-7 else 0


def pooled(bars, n, up, down):
    z = bars[-n:]
    if len(z) != n or any(r.get(k) is None for r in z for k in (up, down)):
        return None
    a, b = sum(r[up] for r in z), sum(r[down] for r in z)
    return (a - b) / (a + b) if a + b > 0 else None


def decision(index, bias, bars):
    side = bias["side"]
    checks = []

    def check(label, value, required, passed):
        checks.append(
            {"label": label, "value": value, "required": required, "passed": passed}
        )

    allow = side in ("BUY", "SELL") and bias["locked"]
    check(
        "Session lock",
        side,
        "SELL" if index == 2 else "BUY or SELL",
        allow and (index != 2 or side == "SELL"),
    )
    last = bars[-1] if bars else {}
    if index == 0:
        jump = (
            last["max_jump_up"] - last["max_jump_down"]
            if all(last.get(k) is not None for k in ("max_jump_up", "max_jump_down"))
            else None
        )
        data = {
            "5m move pressure": pooled(bars, 5, "move_up", "move_down"),
            "3m count imbalance": pooled(bars, 3, "up_ticks", "down_ticks"),
            "3m run imbalance": pooled(bars, 3, "max_run_up", "max_run_down"),
            "1m jump up minus down": jump,
            "1m momentum": last.get("momentum"),
        }
        votes = [sign(v) for v in data.values()]
        for (label, value), vote in zip(data.items(), votes):
            check(
                label,
                None if value is None else round(value, 6),
                "Required" if vote is None else f"Vote {vote:+d}",
                value is not None,
            )
        total = None if None in votes else sum(votes)
        ok = total is not None and (total > 0 if side == "SELL" else total < 0)
        check("Five signed votes", total, "> 0 for SELL, < 0 for BUY", ok)
    elif index == 1:
        v = round(last["close"] - bars[-15]["open"], 8) if len(bars) >= 15 else None
        check(
            "15m net change",
            v,
            "< 0 for SELL, > 0 for BUY",
            v is not None and (v < 0 if side == "SELL" else v > 0),
        )
    else:
        body = round(last["close"] - last["open"], 8) if last else None
        check("20:30 close minus open", body, "< 0", body is not None and body < 0)
    fails = [x["label"] for x in checks if not x["passed"]]
    return checks, (", ".join(fails) if fails else "")
