"""Bridge the live candle engine and the transactional paper strategy journal."""

from __future__ import annotations

import asyncio
import math
import time

from app.analysis.builder import build_row
from app.core import logs
from app.store.candle_explorer import minute_evidence
from app.store.strategy_repo import CheckpointConflict
from app.strategies.bias_engine import BiasEngine

MINUTE = 60_000
SYMBOL = "XAU_USD"


class StrategyService:
    """One live instrument with one shared paper position. No broker order capability."""

    def __init__(self, settings, ingest, repository, clock=None):
        self.settings, self.ingest, self.repo = settings, ingest, repository
        self.now = clock or (lambda: int(time.time() * 1000))
        self.engine = self._engine()
        self.revision = 0
        self.status = "STARTING" if settings.STRATEGIES_ENABLED else "DISABLED"
        self.ready = False
        self.last_quote = None
        self.last_closed = None
        self.last_momentum = None
        self.run_id = self.now()
        self._last_tick = 0
        self._dirty = False
        self._events = []
        self._minutes = []
        self._bias_acks = []
        self._bias_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._stopping = False
        self._task = None

    def _engine(self, state=None):
        s = self.settings
        return BiasEngine(
            symbol=SYMBOL,
            window_minutes=s.BIAS_WINDOW_MINUTES,
            target=s.BIAS_TARGET_POINTS,
            cost=s.STRATEGY_COST_POINTS,
            quote_max_age_seconds=s.STRATEGY_QUOTE_MAX_AGE_SECONDS,
            state=state,
        )

    async def _restore(self):
        try:
            if not await self.repo.ready():
                if self.status != "MIGRATION_REQUIRED":
                    logs.warn(
                        "Strategy alerts require sql/oracle_strategies.sql and sql/oracle_candle_evidence.sql."
                    )
                self.status = "MIGRATION_REQUIRED"
                return False
            self.revision, stored = await self.repo.load(SYMBOL)
            self.engine = self._engine(stored)
            self.ready, self.status = True, "RUNNING"
            self._reset_feed("PROCESS_RESTART" if stored else "FEED_START")
            logs.milestone(
                f"Gold paper strategies are listening to live quotes at revision {self.revision}."
            )
            return True
        except Exception as exc:
            self.ready, self.status = False, "STORAGE_UNAVAILABLE"
            logs.error_throttled(
                "strategy-restore",
                "Strategy state could not be restored. Will retry.",
                exc,
            )
            return False

    async def start(self):
        if not self.settings.STRATEGIES_ENABLED:
            return
        await self._restore()
        self.ingest.engine.close_listeners.append(self.on_close)
        self.ingest.engine.quote_listeners.append(self.on_quote)
        self.ingest.disconnect_listeners.append(self.on_disconnect)
        self._task = asyncio.create_task(self._writer(), name="strategy-journal")

    def _record(self, events):
        self._events.extend(events)
        self._dirty = True
        self._wake.set()
        if max(len(self._events), len(self._minutes)) >= 512 and self.ready:
            self.ready, self.status = False, "JOURNAL_BACKLOG"
            logs.warn(
                "Strategy evaluation paused while the paper decision journal catches up."
            )

    def _reset_feed(self, reason):
        self.run_id = self.now()
        self.last_closed, self.last_momentum = None, None
        self._last_tick, self.last_quote = 0, None
        self._record(self.engine.interrupt(self.run_id, reason))

    def on_disconnect(self):
        if self.ready:
            self._reset_feed("STREAM_DISCONNECTED")

    def on_close(self, symbol, tf, candle):
        if not self.ready or symbol != SYMBOL or tf != "1m":
            return
        ts, received = candle.bucket_ms, self.now()
        if ts < self.run_id or (
            self.last_closed is not None and ts <= self.last_closed
        ):
            return  # first partial bucket or a re-emitted close
        if (
            not self._last_tick
            or candle.last_tick_ms != self._last_tick
            or self._last_tick // MINUTE != ts // MINUTE
        ):
            return  # the ingest engine can still form bars from quotes our freshness checks rejected
        if (
            received - self._last_tick
            > self.settings.STRATEGY_QUOTE_MAX_AGE_SECONDS * 1000
        ):
            self._reset_feed("STALE_CANDLE")
            return
        if not ts + MINUTE <= received < ts + 2 * MINUTE:
            self._reset_feed("LATE_CANDLE")
            return
        contiguous = self.last_closed is not None and ts == self.last_closed + MINUTE
        row = self._row(candle, received, contiguous, forming=False)
        self.last_closed, self.last_momentum = ts, row["momentum"]
        events = self.engine.on_bar(row)
        self._minutes.append(minute_evidence(row, self.engine.board(), events))
        self._record(events)

    def _row(self, candle, now, contiguous, *, forming):
        row = build_row(
            SYMBOL,
            "1m",
            candle,
            run_id=self.run_id,
            sessions="",
            now_ms=now,
            engine=self.ingest.engine,
            forming=forming,
            prev_momentum=self.last_momentum if contiguous else None,
        )
        row.update(max_jump_up=candle.max_jump_up, max_jump_down=candle.max_jump_down)
        return row

    async def set_bias(self, side):
        async with self._bias_lock:
            if not self.ready or self._stopping:
                raise RuntimeError(
                    "The paper journal must be online before changing bias."
                )
            ack = asyncio.get_running_loop().create_future()
            events = self.engine.set_bias(side, self.now())
            self._bias_acks.append(ack)
            self._record(events)
            try:
                await asyncio.wait_for(ack, 8)
            except asyncio.TimeoutError as exc:
                raise RuntimeError(
                    "Bias write pending. Refresh the board to verify its status."
                ) from exc
            return self.snapshot(SYMBOL)

    def on_quote(self, symbol, ts_ms, bid, ask):
        if not self.ready or symbol != SYMBOL:
            return
        if not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask):
            self._reset_feed("INVALID_QUOTE")
            return
        now = self.now()
        lag = self.settings.STRATEGY_QUOTE_MAX_AGE_SECONDS * 1000
        if not -1000 <= now - ts_ms <= lag:
            if self.last_quote is not None:
                self._reset_feed("STALE_QUOTE")
            self.run_id = max(self.run_id, now)
            return
        if self._last_tick and ts_ms < self._last_tick:
            # CandleEngine may have incorporated this tick into a forming bucket.
            self._reset_feed("OUT_OF_ORDER_QUOTE")
            return
        if self._last_tick and ts_ms - self._last_tick > lag:
            self._reset_feed("QUOTE_GAP")
        if not self._last_tick:
            self.run_id = max(self.run_id, min(now, ts_ms))
        self._last_tick = ts_ms
        mid = round((bid + ask) / 2, 8)
        self.last_quote = {"ts_ms": ts_ms, "bid": bid, "ask": ask, "mid": mid}
        events = self.engine.on_quote(ts_ms, mid)
        if events:
            for event in events:
                event["payload"]["market_quote"] = self.last_quote.copy()
            self._record(events)

    async def _writer(self):
        batch = None
        while True:
            if not self.ready and self.status in {
                "MIGRATION_REQUIRED",
                "STORAGE_UNAVAILABLE",
            }:
                if self._stopping:
                    return
                try:
                    await asyncio.wait_for(self._wake.wait(), 15)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
                if self._stopping or not await self._restore():
                    continue
            if batch is None and self._dirty:
                batch = (
                    self.engine.snapshot(),
                    self._events,
                    self._minutes,
                    self._bias_acks,
                )
                self._dirty, self._events, self._minutes, self._bias_acks = (
                    False,
                    [],
                    [],
                    [],
                )
            if batch is None:
                if self._stopping:
                    return
                self._wake.clear()
                await self._wake.wait()
                continue
            try:
                self.revision = await self.repo.save(
                    SYMBOL, self.revision, batch[0], batch[1], minutes=batch[2]
                )
            except CheckpointConflict as exc:
                self.ready, self.status = False, "WRITER_CONFLICT"
                for ack in batch[3] + self._bias_acks:
                    if not ack.done():
                        ack.set_exception(
                            RuntimeError(
                                "Another worker owns the journal. Verify the stored bias."
                            )
                        )
                logs.error(
                    "Strategy journaling stopped because another process owns this symbol. Run one ingest worker.",
                    exc,
                )
                return
            except Exception as exc:
                self.ready, self.status = False, "STORAGE_RETRY"
                logs.error_throttled(
                    "strategy-write",
                    "Strategy journal write failed. New decisions are paused during retry.",
                    exc,
                )
                await asyncio.sleep(1)
                continue  # retain exact batch for a retry after an uncertain commit
            for ack in batch[3]:
                if not ack.done():
                    ack.set_result(self.revision)
            for event in batch[1]:
                if event["kind"] in {
                    "ENTRY_READY",
                    "PAPER_ENTRY",
                    "EXIT",
                    "WARNING",
                    "PROTECTED",
                }:
                    logs.activity(
                        f"Paper {SYMBOL} {event['kind']} {event.get('setup')} {event.get('side')} "
                        f"at {event['ts_ms']} (event {event['id']})."
                    )
            batch = None
            if not self.ready and self.status in {"STORAGE_RETRY", "JOURNAL_BACKLOG"}:
                self.ready, self.status = True, "RUNNING"
                self._reset_feed("JOURNAL_RESUMED")

    def snapshot(self, symbol):
        if symbol != SYMBOL:
            return None
        now = self.now()
        age = now - self.last_quote["ts_ms"] if self.last_quote else None
        forming = None
        if (
            self.ready
            and age is not None
            and age <= self.settings.STRATEGY_QUOTE_MAX_AGE_SECONDS * 1000
        ):
            candle = self.ingest.engine.forming(SYMBOL, "1m")
            if (
                candle
                and not candle.emitted
                and candle.tick_count
                and candle.bucket_ms >= self.run_id
                and candle.last_tick_ms == self._last_tick
                and candle.bucket_ms == now // MINUTE * MINUTE
            ):
                forming = self._row(
                    candle,
                    now,
                    self.last_closed == candle.bucket_ms - MINUTE,
                    forming=True,
                )
        board = self.engine.board(forming=forming)
        return {
            **board,
            "ready": self.ready,
            "status": self.status,
            "now_ms": now,
            "feed_stale": age is None
            or age > self.settings.STRATEGY_QUOTE_MAX_AGE_SECONDS * 1000,
            "quote": self.last_quote,
            "quote_age_ms": age,
            "revision": self.revision,
            "execution_mode": "PAPER",
            "active_symbol": symbol in self.ingest.symbols,
        }

    async def shutdown(self):
        if self._task is None:
            return
        self.ingest.engine.close_listeners.remove(self.on_close)
        self.ingest.engine.quote_listeners.remove(self.on_quote)
        self.ingest.disconnect_listeners.remove(self.on_disconnect)
        self._stopping = True
        self._wake.set()
        try:
            await asyncio.wait_for(self._task, 15)
        except asyncio.TimeoutError:
            logs.error(
                "Strategy shutdown timed out writing its last journal batch. Restart restores the last committed decision."
            )
