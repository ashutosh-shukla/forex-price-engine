"""Exercise the live listener, Oracle boundary and cold start without account credentials."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

from app.core.config import Settings
from app.core.hub import Hub
from app.ingest.engine import CandleEngine
from app.store.strategy_repo import CheckpointConflict
from app.strategies.service import StrategyService

START = 1796189400000  # 2026-12-02, inside trading hours
SYMBOL = "XAU_USD"


class TapeWriter:
    def add_tick(self, *args):
        pass

    def queue_candle(self, *args):
        pass


class TestStore:
    def __init__(self, present=True):
        self.present = present
        self.revision = 0
        self.state = None
        self.events = []
        self.minutes = []
        self.fail_once = False
        self.conflict = False

    async def ready(self):
        return self.present

    async def load(self, symbol):
        return self.revision, deepcopy(self.state)

    async def save(self, symbol, expected, state, events, *, minutes=()):
        if self.conflict:
            raise CheckpointConflict("unrelated writer")
        assert expected == self.revision
        if self.fail_once:
            self.fail_once = False
            raise OSError("simulated transient write failure")
        self.revision += 1
        self.state = deepcopy(state)
        self.events.extend(deepcopy(events))
        self.minutes.extend(deepcopy(minutes))
        return self.revision


def fixture(store):
    settings = Settings(
        _env_file=None, STRATEGIES_ENABLED=True, STRATEGY_WINDOW_MINUTES=5, STRATEGY_QUOTE_MAX_AGE_SECONDS=15
    )
    ingest = SimpleNamespace(
        engine=CandleEngine(["1m"], Hub(), TapeWriter()), symbols=[SYMBOL], disconnect_listeners=[]
    )
    clock = [START]
    svc = StrategyService(settings, ingest, store, lambda: clock[0])
    return svc, ingest, clock


def test_live_candles_generate_durable_events_without_manual_capture():
    async def exercise():
        repo = TestStore()
        svc, ingest, clock = fixture(repo)
        await svc.start()
        for b in range(22):
            for t, offset in ((0, 0), (10, 1), (20, 0.3), (30, 1.3), (40, 0.6), (50, 1.6)):
                ts = START + b * 60000 + t * 1000
                price = 3600 + b * 1.6 + offset
                clock[0] = ts
                ingest.engine.on_tick(SYMBOL, ts, price - 0.10, price + 0.10)
            await asyncio.sleep(0)
        board = svc.snapshot(SYMBOL)
        assert board["ready"] and len(board["cards"]) == 3 and board["warm_bars"] > 0
        assert board["bias"] == "OFF" and board["forming_features"]
        assert not board["feed_stale"] and board["quote"]["ask"] > board["quote"]["bid"]
        assert svc.snapshot("EUR_USD") is None
        changed = await svc.set_bias("BUY")
        assert changed["bias"] == "BUY" and repo.state["bias"] == "BUY"
        await svc.shutdown()
        assert repo.revision > 5 and repo.state["last_bar_ms"] == START + 20 * 60000
        kinds = {event["kind"] for event in repo.events}
        assert "PAPER_ENTRY" not in kinds and len(repo.minutes) == 21
        assert not ingest.engine.quote_listeners and not ingest.engine.close_listeners

    asyncio.run(exercise())


def test_database_outage_recovers_once_and_conflict_stops_recording():
    async def exercise():
        store = TestStore()
        svc, _, clock = fixture(store)
        store.fail_once = True
        await svc.start()
        await asyncio.sleep(0)
        assert svc.status == "STORAGE_RETRY"
        svc.on_quote(SYMBOL, clock[0], 10, 11)
        assert svc.last_quote is None
        for _ in range(65):
            if svc.ready:
                break
            await asyncio.sleep(0.025)
        assert svc.ready and store.revision >= 1
        store.conflict = True
        svc.on_disconnect()
        await asyncio.sleep(0)
        assert svc.status == "WRITER_CONFLICT" and not svc.ready
        await svc.shutdown()

    asyncio.run(exercise())


def test_missing_migration_and_expired_quotes_do_not_arm_alerts():
    async def exercise():
        svc, _, clock = fixture(TestStore(False))
        await svc.start()
        assert svc.status == "MIGRATION_REQUIRED"
        svc.on_quote(SYMBOL, clock[0], 10, 11)
        assert svc.last_quote is None
        await svc.shutdown()
        svc, _, clock = fixture(TestStore())
        await svc.start()
        svc.on_quote(SYMBOL, clock[0], 10, 11)
        clock[0] += 20000
        svc.on_quote(SYMBOL, clock[0] - 19000, 10, 11)
        assert svc.snapshot(SYMBOL)["feed_stale"]
        await svc.shutdown()

    asyncio.run(exercise())


def test_real_application_lifespan_private_board_and_live_listener():
    import time
    from unittest.mock import patch
    import httpx
    from app.api import main
    from app.store.schema import ANALYSIS_TABLES, REQUIRED_TABLES

    class BootDB:
        async def start(self):
            pass

        async def close(self):
            pass

        async def fetchall(self, sql, *args):
            if "user_tables" in sql:
                return [{"table_name": name} for name in REQUIRED_TABLES + ANALYSIS_TABLES]
            if "FROM pe_pairs" in sql:
                return [{"symbol": SYMBOL}]
            return []

        async def executemany(self, sql, rows, *args):
            return len(rows)

    async def check():
        settings = Settings(
            _env_file=None,
            ENGINE_ENV="production",
            API_KEY_PEPPER="k" * 40,
            ADMIN_API_KEY="a" * 40,
            WS_TOKEN_SECRET="s" * 40,
            SEED_PAIRS="",
            ORACLE_ADB_USER="fixture",
            ORACLE_ADB_PASSWORD="fixture",
            ORACLE_ADB_DSN="fixture",
            OANDA_API_KEY="",
            OANDA_ACCOUNT_ID="",
            AUTO_ANALYSIS_ENABLED=False,
            STRATEGIES_ENABLED=True,
            ALERT_WEBHOOK_URL="",
            EXECUTION_ENABLED=False,  # this fixture only implements the original strategy store
        )
        store = TestStore()
        with (
            patch.object(main, "settings", settings),
            patch.object(main, "Database", return_value=BootDB()),
            patch.object(main, "StrategyRepository", return_value=store),
        ):
            async with main.lifespan(main.app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=main.app), base_url="http://test"
                ) as client:
                    url = "/v1/strategies/state"
                    assert (await client.get(url)).status_code == 401
                    assert (await client.get("/ui/strategies.html")).status_code == 200
                    assert (await client.get("/ui/config.json")).status_code == 404
                    ts = int(time.time() * 1000)
                    main.app.state.ingest.engine.on_tick(SYMBOL, ts, 3500.0, 3500.2)
                    res = await client.get(url, headers={"X-Admin-Key": settings.ADMIN_API_KEY})
                    assert res.status_code == 200, res.text
                    board = res.json()
                    assert board["ready"] and board["quote"]["mid"] == 3500.1
                    assert board["execution_mode"] == "PAPER" and len(board["cards"]) == 3
                    bias_url = "/v1/strategies/bias"
                    assert (await client.post(bias_url, json={"side": "SELL"})).status_code == 401
                    saved = await client.post(bias_url, json={"side": "SELL"}, headers={"X-Admin-Key": settings.ADMIN_API_KEY})
                    assert saved.status_code == 200 and saved.json()["bias"] == "SELL"
            assert store.revision >= 1

    asyncio.run(check())


def test_delayed_feed_cannot_arm_pending_entries_on_recovery():
    async def exercise():
        store = TestStore()
        svc, ingest, clock = fixture(store)
        await svc.start()
        for b in range(20):
            for part in range(0, 60, 10):
                ts = START + b * 60000 + part * 1000
                clock[0] = ts + 25000
                price = 3550 + b + part / 10
                ingest.engine.on_tick(SYMBOL, ts, price - 0.1, price + 0.1)
            await asyncio.sleep(0)
        assert svc.snapshot(SYMBOL)["warm_bars"] == 0
        ts = clock[0] + 2000
        clock[0] = ts
        ingest.engine.on_tick(SYMBOL, ts, 3572, 3572.2)
        assert svc.snapshot(SYMBOL)["warm_bars"] == 0
        await svc.shutdown()
        assert not any(
            e["kind"] in ("WATCH", "CONFIRMED", "ENTRY_READY", "PAPER_ENTRY") for e in store.events
        )

    asyncio.run(exercise())
