"""A single paper-only IST session. Decision inputs stop at the frozen candle."""

from __future__ import annotations

from copy import deepcopy

from app.core.timeutil import ist_dt

from . import forecast
from .rules import (
    ARM,
    COST,
    DISTANCE,
    GOAL,
    VERSION,
    M,
    add_session,
    decision,
    midnight,
    resolve,
    sessions,
    slots,
)

FINAL = {"STOP", "TARGET", "TIME", "MISSED", "SKIP", "INTERRUPTED"}
ERRORS = ("body", "upper", "lower", "reversal")


def empty_score():
    return {"n": 0, "correct": 0, **{k + "_mae": None for k in ERRORS}}


class Book:
    def __init__(self, now, state=None):
        self.records = {}
        self.changed = False
        self.state = state or {
            "version": VERSION,
            "day_start": midnight(now),
            "bias": sessions(now),
            "slots": slots(now),
            "rows": [],
            "events": [],
            "pending": {},
            "scores": {},
            "sequence": 0,
        }
        if self.state["version"] != VERSION:
            raise ValueError("Unexpected Execution checkpoint version")

    def save(self, kind, key, ts, status, detail, side=None, net=None, correct=None):
        day = ist_dt(ts).date().isoformat()
        uid = f"{VERSION}:{kind}:{day}:{key}"
        self.records[uid] = {
            "id": uid,
            "ts_ms": ts,
            "day": day,
            "kind": kind,
            "key": key,
            "side": side,
            "status": status,
            "net": net,
            "correct": correct,
            "detail": deepcopy(detail),
        }
        self.changed = True

    def event(self, kind, ts, message, slot=""):
        st = self.state
        st["sequence"] += 1
        event = {
            "id": st["sequence"],
            "kind": kind,
            "ts_ms": ts,
            "slot": slot,
            "message": message,
        }
        st["events"] = [event, *st["events"][:49]]
        self.save("event", str(event["id"]), ts, kind, event)

    def transition(self, s, status, ts, msg):
        s.update(state=status, reason=msg)
        self.event(status, ts, msg, s["slot"])
        trade = s["trade"]
        self.save(
            "strategy",
            s["slot"],
            s["entry_ms"],
            status,
            s,
            s["side"],
            trade.get("net") if trade else None,
            status == "TARGET" if status in ("STOP", "TARGET", "TIME") else None,
        )

    def interrupt(self, now, reason):
        for s in self.state["slots"]:
            if s["state"] in ("OPEN", "ARM", "PROTECTED", "READY"):
                self.transition(s, "INTERRUPTED", now, reason + " • outcome unverified")
        for v in self.state["pending"].values():
            self.settle(v, None)
        self.state["pending"].clear()
        self.state["rows"] = []
        self.changed = True

    def roll(self, now):
        st = self.state
        if midnight(now) > st["day_start"]:
            for s in st["slots"]:
                if s["state"] not in FINAL:
                    self.transition(
                        s,
                        "INTERRUPTED" if s["trade"] else "MISSED",
                        now,
                        "Previous day closed without complete coverage.",
                    )
            if now - st["day_start"] >= 2 * 1440 * M:
                self.interrupt(now, "Session gap")
            st.update(day_start=midnight(now), bias=sessions(now), slots=slots(now))
            self.changed = True

    def clock(self, now):
        self.roll(now)
        st = self.state
        b = st["bias"]
        if not b["locked"] and now >= st["day_start"] + 1019 * M:
            resolve(b, True)
            if ist_dt(now).weekday() >= 5:
                b.update(side="NEUTRAL", reason="Weekend")
            self.save("bias", "lock", now, "LOCK", b, b["side"])
            self.event("LOCK", now, b["side"] + " • " + b["reason"])
        for s in st["slots"]:
            if s["state"] in FINAL:
                continue
            if s["state"] == "WAIT" and s["prepare_ms"] <= now < s["alert_ms"]:
                s["side"] = b["side"]
                self.transition(
                    s, "PREPARE", now, "Waiting for the final required candle."
                )
            if s["state"] in ("PREPARE", "WAIT") and now >= s["alert_ms"] + 15000:
                self.transition(
                    s,
                    "MISSED",
                    now,
                    "Required reading was unavailable within 15 seconds of the alert time.",
                )
            if s["state"] == "READY" and now >= s["entry_ms"] + 15000:
                self.transition(s, "MISSED", now, "No fresh reference quote.")
            if s["trade"] and now >= s["deadline_ms"] + M:
                self.transition(s, "INTERRUPTED", now, "No timely closing price.")

    def settle(self, pred, actual):
        n = (pred["end_ms"] - pred["start_ms"]) // M
        val = None
        if actual:
            val = pred["direction"] == actual["direction"]
            s = self.state["scores"].setdefault(str(n), empty_score())
            for k in ERRORS:
                err = abs(pred[k + "_pct"] - actual[k + "_pct"])
                s[k + "_mae"] = ((s[k + "_mae"] or 0) * s["n"] + err) / (s["n"] + 1)
            s["correct"] += int(val)
            s["n"] += 1
        self.save(
            "forecast",
            f"{n}m-{pred['start_ms']}",
            pred["start_ms"],
            "UNSCORED" if val is None else "CORRECT" if val else "WRONG",
            {"prediction": pred, "actual": actual},
            pred["direction"],
            correct=val,
        )

    def bar(self, row, received):
        st = self.state
        ts = row["ts_ms"]
        if ts < st["day_start"] or not ts + M <= received < ts + 2 * M:
            return
        if st["rows"]:
            delta = ts - st["rows"][-1]["ts_ms"]
            if delta <= 0:
                return
            if delta != M:
                self.interrupt(received, "Missing minute")
        self.roll(ts)
        st["rows"] = (st["rows"] + [row])[-121:]
        add_session(st["bias"], row)
        self.save("minute", str(ts), ts, "CLOSED", row)
        for fr in forecast.closed(st["rows"]):
            key = str(fr["minutes"])
            cur = fr["current"]
            pred = fr["next"]
            prev = st["pending"].pop(key, None)
            if prev:
                self.settle(prev, cur if prev["start_ms"] == cur["start_ms"] else None)
            if pred:
                pred["issued_ms"] = received
                st["pending"][key] = pred
                self.save(
                    "forecast",
                    f"{key}m-{pred['start_ms']}",
                    pred["start_ms"],
                    "PENDING",
                    {"prediction": pred, "actual": None},
                    pred["direction"],
                )
        for key, old in list(st["pending"].items()):
            if old["end_ms"] <= ts + M:
                self.settle(st["pending"].pop(key), None)
        self.clock(received)
        for i, s in enumerate(st["slots"]):
            if s["state"] in FINAL:
                continue
            if ts + M == s["alert_ms"] and s["state"] in ("WAIT", "PREPARE"):
                b = st["bias"]
                checks, failure = decision(i, b, st["rows"])
                s.update(
                    side=b["side"],
                    checks=checks,
                    decision_ms=received,
                    bar_ms=ts,
                    bias=deepcopy(b),
                )
                from .metrics import cards, checklists

                # Closed readings only. The front end can inspect these long after the trade.
                s["evidence"] = {
                    "cards": cards(st["rows"], None, ts + M),
                    "checklists": checklists(st["rows"], b["side"]),
                }
                if failure:
                    self.transition(s, "SKIP", received, "Failed • " + failure)
                else:
                    self.transition(
                        s,
                        "READY",
                        received,
                        b["side"] + " • checks passed. Await reference quote.",
                    )
            if s["trade"] and ts + M == s["deadline_ms"]:
                self.exit(s, ts + M, row["close"], "TIME")

    def exit(self, s, ts, px, why):
        trade = s["trade"]
        d = 1 if s["side"] == "BUY" else -1
        result = round((px - trade["entry"]) * d - COST, 8)
        reason = "PROTECTED EXIT" if trade["protected"] and why == "STOP" else why
        trade.update(exit=px, exit_ms=ts, reason=reason, net=result)
        self.transition(s, why, ts, f"{reason} • {result:+.3f} net points")

    def quote(self, t, mid, entry_ok=True):
        self.clock(t)
        for s in self.state["slots"]:
            if s["state"] in FINAL:
                continue
            d = 1 if s["side"] == "BUY" else -1
            if s["state"] == "READY" and t >= s["entry_ms"]:
                if not entry_ok or any(
                    x["state"] in ("OPEN", "ARM", "PROTECTED")
                    for x in self.state["slots"]
                ):
                    self.transition(
                        s,
                        "MISSED",
                        t,
                        "Late or uncommitted signal, or another trade open.",
                    )
                    continue
                s["trade"] = {
                    "entry": mid,
                    "ts_ms": t,
                    "stop": round(mid - d * DISTANCE, 8),
                    "arm": round(mid + d * ARM, 8),
                    "target": round(mid + d * GOAL, 8),
                    "protected": False,
                    "cost": COST,
                    "exit": None,
                    "net": None,
                    "reason": None,
                }
                self.transition(s, "OPEN", t, f"Paper {s['side']} at {mid:.3f}")
            trade = s["trade"]
            if not trade:
                continue
            if t >= s["deadline_ms"]:
                self.transition(s, "INTERRUPTED", t, "Closing minute unavailable.")
                continue
            if s["state"] == "ARM" and t >= trade["protect_ms"]:
                trade.update(protected=True, stop=trade["entry"])
                self.transition(
                    s, "PROTECTED", t, "Stop moved to entry. Costs still apply."
                )
            if d * (mid - trade["stop"]) <= 0:
                self.exit(s, t, mid, "STOP")
            elif d * (mid - trade["target"]) >= 0:
                self.exit(s, t, trade["target"], "TARGET")
            elif s["state"] == "OPEN" and d * (mid - trade["arm"]) >= 0:
                trade["protect_ms"] = (t // M + 1) * M
                self.transition(
                    s, "ARM", t, "+3 touched. Protection starts next minute."
                )
