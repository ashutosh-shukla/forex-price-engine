"""One manually chosen bias, three deterministic signals and a shared paper book."""

from __future__ import annotations

from copy import deepcopy

from . import bias_features as bf
from .catalog import MINUTE
from .catalog import VERSION as LEGACY_VERSION
from .engine import StrategyEngine, _identity, _session
from .rules import EPS, all_pass, number

VERSION = "gold-bias-1"
NAMES = {
    "reversal": (
        "Reversal",
        "Sweep and reclaim a prior hour's level, then wait for a rejection wick and directional tick proof.",
    ),
    "continuation": (
        "Continuation",
        "Measure pressure with your bias and require a strong jump and closing break through a frozen five-minute edge.",
    ),
    "consolidation": (
        "Consolidation",
        "Freeze a narrow box with contracting tick activity. Follow the first break, hold, failed break and five-point extension.",
    ),
}
KEYS = tuple(NAMES)  # Tie priority when several setups reach the same decision quote.
SIDES = ("BUY", "SELL")


def _plan():
    return {
        "state": "WAIT",
        "prev": False,
        "level": None,
        "watch_ms": None,
        "deadline_ms": None,
        "watch_checks": [],
        "confirm_checks": [],
        "checks": [],
    }


def _meter(side):
    return {
        "side": side,
        "counter_ticks": 0,
        "counter_distance": 0.0,
        "last_absorption_ms": None,
        "last_absorption_jump": None,
        "last_absorption_counter": None,
    }


def _edge(f, side, size=""):
    return f.get(("high" if side == "BUY" else "low") + size)


def _clear_context(state):
    state.update(bars=[], box=None, last_box_ms=None)
    state["tick_meter"] = _meter(state["bias"])


