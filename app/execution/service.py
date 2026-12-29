"""Attach Execution to existing quotes. One asynchronous journal writer, no orders."""

from __future__ import annotations

import asyncio
import math
import time
from copy import deepcopy

from app.analysis.builder import build_row
from app.core import logs
from app.store.strategy_repo import CheckpointConflict

from . import forecast, metrics
from .book import Book, empty_score
from .rules import SYMBOL, VERSION, M


class ExecutionService:
    def __init__(self, settings, ingest, repo, clock=None):
        self.ingest = ingest
        self.repo = repo
        self.cfg = settings
        self.now = clock or (lambda: int(time.time() * 1000))
        self.lag = settings.STRATEGY_QUOTE_MAX_AGE_SECONDS * 1000
        self.run = self.now()
        self.last = None
        self.valid_from = self.run
        self.book = Book(self.run)
        self.loaded = False
        self.storage = "restoring"
        self.rev = 0
        self.task = None
        self.stopping = False
        self.quotes = []
        self.wake = asyncio.Event()
        self.retry_at = 0
        self.batch = None
        self.visible = []
        self.committed_slots = deepcopy(self.book.state["slots"])

    async def restore(self):
        try:
            self.rev, stored = await self.repo.load()
            self.book = Book(self.now(), stored)
            self.visible = list(self.book.state["events"])
            if stored:
                self.book.interrupt(self.now(), "Process restart")
            self.committed_slots = deepcopy(self.book.state["slots"])
            self.run = self.valid_from = self.now()
            self.last = None
            self.loaded = True
            self.storage = "ready"
            logs.milestone(f"Execution paper journal ready at revision {self.rev}.")
        except Exception as exc:  # noqa: BLE001 - contain and log storage failures at the service boundary
            self.storage = "offline"
            self.retry_at = self.now() + 15000
            logs.error_throttled(
                "execution-load",
                "Execution paused. Check Oracle and sql/oracle_execution.sql. Retrying.",
                exc,
            )

    async def start(self):
        if not self.cfg.EXECUTION_ENABLED:
            self.storage = "disabled"
            return
        await self.restore()
        self.ingest.engine.close_listeners.append(self.close)
        self.ingest.engine.quote_listeners.append(self.quote)
        self.ingest.disconnect_listeners.append(self.disconnect)
        self.task = asyncio.create_task(self.writer(), name="execution-journal")

    def disconnect(self):
        if self.loaded and self.last:
            self.book.interrupt(self.now(), "Feed gap")
            self.book.event(
                "STALE", self.now(), "Price feed interrupted. Paper signals paused."
            )
            self.wake.set()
        self.last = None
        self.valid_from = self.run = self.now()

    def quote(self, symbol, t, bid, ask):
        if symbol != SYMBOL:
            return
        now = self.now()
        if not (
            math.isfinite(bid)
            and math.isfinite(ask)
            and 0 < bid <= ask
            and -1000 <= now - t <= self.lag
        ):
            self.disconnect()
            return
        if self.last and t < self.last["ts_ms"]:
            self.disconnect()
            return
        if self.last and t - self.last["ts_ms"] > self.lag:
            self.disconnect()
        if self.last is None:
            self.valid_from = max(self.valid_from, t)
        mid = round((bid + ask) * 0.5, 8)
        self.last = {"ts_ms": t, "bid": bid, "ask": ask, "mid": mid}
        if not self.loaded or self.storage != "ready":
            return
        m = (t // M + 330) % 1440
        if self.cfg.EXECUTION_QUOTE_AUDIT and (1105 <= m < 1170 or 1225 <= m < 1260):
            self.quotes.append([t, now, bid, ask])
            if len(self.quotes) >= 512:
                self.flush_quotes()
        seq = self.book.state["sequence"]
        committed = any(
            s["state"] == "READY"
            and s["entry_ms"] <= t < s["entry_ms"] + min(15000, self.lag)
            and now < s["entry_ms"] + min(15000, self.lag)
            for s in self.committed_slots
        )
        self.book.quote(t, mid, entry_ok=committed)
        if self.book.state["sequence"] != seq:
            self.wake.set()

    def flush_quotes(self):
        if self.quotes:
            t = self.quotes[0][0]
            self.book.save(
                "quotes",
                f"{self.rev}-{t}-{len(self.book.records)}",
                t,
                "ORDERED",
                {
                    "columns": ["feed_ms", "receive_ms", "bid", "ask"],
                    "rows": self.quotes,
                },
            )
            self.quotes = []

    def minute(self, candle, forming):
        history = self.book.state["rows"]
        prev = (
            history[-1]
            if history and history[-1]["ts_ms"] + M == candle.bucket_ms
            else {}
        )
        r = build_row(
            SYMBOL,
            "1m",
            candle,
            run_id=self.run,
            sessions="",
            now_ms=self.now(),
            engine=self.ingest.engine,
            forming=forming,
            prev_momentum=prev.get("momentum"),
        )
        for key in ("open", "high", "low", "close"):
            r[key] = r.pop(key + "_px")
        r.update(max_jump_up=candle.max_jump_up, max_jump_down=candle.max_jump_down)
        return {
            k: v for k, v in r.items() if not k.endswith("s") or not k[-2:-1].isdigit()
        }

    def close(self, symbol, tf, candle):
        if symbol != SYMBOL or tf != "1m" or self.storage != "ready":
            return
        now = self.now()
        if not self.last or candle.bucket_ms < self.valid_from:
            return
        if (
            candle.last_tick_ms != self.last["ts_ms"]
            or now - candle.last_tick_ms > self.lag
            or not candle.bucket_ms + M <= now < candle.bucket_ms + 2 * M
        ):
            self.disconnect()
            return
        r = self.minute(candle, False)
        if r["partial"]:
            self.disconnect()
            return
        self.book.bar(r, now)
        self.wake.set()

    def snapshot(self):
        now = self.now()
        q = dict(self.last or {"ts_ms": None, "bid": None, "ask": None, "mid": None})
        age = max(0, now - q["ts_ms"]) if q["ts_ms"] is not None else None
        q.update(stale=age is None or age > self.lag, age_ms=age)
        state = self.book.state
        current = None
        if not q["stale"]:
            st = self.ingest.engine.forming(SYMBOL, "1m")
            if (
                st
                and st.tick_count
                and not st.emitted
                and st.bucket_ms == now // M * M
                and st.last_tick_ms == q["ts_ms"]
            ):
                current = self.minute(st, True)
        rows = state["rows"]
        frames = forecast.frames(rows, now, current)
        for fr in frames:
            key = str(fr["minutes"])
            fr.update(
                score=state["scores"].get(key, empty_score()),
                frozen=state["pending"].get(key),
            )
        slots = [
            {k: v for k, v in s.items() if k != "evidence"}
            for s in self.committed_slots
        ]
        return {
            "now_ms": now,
            "version": VERSION,
            "quote": q,
            "storage": self.storage,
            "bias": state["bias"],
            "slots": slots,
            "cards": metrics.cards(rows, current, now),
            "checklists": metrics.checklists(rows, state["bias"]["side"]),
            "forecasts": frames,
            "validation": forecast.validation(),
            "events": self.visible,
            "revision": self.rev,
            "mode": "PAPER",
            "symbol": SYMBOL,
        }

    async def flush(self):
        if self.batch is None:
            self.flush_quotes()
            if not self.book.changed:
                return
            self.batch = (
                self.rev,
                deepcopy(self.book.state),
                list(self.book.records.values()),
            )
            self.book.records = {}
            self.book.changed = False
        self.rev = await asyncio.wait_for(self.repo.save(*self.batch), timeout=8)
        committed = self.batch[1]
        self.batch = None
        if self.storage == "offline":
            # Persist the interruption before publishing a recovered state.
            if self.book.changed:
                self.wake.set()
                return
            self.last = None
            self.run = self.valid_from = self.now()
        self.visible = committed["events"]
        self.committed_slots = committed["slots"]
        self.storage = "ready"

    async def writer(self):
        while True:
            now = self.now()
            try:
                if self.storage == "ready":
                    if self.last and now - self.last["ts_ms"] > self.lag:
                        self.disconnect()
                    # At the day boundary let the prior 23:59 candle close first.
                    if (
                        now // M == self.book.state["day_start"] // M + 1440
                        and self.last
                    ):
                        pass
                    else:
                        self.book.clock(now)
                if self.loaded and (self.stopping or now >= self.retry_at):
                    if (
                        self.book.changed
                        or self.batch
                        or self.stopping
                        or (self.quotes and now - self.quotes[0][1] > 15000)
                    ):
                        await self.flush()
                elif not self.loaded and now >= self.retry_at and not self.stopping:
                    await self.restore()
                if self.stopping:
                    if self.loaded:
                        await self.flush()
                    return
            except CheckpointConflict as exc:
                self.storage = "conflict"
                self.loaded = False
                logs.error(
                    "Execution halted. Another worker owns the paper journal.", exc
                )
                return
            except Exception as exc:  # noqa: BLE001 - contain and log storage failures at the service boundary
                logs.error_throttled(
                    "execution-write",
                    "Execution journal unavailable. Entries suspended.",
                    exc,
                )
                self.storage = "offline"
                self.retry_at = now + 5000
                self.disconnect()
                if self.stopping:
                    return
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
            except asyncio.TimeoutError:  # noqa: UP041 - Python 3.10
                pass
            self.wake.clear()

    async def shutdown(self):
        if not self.task:
            return
        self.ingest.engine.close_listeners.remove(self.close)
        self.ingest.engine.quote_listeners.remove(self.quote)
        self.ingest.disconnect_listeners.remove(self.disconnect)
        if self.loaded:
            self.book.interrupt(self.now(), "Service shutdown")
        self.stopping = True
        self.wake.set()
        try:
            await asyncio.wait_for(self.task, 15)
        except asyncio.TimeoutError:  # noqa: UP041 - Python 3.10
            logs.warn(
                "Execution shutdown timed out. Verify the last committed history."
            )
