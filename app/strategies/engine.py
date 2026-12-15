"""Deterministic single-symbol strategy book. It emits events and never places broker orders."""

from __future__ import annotations

import hashlib
from copy import deepcopy

from app.core.timeutil import ist_dt

from .catalog import CARDS, MINUTE, PRIORITY, RULE_TEXT, RULES, SIDES, VERSION
from .rules import (
    EPS,
    all_pass,
    check,
    confirm_checks,
    features,
    level_check,
    normalize,
    number,
    refinement_checks,
    watch_checks,
)


def _identity(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:32]


def _session(ts):
    dt = ist_dt(ts)
    return dt.date().isoformat(), dt.hour * 60 + dt.minute


def _slot():
    return {
        "state": "WAIT",
        "stage": "WATCH_CHECKS",
        "prev": False,
        "checks": [],
        "watch_ms": None,
        "watch_available_ms": None,
        "deadline_ms": None,
        "watch_level": None,
        "level": None,
    }


class StrategyEngine:
    def __init__(
        self,
        symbol="XAU_USD",
        window_minutes=10,
        target=8.0,
        risk=3.0,
        cost=0.5,
        state=None,
        refined=True,
        risk_mode="fixed",
        quote_max_age_seconds=None,
    ):
        if isinstance(window_minutes, bool) or not isinstance(window_minutes, int) or window_minutes < 0:
            raise ValueError("window_minutes must be a nonnegative whole number")
        if any(number(v) is None or v <= 0 for v in (risk, target)) or number(cost) is None or cost < 0:
            raise ValueError("Invalid risk, target or cost")
        if risk_mode not in ("fixed", "structure"):
            raise ValueError("risk_mode must be fixed or structure")
        self.symbol = symbol
        self.config = {
            "symbol": symbol,
            "window_minutes": window_minutes,
            "target": float(target),
            "risk": float(risk),
            "cost": float(cost),
            "refined": refined,
            "risk_mode": risk_mode,
        }
        if quote_max_age_seconds is not None:
            self.config["quote_max_age_seconds"] = quote_max_age_seconds
        self.s = {
            "version": VERSION,
            "config": self.config,
            "bars": [],
            "slots": {},
            "position": None,
            "box": None,
            "last_box_ms": None,
            "last_bar_ms": None,
            "last_quote_ms": None,
            "last_mid": None,
            "last_exit_ms": None,
            "last_event": None,
        }
        self._clear_watches()
        if state:
            if state.get("version") != VERSION or state.get("config", {}).get("symbol") != symbol:
                raise ValueError("Incompatible strategy checkpoint")
            if state["config"] == self.config:
                self.s = deepcopy(state)
                self.s.setdefault("pending", {})
            else:
                for key in ("position", "last_quote_ms", "last_mid", "last_exit_ms", "last_bar_ms"):
                    self.s[key] = deepcopy(state.get(key))
        self._config_id = _identity(VERSION, *sorted(self.config.items()))

    def _clear_watches(self):
        self.s["slots"] = {key: {side: _slot() for side in SIDES} for key in RULES}
        self.s.update(bars=[], box=None, last_box_ms=None, pending={})

    def snapshot(self):
        return deepcopy(self.s)

    def _diagnostic(self, key):
        return key in ("F", "X") or key == ("A" if self.config["refined"] else "A+")

    def board(self):
        cards = []
        for card_id, name, description, keys in CARDS:
            branches = []
            for key in keys:
                sides = deepcopy(self.s["slots"][key])
                for side in SIDES:
                    pending = self.s["pending"].get(key + side)
                    if pending and sides[side]["state"] == "WAIT":
                        sides[side] = deepcopy(pending)
                trade = self.s["position"]
                if trade and trade["setup"] == key:
                    side = sides[trade["side"]]
                    side.update(deepcopy(trade.get("entry_evidence", {})))
                    side.update(
                        state="HOLD",
                        stage="HOLD",
                        level=trade.get("level"),
                        active_watch_ms=trade["watch_ms"],
                    )
                branches.append(
                    {
                        "id": key,
                        "name": RULES[key][0],
                        "description": RULES[key][1],
                        "diagnostic": self._diagnostic(key),
                        "watch_rule": RULE_TEXT[key][0],
                        "confirm_rule": RULE_TEXT[key][1],
                        "sides": sides,
                    }
                )
            cards.append({"id": card_id, "name": name, "description": description, "branches": branches})
        return {
            **self.config,
            "version": VERSION,
            "config_id": self._config_id,
            "cards": cards,
            "position": deepcopy(self.s["position"]),
            "last_bar_ms": self.s["last_bar_ms"],
            "last_quote_ms": self.s["last_quote_ms"],
            "last_mid": self.s["last_mid"],
            "warm_bars": len(self.s["bars"]),
            "box": deepcopy(self.s["box"]),
        }

    def _emit(self, events, kind, now, key, side, **payload):
        ident = _identity(
            self._config_id,
            self.symbol,
            kind,
            key,
            side,
            now,
            payload.get("watch_ms"),
            payload.get("reason"),
            (payload.get("trade") or {}).get("id"),
        )
        event = {
            "id": ident,
            "ts_ms": int(now),
            "kind": kind,
            "setup": key,
            "side": side,
            "symbol": self.symbol,
            "payload": deepcopy(payload),
        }
        self.s["last_event"] = {"id": ident, "kind": kind, "ts_ms": int(now)}
        events.append(event)

    def _end(self, events, kind, now, key, side, reason, slot=None):
        if slot is None:
            slot = self.s["slots"][key][side]
        self._emit(events, kind, now, key, side, reason=reason, **self._evidence(slot))
        self._release(key, side, slot, reason)

    def _release(self, key, side, slot, reason):
        if self.s["pending"].get(key + side) is slot:
            del self.s["pending"][key + side]
        else:
            self.s["slots"][key][side] = {
                **_slot(),
                "prev": slot["prev"],
                "checks": slot["checks"],
                "last_reason": reason,
            }

    @staticmethod
    def _evidence(slot):
        return {
            k: slot.get(k)
            for k in (
                "watch_ms",
                "watch_available_ms",
                "watch_level",
                "level",
                "deadline_ms",
                "trigger_ms",
                "reference_ms",
                "checks",
                "watch_checks",
                "confirm_checks",
                "box_low",
                "box_high",
                "break_quality",
                "box_lean",
            )
        }

    def interrupt(self, ts_ms, reason):
        events = []
        for key, sides in self.s["slots"].items():
            for side, slot in sides.items():
                if slot["state"] != "WAIT":
                    self._end(events, "CANCELLED", ts_ms, key, side, str(reason))
        for slot in list(self.s["pending"].values()):
            key, side = slot["setup"], slot["side"]
            self._end(events, "CANCELLED", ts_ms, key, side, str(reason), slot)
        self._clear_watches()
        if self.s["position"]:
            self.s["position"]["data_gap"] = True
            self.s["position"]["opposing_closes"] = 0
            self.s["position"]["warning_flags"] = []
        return events

    def _start(self, events, key, side, readings, now, checks, level, emit=True):
        ts = readings["ts_ms"]
        window = self.config["window_minutes"]
        deadline = ts + (window + 1) * MINUTE if window else None
        slot = self.s["slots"][key][side]
        slot.update(
            state="WATCH",
            stage="CONFIRM_CHECKS",
            watch_ms=ts,
            watch_available_ms=now,
            level=level,
            watch_level=level,
            deadline_ms=deadline,
            watch_checks=deepcopy(checks),
            checks=checks,
        )
        if emit:
            self._emit(events, "WATCH", now, key, side, **self._evidence(slot))
        return slot

    def _confirm(self, events, key, side, readings, now, checks, level):
        slot = self.s["slots"][key][side]
        slot.update(
            state="CONFIRMED",
            stage="QUOTE_CHECK",
            confirm_checks=deepcopy(checks),
            checks=checks,
            setup=key,
            side=side,
            trigger_location=readings["location"],
            level=level,
            trigger_ms=readings["ts_ms"],
            reference_ms=readings["ts_ms"] + 2 * MINUTE,
            structural_wick=readings["three_low" if side == "BUY" else "three_high"],
        )
        self._emit(events, "CONFIRMED", now, key, side, **self._evidence(slot))

    def _evaluate_side(self, events, key, side, readings, now, in_session):
        slot = self.s["slots"][key][side]
        checks, level = watch_checks(key, side, readings)
        armed = in_session and all_pass(checks)
        fresh = armed and not slot["prev"]
        slot["prev"] = armed
        if slot["state"] == "CONFIRMED":
            return
        if slot["state"] == "WATCH":
            if slot["deadline_ms"] is not None and readings["ts_ms"] + 2 * MINUTE > slot["deadline_ms"]:
                self._end(events, "EXPIRED", now, key, side, "Entry window elapsed")
            else:
                base, confirm_level = confirm_checks(key, side, readings, slot["watch_level"])
                extra = refinement_checks(side, readings) if key == "A+" else []
                slot["checks"] = base + extra
                if all_pass(base):
                    if extra and not all_pass(extra):
                        self._end(events, "CANCELLED", now, key, side, "Refined close or runs failed")
                    else:
                        self._confirm(events, key, side, readings, now, base + extra, confirm_level)
                    return
                if key == "F":
                    self._end(events, "CANCELLED", now, key, side, "Next bar lost count tilt")
                return
        slot = self.s["slots"][key][side]
        slot.update(checks=checks, stage="WATCH_CHECKS")
        if fresh and (level is not None or key == "F"):
            self._start(events, key, side, readings, now, checks, level)

    def _box_bar(self, events, readings, now, in_session):
        ts, box = readings["ts_ms"], self.s["box"]
        width = readings["box_high"] - readings["box_low"] if readings["box_high"] is not None else None
        width_check = [check("Six-bar high minus low", width, "between", [3, 4], "$")]
        for key in ("G", "H", "X"):
            for slot in self.s["slots"][key].values():
                if slot["state"] == "WAIT":
                    slot["checks"] = width_check
        if box and box["deadline_ms"] is not None and ts + 2 * MINUTE > box["deadline_ms"]:
            for key in ("G", "H", "X"):
                for side, slot in self.s["slots"][key].items():
                    if slot["state"] == "WATCH":
                        self._end(events, "EXPIRED", now, key, side, "Box window elapsed")
            self.s["box"] = box = None
        if box is None:
            last = self.s["last_box_ms"]
            if not in_session or not all_pass(width_check) or last is not None and ts - last < 10 * MINUTE:
                return
            # Keep the directional lean informational; either edge can still break first.
            watch_location = (readings["close"] - readings["box_low"]) / width
            lean = "BUY" if watch_location >= 2 / 3 else "SELL" if watch_location <= 1 / 3 else "NEUTRAL"
            for key in ("G", "H", "X"):
                for side in SIDES:
                    slot = self._start(events, key, side, readings, now, width_check, None, False)
                    slot.update(box_low=readings["box_low"], box_high=readings["box_high"], box_lean=lean)
            box = {
                "high": readings["box_high"],
                "low": readings["box_low"],
                "watch_ms": ts,
                "lean": lean,
                "watch_close_location": watch_location,
                "first_side": None,
                "deadline_ms": slot["deadline_ms"],
                "first_ms": None,
            }
            self.s.update(box=box, last_box_ms=ts)
            self._emit(events, "WATCH", now, "G", "NEUTRAL", box=box, **self._evidence(slot))
            return
        lower, upper, close = box["low"], box["high"], readings["close"]
        if box["first_side"] is None:
            breaks = {
                side: level_check("First closing break", close, upper if side == "BUY" else lower, side)
                for side in SIDES
            }
            for side, c in breaks.items():
                for key in ("X", "G", "H"):
                    lookup_side = ("SELL" if side == "BUY" else "BUY") if key == "H" else side
                    self.s["slots"][key][lookup_side]["checks"] = [c]
            direction = next((side for side, c in breaks.items() if c["passed"]), None)
            if direction:
                other = "SELL" if direction == "BUY" else "BUY"
                edge = upper if direction == "BUY" else lower
                box.update(first_side=direction, first_ms=ts)
                for key, side in (("G", direction), ("X", direction), ("H", other)):
                    inactive = "SELL" if side == "BUY" else "BUY"
                    self.s["slots"][key][inactive] = _slot()
                    self.s["slots"][key][side]["level"] = edge
                self._confirm(events, "X", direction, readings, now, [breaks[direction]], edge)
            return
        side = box["first_side"]
        other = "SELL" if side == "BUY" else "BUY"
        edge = upper if side == "BUY" else lower
        stay = level_check("Close stays outside broken edge", close, edge, side)
        if self.s["slots"]["G"][side]["state"] == "WATCH":
            touch = check(
                "Retest of broken edge",
                readings["low"] if side == "BUY" else readings["high"],
                "<=" if side == "BUY" else ">=",
                edge + 0.25 if side == "BUY" else edge - 0.25,
                "$",
            )
            checks = [touch, stay]
            self.s["slots"]["G"][side]["checks"] = checks
            if not stay["passed"]:
                self._end(events, "CANCELLED", now, "G", side, "Price closed back through the edge")
            elif touch["passed"]:
                self._confirm(events, "G", side, readings, now, checks, edge)
        if self.s["slots"]["H"][other]["state"] == "WATCH":
            inside = check("Close strictly inside box", close, "inside", [lower, upper], "$")
            self.s["slots"]["H"][other]["checks"] = [inside]
            if inside["passed"]:
                self._confirm(events, "H", other, readings, now, [inside], edge)
            elif (side == "BUY" and close <= lower + EPS) or (side == "SELL" and close >= upper - EPS):
                self._end(events, "CANCELLED", now, "H", other, "Price reached the far edge")
        if all(slot["state"] == "WAIT" for k in ("G", "H", "X") for slot in self.s["slots"][k].values()):
            self.s["box"] = None

    def on_bar(self, row):
        if row.get("symbol", self.symbol) != self.symbol or row.get("tf", "1m") != "1m":
            return []
        ts = int(row["ts_ms"])
        now = int(row.get("captured_ms", ts + MINUTE))
        prev_ts = self.s["last_bar_ms"]
        if prev_ts is not None and ts <= prev_ts:
            return []
        bar = normalize(row)
        events = []
        if (
            ts % MINUTE
            or now < ts + MINUTE
            or now >= ts + 2 * MINUTE
            or bar is None
            or row.get("source", "live") != "live"
            or row.get("forming")
        ):
            events = self.interrupt(now, "Invalid, non-live or late completed bar")
            self.s["last_bar_ms"] = ts
            return events
        bars = self.s["bars"]
        if bars and (
            bars[-1]["ts_ms"] + MINUTE != ts
            or bars[-1]["run_id"] != bar["run_id"]
            or _session(ts)[0] != _session(bars[-1]["ts_ms"])[0]
        ):
            events = self.interrupt(now, "Non-contiguous candles or capture change")
        self.s["last_bar_ms"] = ts
        bars = self.s["bars"]
        bars.append(bar)
        del bars[:-15]
        readings = features(bars)
        # A watch can re-arm on this completed bar while its previous signal awaits the next quote.
        for key, sides in self.s["slots"].items():
            for side, slot in sides.items():
                if slot["state"] == "CONFIRMED":
                    self.s["pending"][key + side] = slot
                    sides[side] = {**_slot(), "prev": slot["prev"]}
        self._position_bar(events, readings, now)
        _, clock = _session(ts + MINUTE)
        if clock == 22 * 60 + 30:
            # The just-completed final minute provides the session close if received on time.
            position = self.s["position"]
            if position and _session(position["entry_ms"])[0] == _session(ts)[0]:
                self._exit(events, now, readings["close"], "SESSION_CLOSE")
        in_session = 600 <= clock < 1350
        if not in_session:
            if (
                self.s["pending"]
                or self.s["box"]
                or any(
                    slot["state"] != "WAIT" for sides in self.s["slots"].values() for slot in sides.values()
                )
            ):
                events.extend(self.interrupt(now, "Outside entry session"))
            return events
        for key in ("A", "A+", "B", "C", "D", "E", "F"):
            for side in SIDES:
                self._evaluate_side(events, key, side, readings, now, in_session)
        self._box_bar(events, readings, now, in_session)
        return events

    def _trade_event(self, events, kind, ts, position, **details):
        self._emit(
            events,
            kind,
            ts,
            position["setup"],
            position["side"],
            watch_ms=position["watch_ms"],
            trade=position,
            **details,
        )

    def _position_bar(self, events, readings, now):
        position = self.s["position"]
        if (
            not position
            or readings["ts_ms"] < position["entry_ms"] // MINUTE * MINUTE
            or _session(readings["ts_ms"])[0] != _session(position["entry_ms"])[0]
        ):
            return
        side = position["side"]
        sign = 1 if side == "BUY" else -1
        if (
            not position["protected"]
            and position["protect_from_ms"] is None
            and sign * (readings["close"] - position["entry"]) >= 3 - EPS
        ):
            position["protect_from_ms"] = readings["ts_ms"] + 2 * MINUTE
            self._trade_event(
                events, "PROTECT_PENDING", now, position, reason="Favorable close of at least $3"
            )
        failed = (
            position["level"] is not None
            and sign * (readings["close"] - position["level"]) < -EPS
            and readings["imbalance"] is not None
            and sign * readings["imbalance"] < 0
        )
        position["opposing_closes"] = position["opposing_closes"] + 1 if failed else 0
        flags = []
        if failed:
            flags.append("LEVEL_FAILED")
        if position["opposing_closes"] >= 2:
            flags.append("LEVEL_FAILED_TWICE")
        if (
            readings["momentum"] is not None
            and readings["momentum_accel"] is not None
            and sign * readings["momentum"] < 0
            and sign * readings["momentum_accel"] <= -3.187
        ):
            flags.append("ADVERSE_ACCELERATION")
        start = position["entry_ms"] // MINUTE * MINUTE
        if (
            readings["ts_ms"] == start + 4 * MINUTE
            and not position["data_gap"]
            and position["mfe"] < 2 - EPS
            and sign * (readings["close"] - position["entry"]) <= EPS
        ):
            flags.append("STALL_FIVE")
        previous = position["warning_flags"]
        position["warning_flags"] = flags
        position["warning"] = ", ".join(flags) or None
        for flag in flags:
            if flag not in previous:
                self._trade_event(
                    events,
                    "WARNING",
                    now,
                    position,
                    reason=flag,
                    bar_ms=readings["ts_ms"],
                    close=readings["close"],
                    count_imbalance=readings["imbalance"],
                    acceleration=readings["momentum_accel"],
                    momentum=readings["momentum"],
                )

    def _exit(self, events, ts, price, reason):
        position = self.s["position"]
        sign = 1 if position["side"] == "BUY" else -1
        gross = sign * (price - position["entry"])
        position.update(
            status="CLOSED",
            exit_ms=ts,
            exit=price,
            gross=gross,
            net=gross - position["cost_points"],
            reason=reason,
        )
        self._trade_event(events, "EXIT", ts, position, reason=reason)
        self.s.update(position=None, last_exit_ms=ts)

    def _mark(self, events, ts, price):
        position = self.s["position"]
        if position is None:
            return
        date, clock = _session(ts)
        if date != _session(position["entry_ms"])[0] or clock >= 1350:
            position["data_gap"] = True
            self._exit(events, ts, price, "SESSION_GAP")
            return
        sign = 1 if position["side"] == "BUY" else -1
        delta = sign * (price - position["entry"])
        position["mfe"] = max(position["mfe"], delta)
        position["mae"] = max(position["mae"], -delta)
        if (
            position["protect_from_ms"] is not None
            and ts >= position["protect_from_ms"]
            and not position["protected"]
        ):
            position.update(stop=position["entry"], protected=True)
            self._trade_event(
                events, "PROTECTED", ts, position, reason="Entry-price stop active in paper book"
            )
        if sign * (price - position["stop"]) <= EPS:
            self._exit(events, ts, price, "BE" if position["protected"] else "STOP")
        elif sign * (price - position["target_price"]) >= -EPS:
            self._exit(events, ts, position["target_price"], "TARGET")

    def _eligible_risk(self, slot, price, side):
        if self.config["risk_mode"] == "fixed":
            return self.config["risk"]
        wick = slot["structural_wick"]
        if wick is None:
            return None
        distance = (price - wick) * (1 if side == "BUY" else -1) + 0.25
        if distance <= EPS or distance > 5 + EPS:
            return None
        risk = max(1.5, distance)
        cost = self.config["cost"]
        rr = (self.config["target"] - cost) / (risk + cost)
        return risk if 2 - EPS <= rr <= 3 + EPS else None

    def _enter(self, events, ts, price, key, side, slot, risk):
        sign = 1 if side == "BUY" else -1
        position = {
            "id": _identity(self._config_id, key, side, slot["watch_ms"], slot["trigger_ms"], ts),
            "version": self.s["version"],
            "config_id": self._config_id,
            "refined": self.config["refined"],
            "entry_evidence": deepcopy(self._evidence(slot)),
            "symbol": self.symbol,
            "setup": key,
            "side": side,
            "status": "OPEN",
            "entry_ms": ts,
            "entry": price,
            "target_points": self.config["target"],
            "risk_points": risk,
            "cost_points": self.config["cost"],
            "risk_mode": self.config["risk_mode"],
            "window_minutes": self.config["window_minutes"],
            "watch_ms": slot["watch_ms"],
            "trigger_ms": slot["trigger_ms"],
            "reference_ms": slot["reference_ms"],
            "level": slot["level"],
            "stop": price - sign * risk,
            "initial_stop": price - sign * risk,
            "target_price": price + sign * self.config["target"],
            "protected": False,
            "protect_from_ms": None,
            "warning": None,
            "warning_flags": [],
            "opposing_closes": 0,
            "mfe": 0.0,
            "mae": 0.0,
            "data_gap": False,
        }
        self.s["position"] = position
        self._emit(events, "ENTRY_READY", ts, key, side, quote=price, trade=position, **self._evidence(slot))
        self._emit(events, "PAPER_ENTRY", ts, key, side, quote=price, trade=position, **self._evidence(slot))

    def on_quote(self, ts_ms, mid):
        ts = int(ts_ms)
        price = number(mid)
        previous = self.s["last_quote_ms"]
        if price is None or price <= 0:
            return []
        if previous is not None and (ts < previous or ts == previous and price == self.s["last_mid"]):
            return []
        self.s.update(last_quote_ms=ts, last_mid=price)
        events = []
        bucket = ts // MINUTE * MINUTE
        # A stop during an unobserved interval cannot be reconstructed.
        if previous is not None and bucket - previous // MINUTE * MINUTE > MINUTE:
            events.extend(self.interrupt(ts, "Gap in quote stream"))
        self._mark(events, ts, price)
        candidates = []
        quote_date, clock = _session(ts)
        streams = [
            (key, side, slot) for key, sides in self.s["slots"].items() for side, slot in sides.items()
        ]
        streams.extend((slot["setup"], slot["side"], slot) for slot in self.s["pending"].values())
        for key, side, slot in streams:
            if slot["state"] not in ("WATCH", "CONFIRMED"):
                continue
            deadline = slot["deadline_ms"]
            if (
                (deadline is not None and bucket > deadline)
                or not 600 <= clock < 1350
                or quote_date != _session(slot["watch_ms"])[0]
            ):
                self._end(events, "EXPIRED", ts, key, side, "Entry window or session ended", slot)
                continue
            if slot["state"] != "CONFIRMED" or bucket < slot["reference_ms"]:
                continue
            if bucket > slot["reference_ms"]:
                self._end(events, "CANCELLED", ts, key, side, "Missed reference quote", slot)
                continue
            if key == "H":
                checks = [
                    check(
                        "Decision quote inside box", price, "inside", [slot["box_low"], slot["box_high"]], "$"
                    )
                ]
            elif key == "F":
                checks = []
            else:
                checks = [level_check("Decision quote beyond frozen level", price, slot["level"], side)]
            slot["checks"] = checks
            if key in ("G", "X"):
                loc = slot.get("trigger_location")
                location_check = check(
                    "Close in outer third",
                    loc,
                    ">=" if side == "BUY" else "<=",
                    2 / 3 if side == "BUY" else 1 / 3,
                )
                margin = (price - slot["level"]) * (1 if side == "BUY" else -1)
                margin_check = check("Quote beyond edge", margin, ">=", 0.5, "$")
                quality = {
                    "strong_close": location_check["passed"] and margin_check["passed"],
                    "checks": [location_check, margin_check],
                }
                slot["break_quality"] = quality
                if self.s["box"] and self.s["box"]["watch_ms"] == slot["watch_ms"]:
                    self.s["box"]["break_quality"] = quality
            if checks and not all_pass(checks):
                self._end(events, "CANCELLED", ts, key, side, "Quote failed the frozen level", slot)
            elif self._diagnostic(key):
                self._emit(events, "OBSERVED", ts, key, side, quote=price, **self._evidence(slot))
                self._release(key, side, slot, "Observation recorded")
            else:
                risk = self._eligible_risk(slot, price, side)
                if risk is None:
                    self._end(
                        events,
                        "SKIPPED",
                        ts,
                        key,
                        side,
                        "Structural stop or net reward/risk outside range",
                        slot,
                    )
                else:
                    candidates.append((key, side, slot, risk))
        reason = None
        if self.s["position"]:
            reason = "A paper position is already open"
        elif self.s["last_exit_ms"] is not None and self.s["last_exit_ms"] // MINUTE == ts // MINUTE:
            reason = "This bar already closed a paper position"
        elif len({side for _, side, _, _ in candidates}) > 1:
            reason = "Opposite directions at the same decision quote"
        for key, side, slot, risk in sorted(candidates, key=lambda item: PRIORITY.index(item[0])):
            if reason:
                self._end(events, "SKIPPED", ts, key, side, reason, slot)
            else:
                self._enter(events, ts, price, key, side, slot, risk)
                self._release(key, side, slot, "Paper entry")
                reason = "Higher-priority same-side branch took the position"
        return events