class BiasEngine(StrategyEngine):
    """on_bar consumes finalized 1m data. board(forming=...) is a read-only preview."""

    def __init__(
        self,
        symbol="XAU_USD",
        window_minutes=3,
        target=9.0,
        risk=3.0,
        cost=0.5,
        state=None,
        refined=True,
        risk_mode="structure",
        quote_max_age_seconds=None,
    ):
        # Legacy caller arguments are accepted. The new rules always use structure and refined pressure.
        super().__init__(
            symbol=symbol,
            window_minutes=window_minutes,
            target=target,
            risk=risk,
            cost=cost,
            refined=True,
            risk_mode="structure",
            quote_max_age_seconds=quote_max_age_seconds,
        )
        self._config_id = _identity(VERSION, *sorted(self.config.items()))
        self.s.update(
            version=VERSION,
            bias="OFF",
            bias_since_ms=None,
            slots={k: _plan() for k in KEYS},
            tick_meter=_meter("OFF"),
            box_phase="SCANNING",
            continuation_phase="WARMING_UP",
        )
        if state:
            if (
                state.get("version") not in (VERSION, LEGACY_VERSION)
                or state.get("config", {}).get("symbol") != symbol
            ):
                raise ValueError("Incompatible bias strategy checkpoint")
            if state["version"] == VERSION and state.get("config") == self.config:
                self.s = deepcopy(state)
            else:
                for key in ("position", "last_quote_ms", "last_mid", "last_exit_ms", "last_bar_ms"):
                    self.s[key] = deepcopy(state.get(key))
                if state["version"] == VERSION:
                    self.s.update(
                        bias=state["bias"],
                        bias_since_ms=state.get("bias_since_ms"),
                        tick_meter=_meter(state["bias"]),
                    )
        self._closed = bf.readings(self.s["bars"])

    def closed_features(self):
        return deepcopy(self._closed)

    def _finish(self, events, key, kind, now, reason):
        slot = self.s["slots"][key]
        self._emit(events, kind, now, key, self.s["bias"], reason=reason, **self._evidence(slot))
        self.s["slots"][key] = {**_plan(), "prev": slot["prev"], "last_reason": reason}

    def _cancel(self, events, ts, reason):
        for k in KEYS:
            if self.s["slots"][k]["state"] != "WAIT":
                self._finish(events, k, "CANCELLED", ts, reason)
        self.s.update(
            slots={k: _plan() for k in KEYS},
            box=None,
            last_box_ms=None,
            box_phase="SCANNING",
            continuation_phase="WARMING_UP",
        )

    def set_bias(self, side, ts):
        if side not in (*SIDES, "OFF"):
            raise ValueError("Bias must be BUY, SELL or OFF")
        if self.s["bias"] == side:
            return []
        now = int(ts)
        events = []
        old = self.s["bias"]
        self._cancel(events, now, "Manual bias changed")
        self.s.update(bias=side, bias_since_ms=now, tick_meter=_meter(side))
        self._emit(events, "BIAS_CHANGED", now, "bias", side, previous_bias=old)
        return events

    def interrupt(self, ts_ms, reason):
        events = []
        self._cancel(events, int(ts_ms), str(reason))
        _clear_context(self.s)
        self._closed = {}
        if self.s["position"]:
            self.s["position"].update(data_gap=True, opposing_closes=0, warning_flags=[])
        return events

    @staticmethod
    def _evidence(slot):
        return {
            k: deepcopy(slot.get(k))
            for k in (
                "watch_ms",
                "watch_available_ms",
                "deadline_ms",
                "trigger_ms",
                "reference_ms",
                "watch_level",
                "level",
                "structural_wick",
                "checks",
                "watch_checks",
                "confirm_checks",
                "watch_features",
                "trigger_features",
                "box_low",
                "box_high",
            )
        }

    def _start_plan(self, events, key, f, now, checks, level):
        slot = self.s["slots"][key]
        window = self.config["window_minutes"]
        slot.update(
            state="WATCH",
            level=level,
            watch_level=level,
            watch_ms=f["ts_ms"],
            watch_available_ms=now,
            deadline_ms=now + window * MINUTE if window else None,
            watch_checks=checks,
            checks=checks,
            watch_features=dict(f),
        )
        if key == "consolidation":
            slot.update(box_low=self.s["box"]["low"], box_high=self.s["box"]["high"])
        self._emit(events, "WATCH", now, key, self.s["bias"], **self._evidence(slot))

    def _confirm_plan(self, events, key, f, now, checks):
        side = self.s["bias"]
        slot = self.s["slots"][key]
        stop_field = ("low" if side == "BUY" else "high") + ("" if key == "continuation" else "5")
        slot.update(
            state="CONFIRMED",
            trigger_ms=f["ts_ms"],
            reference_ms=f["ts_ms"] + 2 * MINUTE,
            structural_wick=f.get(stop_field),
            confirm_checks=checks,
            checks=checks,
            trigger_features=dict(f),
        )
        self._emit(events, "CONFIRMED", now, key, side, **self._evidence(slot))

    def _directional_plan(self, events, key, f, now):
        side = self.s["bias"]
        reversal = key == "reversal"
        watch = (bf.reversal_watch if reversal else bf.continuation_watch)(f, side)
        slot = self.s["slots"][key]
        armed = all_pass(watch)
        rising = armed and not slot["prev"]
        slot["prev"] = armed
        if slot["state"] == "WAIT":
            if rising:
                self._start_plan(events, key, f, now, watch, _edge(f, side, "" if reversal else "5"))
            return
        if slot["state"] != "WATCH":
            return
        if slot["deadline_ms"] is not None and f["ts_ms"] + 2 * MINUTE > slot["deadline_ms"]:
            self._finish(events, key, "EXPIRED", now, "Reference quote would be outside entry window")
            return
        checks = (bf.reversal_confirm if reversal else bf.continuation_confirm)(f, side, slot["level"])
        slot["checks"] = checks
        if all_pass(checks):
            self._confirm_plan(events, key, f, now, checks)

    def _track_continuation(self, events, f, now):
        checks = bf.continuation_watch(f, self.s["bias"])
        if any(c["value"] is None for c in checks):
            phase = "WARMING_UP"
        else:
            score = sum(c["passed"] for c in checks)
            phase = "ACTIVE" if score == 4 else "WEAKENING" if score >= 2 else "EXHAUSTED"
        if phase != self.s["continuation_phase"]:
            self.s["continuation_phase"] = phase
            self._emit(
                events, "CONTINUATION_STATUS", now, "continuation", self.s["bias"], phase=phase, checks=checks
            )

    def _track_box(self, events, f, now):
        key = "consolidation"
        side, ts = self.s["bias"], f["ts_ms"]
        box = self.s["box"]
        if box and ts > box["expires_ms"]:
            if self.s["slots"][key]["state"] == "WATCH":
                self._finish(events, key, "EXPIRED", now, "Frozen box expired")
            self.s.update(box=None, box_phase="SCANNING")
            box = None
        if box is None:
            checks = bf.box_checks(f)
            last = self.s["last_box_ms"]
            if (
                not all_pass(checks)
                or self.s["slots"][key]["state"] != "WAIT"
                or last is not None
                and ts - last < 10 * MINUTE
            ):
                return
            size = 5 if checks[0]["key"] == "width5" else 15
            box = {
                "low": f["low" + str(size)],
                "high": f["high" + str(size)],
                "minutes": size,
                "watch_ms": ts,
                "expires_ms": ts + 15 * MINUTE,
                "first_ms": None,
                "first_side": None,
                "extended": False,
            }
            self.s.update(box=box, last_box_ms=ts, box_phase="RANGING")
            self._emit(events, "BOX_FORMED", now, key, side, box=box, checks=checks)
            return
        upper, lower = box["high"], box["low"]
        edge = upper if side == "BUY" else lower
        if box["first_side"] is None:
            actual = "BUY" if f["close"] > upper + EPS else "SELL" if f["close"] < lower - EPS else None
            if actual:
                box.update(first_ms=ts, first_side=actual)
                phase = "BREAKOUT" if actual == side else "AGAINST_BIAS"
                self.s["box_phase"] = phase
                self._emit(events, phase, now, key, side, break_direction=actual, box=box)
                if actual == side:
                    self._start_plan(
                        events,
                        key,
                        f,
                        now,
                        [bf.break_check(f, side, edge, "First close outside frozen box")],
                        edge,
                    )
                    self._box_extension(events, box, side, f, now)
            return
        # Observe the original break even when it opposed the selected bias. Only aligned holding can enter.
        actual = box["first_side"]
        broken_edge = upper if actual == "BUY" else lower
        hold = bf.break_check(f, actual, broken_edge, "Second close stayed outside broken edge")
        if not hold["passed"]:
            if self.s["box_phase"] != "FAKEOUT":
                self.s["box_phase"] = "FAKEOUT"
                if self.s["slots"][key]["state"] != "WAIT":
                    self._finish(events, key, "CANCELLED", now, "Price lost the frozen box edge")
                self._emit(events, "FAKEOUT", now, key, side, break_direction=actual, box=box, checks=[hold])
            return
        if self.s["box_phase"] == "FAKEOUT" or actual != side:
            return
        slot = self.s["slots"][key]
        if slot["state"] == "WATCH" and ts == box["first_ms"] + MINUTE:
            self.s["box_phase"] = "EXTENDED" if box["extended"] else "HOLDING"
            self._emit(events, "HOLDING", now, key, side, box=box, checks=[hold])
            if slot["deadline_ms"] is None or ts + 2 * MINUTE <= slot["deadline_ms"]:
                self._confirm_plan(events, key, f, now, [hold])
            else:
                self._finish(events, key, "EXPIRED", now, "Box reference quote would be outside entry window")
        self._box_extension(events, box, side, f, now)

    def _box_extension(self, events, box, side, f, now):
        edge = box["high"] if side == "BUY" else box["low"]
        distance = (f["close"] - edge) * (1 if side == "BUY" else -1)
        if not box["extended"] and distance >= 5 - EPS:
            box["extended"] = True
            self.s["box_phase"] = "EXTENDED"
            self._emit(events, "EXTENSION", now, "consolidation", side, distance=distance, box=box)

    def on_bar(self, row):
        if row.get("symbol", self.symbol) != self.symbol or row.get("tf", "1m") != "1m":
            return []
        ts = int(row["ts_ms"])
        now = int(row.get("captured_ms", ts + MINUTE))
        if self.s["last_bar_ms"] is not None and ts <= self.s["last_bar_ms"]:
            return []
        self.s["last_bar_ms"] = ts
        bar = bf.candle(row)
        if (
            ts % MINUTE
            or not ts + MINUTE <= now < ts + 2 * MINUTE
            or bar is None
            or row.get("source", "live") != "live"
            or row.get("forming")
        ):
            return self.interrupt(now, "Invalid, non-live or late completed bar")
        events = []
        bars = self.s["bars"]
        if bars and (
            ts != bars[-1]["ts_ms"] + MINUTE
            or bar["run_id"] != bars[-1]["run_id"]
            or _session(ts)[0] != _session(bars[-1]["ts_ms"])[0]
        ):
            events.extend(self.interrupt(now, "Non-contiguous candles or capture change"))
        bars = self.s["bars"]
        bars.append(bar)
        del bars[:-75]
        self._closed = f = bf.readings(bars)
        self._position_bar(events, f, now)
        _, clock = _session(ts + MINUTE)
        position = self.s["position"]
        if position and clock == 1350 and _session(position["entry_ms"])[0] == _session(ts)[0]:
            self._exit(events, now, f["close"], "SESSION_CLOSE")
        if not 600 <= clock < 1350:
            if self.s["box"] or any(p["state"] != "WAIT" or p["prev"] for p in self.s["slots"].values()):
                self._cancel(events, now, "Outside entry session")
            return events
        if self.s["bias"] == "OFF" or ts < (self.s["bias_since_ms"] or 0):
            return events
        self._track_continuation(events, f, now)
        for key in ("reversal", "continuation"):
            self._directional_plan(events, key, f, now)
        self._track_box(events, f, now)
        return events

    def _tick(self, ts, price, previous, last_mid):
        meter = self.s["tick_meter"]
        continuous = previous is not None and meter.get("sample_ms") == previous
        meter["sample_ms"] = ts
        if self.s["bias"] == "OFF" or not continuous or last_mid is None:
            return
        if self.s["bias_since_ms"] is not None and previous < self.s["bias_since_ms"]:
            return
        change = (price - last_mid) * (1 if self.s["bias"] == "BUY" else -1)
        if change < -EPS and change >= -0.25 - EPS:
            meter["counter_ticks"] += 1
            meter["counter_distance"] -= change
        elif change > EPS or change < -0.25 - EPS:
            if (
                change >= 0.50 - EPS
                and meter["counter_ticks"] >= 2
                and change >= meter["counter_distance"] - EPS
            ):
                meter.update(
                    last_absorption_ms=ts,
                    last_absorption_jump=change,
                    last_absorption_counter=meter["counter_distance"],
                )
            meter.update(counter_ticks=0, counter_distance=0.0)

    def _eligible_risk(self, slot, price, side):
        wick = slot.get("structural_wick")
        if wick is None:
            return None
        distance = (price - wick) * (1 if side == "BUY" else -1) + 0.25
        if distance <= EPS or distance > 5 + EPS:
            return None
        risk = max(1.5, distance)
        cost = self.config["cost"]
        return risk if (self.config["target"] - cost) / (risk + cost) >= 2 - EPS else None

    def _mark(self, events, ts, price):
        super()._mark(events, ts, price)
        p = self.s["position"]
        if p and p["version"] == VERSION and p.get("exit_after_ms") is not None and ts >= p["exit_after_ms"]:
            self._exit(events, ts, price, "FAILED_LEVEL")

    def _position_bar(self, events, readings, now):
        super()._position_bar(events, readings, now)
        p = self.s["position"]
        if p and p["version"] == VERSION and p["opposing_closes"] >= 2 and p.get("exit_after_ms") is None:
            p["exit_after_ms"] = max(readings["ts_ms"] + MINUTE, now)

    def on_quote(self, ts_ms, mid):
        ts, price = int(ts_ms), number(mid)
        previous, last_mid = self.s["last_quote_ms"], self.s["last_mid"]
        if (
            price is None
            or price <= 0
            or (previous is not None and (ts < previous or ts == previous and price == last_mid))
        ):
            return []
        events = []
        bucket = ts // MINUTE * MINUTE
        if previous is not None and bucket - previous // MINUTE * MINUTE > MINUTE:
            events.extend(self.interrupt(ts, "Gap in quote stream"))
        else:
            self._tick(ts, price, previous, last_mid)
        self.s.update(last_quote_ms=ts, last_mid=price)
        self._mark(events, ts, price)
        side = self.s["bias"]
        if side == "OFF":
            return events
        _, clock = _session(ts)
        for key in KEYS:
            slot = self.s["slots"][key]
            if slot["state"] == "WAIT":
                continue
            if (
                not 600 <= clock < 1350
                or _session(ts)[0] != _session(slot["watch_ms"])[0]
                or slot["deadline_ms"] is not None
                and ts > slot["deadline_ms"]
            ):
                self._finish(events, key, "EXPIRED", ts, "Entry window or session ended")
                continue
            if slot["state"] != "CONFIRMED" or bucket < slot["reference_ms"]:
                continue
            if bucket > slot["reference_ms"]:
                self._finish(events, key, "CANCELLED", ts, "Missed reference quote")
                continue
            quote_check = bf.gauge(
                {"mid": price},
                "mid",
                "Quote still beyond frozen level",
                ">" if side == "BUY" else "<",
                slot["level"],
                "entry",
                "$",
            )
            slot["checks"] = [quote_check]
            if not quote_check["passed"]:
                self._finish(events, key, "CANCELLED", ts, "Quote failed the frozen level")
                continue
            risk = self._eligible_risk(slot, price, side)
            if risk is None:
                self._finish(events, key, "SKIPPED", ts, "Structural stop or net reward/risk outside range")
            elif self.s["position"]:
                self._finish(events, key, "SKIPPED", ts, "Shared paper book already occupied")
            elif self.s["last_exit_ms"] is not None and self.s["last_exit_ms"] // MINUTE == ts // MINUTE:
                self._finish(events, key, "SKIPPED", ts, "Paper position already exited this minute")
            else:
                self._enter(events, ts, price, key, side, slot, risk)
                self.s["slots"][key] = {**_plan(), "prev": slot["prev"], "last_reason": "Paper entry"}
        return events

    def _card_checks(self, key, f, side, slot):
        watch_fn = {"reversal": bf.reversal_watch, "continuation": bf.continuation_watch}
        confirm_fn = {"reversal": bf.reversal_confirm, "continuation": bf.continuation_confirm}
        if key != "consolidation":
            if slot["state"] != "WAIT":
                return confirm_fn[key](f, side, slot["level"])
            return watch_fn[key](f, side)
        box = self.s["box"]
        if not box:
            return bf.box_checks(f)
        actual = box.get("first_side") or side
        return [
            bf.break_check(
                f, actual, box["high"] if actual == "BUY" else box["low"], "Close beyond frozen edge"
            )
        ]

    def _all_checks(self, key, f, side, slot):
        """Full parameter inventory; check stage and the active-stage list distinguish live gates."""
        level = slot.get("level")
        if key == "reversal":
            return bf.reversal_watch(f, side) + bf.reversal_confirm(f, side, level)
        if key == "continuation":
            return bf.continuation_confirm(f, side, level)
        box = self.s["box"]
        if box:
            level = box["high"] if side == "BUY" else box["low"]
        return bf.box_checks(f) + [bf.break_check(f, side, level, "Close beyond frozen edge")]

    def board(self, forming=None):
        live = None
        if forming and forming.get("symbol", self.symbol) == self.symbol and forming.get("tf", "1m") == "1m":
            bar = bf.candle(forming)
            bars = self.s["bars"]
            if bar and (not bars or bar["ts_ms"] > bars[-1]["ts_ms"]):
                contiguous = (
                    bars
                    and bar["ts_ms"] == bars[-1]["ts_ms"] + MINUTE
                    and bar["run_id"] == bars[-1]["run_id"]
                )
                live = bf.readings([*(bars if contiguous else []), bar])
        cards = []
        bias, trade = self.s["bias"], self.s["position"]
        for key in KEYS:
            slot = self.s["slots"][key]
            side = bias if bias != "OFF" else "BUY"
            state = slot["state"] if bias != "OFF" else "DISARMED"
            phase = (
                self.s["continuation_phase"]
                if key == "continuation"
                else self.s["box_phase"]
                if key == "consolidation"
                else slot["state"]
            )
            if bias == "OFF":
                phase = "DISARMED"
            held = bool(trade and trade["setup"] == key)
            if held:
                state = "HOLD"
            name, description = NAMES[key]
            cards.append(
                {
                    "id": key,
                    "name": name,
                    "description": description,
                    "state": state,
                    "phase": phase,
                    "side": bias,
                    "hold_side": trade["side"] if held else None,
                    "level": slot["level"],
                    "watch_ms": slot["watch_ms"],
                    "deadline_ms": slot["deadline_ms"],
                    "checks": self._card_checks(key, self._closed, side, slot) if bias != "OFF" else [],
                    "live_checks": self._card_checks(key, live, side, slot) if bias != "OFF" and live else [],
                    "all_checks": self._all_checks(key, self._closed, side, slot) if bias != "OFF" else [],
                    "all_live_checks": self._all_checks(key, live, side, slot)
                    if bias != "OFF" and live
                    else [],
                    "last_reason": slot.get("last_reason"),
                }
            )
        return {
            **self.config,
            "version": VERSION,
            "config_id": self._config_id,
            "cards": cards,
            "position": deepcopy(trade),
            "last_bar_ms": self.s["last_bar_ms"],
            "last_quote_ms": self.s["last_quote_ms"],
            "last_mid": self.s["last_mid"],
            "warm_bars": len(self.s["bars"]),
            "bias": bias,
            "bias_since_ms": self.s["bias_since_ms"],
            "box": deepcopy(self.s["box"]),
            "tick_meter": deepcopy(self.s["tick_meter"]),
            "features": self.closed_features(),
            "forming_features": live,
            "confirmed_features": self.closed_features(),
            "forming_ms": live.get("ts_ms") if live else None,
        }
