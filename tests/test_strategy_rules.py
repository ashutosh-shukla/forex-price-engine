"""Offline strategy checks. The candles and quotes here are generated, not broker data."""

import json
from datetime import datetime

from app.core.timeutil import IST
from app.strategies.catalog import MINUTE
from app.strategies.engine import StrategyEngine
from app.strategies.rules import (
    all_pass,
    confirm_checks,
    features,
    normalize,
    refinement_checks,
    watch_checks,
)

START = int(datetime(2026, 12, 2, 11, 0, tzinfo=IST).timestamp() * 1000)


def bar(i, o=100.0, h=101.0, l=99.9, c=100.5, **kw):
    ts = START + i * MINUTE
    return dict(
        {
            "ts_ms": ts,
            "captured_ms": ts + MINUTE + 50,
            "run_id": 1,
            "symbol": "XAU_USD",
            "tf": "1m",
            "open_px": o,
            "high_px": h,
            "low_px": l,
            "close_px": c,
            "rv_pct": 0.05,
            "up_ticks": 6,
            "down_ticks": 4,
            "move_up": 0.6,
            "move_down": 0.4,
            "max_run_up": 3,
            "max_run_down": 2,
            "max_jump": 0.1,
            "momentum": 0.2,
            "momentum_accel": 0.1,
            "imbalance": 0.2,
            "move_imbalance": 0.2,
        },
        **kw,
    )


def at(i, offset=0):
    return START + i * MINUTE + offset


def b_confirmed(**config):
    engine = StrategyEngine(**config)
    for i in range(4):
        engine.on_bar(bar(i))
    watch = engine.on_bar(bar(4, max_jump=0.6))
    assert any(e["kind"] == "WATCH" and e["setup"] == "B" for e in watch)
    result = engine.on_bar(bar(5, c=100.7))
    assert any(e["kind"] == "CONFIRMED" and e["setup"] == "B" for e in result)
    assert engine.on_quote(at(6, 59_900), 100.6) == []
    return engine


def enter_b(**kw):
    e = b_confirmed(**kw)
    events = e.on_quote(at(7, 10), 100.7)
    p = e.s["position"]
    assert p["setup"] == "B" and p["side"] == "BUY"
    assert [x["kind"] for x in events] == ["ENTRY_READY", "PAPER_ENTRY"]
    return e


def test_delayed_quote_recheck_and_rearm():
    e = b_confirmed()
    assert e.on_quote(at(7, 15), 100.4)[0]["kind"] == "CANCELLED"
    assert e.s["position"] is None
    assert e.on_quote(at(7, 1000), 101.0) == []


def test_live_buy_gapped_stop_and_idempotence():
    e = enter_b()
    assert e.on_quote(at(7, 10), 100.7) == []
    ex = e.on_quote(at(7, 1000), 96.7)[0]
    assert ex["kind"] == "EXIT" and ex["payload"]["trade"]["net"] == -4.5
    assert ex["payload"]["trade"]["reason"] == "STOP"


def test_close_confirmed_protection_and_no_fixed_hold_timeout():
    e = enter_b(window_minutes=3)
    e.on_quote(at(7, 3000), 104.0)
    assert not e.s["position"]["protected"]
    # The sizing candle and the confirming publication happen before the entry.
    e.on_bar(bar(6))
    events = e.on_bar(bar(7, h=105.0, c=104.0))
    assert any(x["kind"] == "PROTECT_PENDING" for x in events)
    e.on_quote(at(8, 5000), 102)
    assert not e.s["position"]["protected"]
    events = e.on_quote(at(9, 800), 104.0)
    assert any(x["kind"] == "PROTECTED" for x in events)
    for i in range(10, 35):
        e.on_quote(at(i), 103.1)
    assert e.s["position"]
    p = e.on_quote(at(35), 100.7)[0]["payload"]["trade"]
    assert p["reason"] == "BE" and abs(p["net"] + 0.5) < 1e-8


def test_restore_preserves_trade_and_applied_configuration():
    e = enter_b()
    state = json.loads(json.dumps(e.snapshot(), allow_nan=False))
    clone = StrategyEngine(state=state)
    next_tick = (at(7, 4000), 109.0)
    assert clone.on_quote(*next_tick) == e.on_quote(*next_tick)
    changed = StrategyEngine(risk=4, target=10, cost=1, state=state)
    assert changed.s["position"]["target_points"] == 8 and changed.s["position"]["cost_points"] == 0.5
    assert changed.s["bars"] == []
    p = changed.on_quote(*next_tick)[0]["payload"]["trade"]
    assert p["net"] == 7.5


def test_gap_after_session_uses_actual_observed_quote():
    e = enter_b()
    events = e.on_quote(at(24 * 60 + 7), 95.0)
    p = next(x["payload"]["trade"] for x in events if x["kind"] == "EXIT")
    assert p["reason"] == "SESSION_GAP" and p["data_gap"] and p["exit"] == 95.0


def test_invalid_late_bars_reset_without_retroactive_entry():
    e = b_confirmed()
    ev = e.on_bar(bar(6, captured_ms=at(8, 300)))
    assert any(x["kind"] == "CANCELLED" for x in ev)
    assert not e.s["bars"] and not e.on_quote(at(8, 400), 101.0)
    assert not e.on_bar(bar(5))


def test_nullable_metrics_and_directional_mirrors():
    rows = [normalize(bar(i, o=100 + i, h=102 + i, l=99 + i, c=101 + i)) for i in range(15)]
    f = features(rows)
    assert f["net15"] == 15 and abs(f["pressure5"] - 0.2) < 1e-8
    assert all_pass(watch_checks("A", "BUY", f)[0])
    assert not all_pass(watch_checks("A", "SELL", f)[0])
    assert watch_checks("D", "BUY", f)[1] == 108
    assert all_pass(confirm_checks("D", "BUY", f, 100.0)[0])
    assert all_pass(confirm_checks("E", "BUY", dict(f, close=120.0), 100.0)[0])
    assert all_pass(refinement_checks("SELL", dict(f, location=0.24, run3=-0.2)))
    assert not all_pass(refinement_checks("SELL", dict(f, location=0.25, run3=-0.2)))
    assert watch_checks("C", "BUY", dict(f, pull=-1.0))[0][1]["passed"]
    assert features(rows[:3])["rv5"] is None
    for r in rows:
        r["up_ticks"] = r["down_ticks"] = 0
    assert features(rows)["count15"] is None


def test_box_watch_break_retest_and_failure_are_distinct():
    e = StrategyEngine(window_minutes=10)
    for i in range(6):
        ev = e.on_bar(bar(i, o=100, h=103.5, l=100, c=102))
    assert any(x["kind"] == "WATCH" and x["side"] == "NEUTRAL" for x in ev)
    ev = e.on_bar(bar(6, o=102, h=104.5, l=101, c=104))
    assert any(x["setup"] == "X" and x["kind"] == "CONFIRMED" for x in ev)
    ev = e.on_bar(bar(7, o=104, h=104.4, l=103.7, c=104))
    assert any(x["setup"] == "G" and x["kind"] == "CONFIRMED" for x in ev)
    e.on_quote(at(8, 10), 104.0)
    ev = e.on_bar(bar(8, o=104, h=104.1, l=102.0, c=102.5))
    assert any(x["setup"] == "H" and x["side"] == "SELL" and x["kind"] == "CONFIRMED" for x in ev)
    ev = e.on_quote(at(9, 10), 104.0)
    assert any(x["kind"] == "PAPER_ENTRY" and x["setup"] == "G" for x in ev)
    ev = e.on_quote(at(10, 10), 102.0)
    assert any(x["kind"] == "SKIPPED" and x["setup"] == "H" for x in ev)
    assert e.s["position"]["setup"] == "G"


def test_no_clock_limit_does_not_reuse_a_stale_confirmed_quote():
    e = b_confirmed(window_minutes=0)
    assert e.s["slots"]["B"]["BUY"]["deadline_ms"] is None
    events = e.on_quote(at(8, 1000), 101.0)
    assert any(x["kind"] == "CANCELLED" for x in events) and e.s["position"] is None


def test_configurable_structural_risk_gate():
    e = b_confirmed(risk_mode="structure")
    # The reference entry is $3.05 above the three-bar low, plus $0.25 is too wide for this $8 target.
    ev = e.on_quote(at(7, 100), 102.95)
    assert any(x["kind"] == "SKIPPED" for x in ev)
    e = b_confirmed(risk_mode="structure")
    ev = e.on_quote(at(7, 10), 102.05)
    p = e.s["position"]
    assert abs(p["risk_points"] - 2.4) < 1e-8 and abs(p["stop"] - 99.65) < 1e-8


def test_conflicting_simultaneous_candidates_do_not_open_two_positions():
    e = b_confirmed()
    state = e.snapshot()
    buy = state["slots"]["B"]["BUY"]
    state["slots"]["C"]["SELL"] = {**buy, "level": 102.0}
    e = StrategyEngine(state=state)
    events = e.on_quote(at(7), 101.0)
    assert sum(x["kind"] == "SKIPPED" for x in events) == 2 and e.s["position"] is None


def test_range_edge_equality_prevents_breakout():
    e = StrategyEngine()
    for i in range(6):
        e.on_bar(bar(i, o=101, h=104, l=100, c=102))
    ev = e.on_bar(bar(6, o=102, h=104, l=100, c=104))
    assert not any(x["kind"] == "CONFIRMED" and x["setup"] == "X" for x in ev)
    snapshot = e.board()
    assert [len(c["branches"]) for c in snapshot["cards"]] == [3, 1, 1, 2, 3]


def test_hold_evidence_and_identity_survive_restart_and_next_watch():
    engine = enter_b()
    position = engine.s["position"]
    side = engine.board()["cards"][0]["branches"][2]["sides"]["BUY"]
    assert side["state"] == "HOLD" and len(side["watch_checks"]) == 2
    assert len(side["confirm_checks"]) == 4 and side["checks"][0]["label"].startswith("Decision quote")
    assert position["config_id"] == engine.board()["config_id"]
    assert position["refined"] is True
    assert StrategyEngine(refined=False).board()["config_id"] != position["config_id"]


def test_box_lean_and_strong_close_are_diagnostics():
    e = StrategyEngine()
    for i in range(6):
        e.on_bar(bar(i, o=101, l=100, h=103.5, c=103.4))
    assert e.board()["box"]["lean"] == "BUY"
    e.on_bar(bar(6, o=103.3, l=103.2, h=104.2, c=104.1))
    # A clean-looking break still records an observation only. Its distance is measured at the quote.
    ev = e.on_quote(at(8, 25), 104.2)
    obs = next(x for x in ev if x["setup"] == "X" and x["kind"] == "OBSERVED")
    assert obs["payload"]["break_quality"]["strong_close"] and e.s["position"] is None


def test_refined_gate_consumes_first_failed_confirm_and_cannot_chase_next_close():
    engine = StrategyEngine()
    # No 15m history exists until i=14. The first closing break at i=15 has a midpoint close.
    for i in range(15):
        engine.on_bar(bar(i, h=101.0, l=99.9, c=100.6))
    events = engine.on_bar(bar(15, o=100.5, h=103, l=100, c=101.5))
    assert any(e["kind"] == "CONFIRMED" and e["setup"] == "A" for e in events)
    assert any(e["kind"] == "CANCELLED" and e["setup"] == "A+" for e in events)
    events = engine.on_bar(bar(16, o=101.5, h=103, l=101, c=102.9))
    assert not any(e["setup"] == "A+" and e["kind"] in ("WATCH", "CONFIRMED") for e in events)


def test_distinct_same_millisecond_quote_can_trigger_exit():
    engine = enter_b()
    events = engine.on_quote(at(7, 10), 109.0)
    assert any(e["kind"] == "EXIT" and e["payload"]["trade"]["reason"] == "TARGET" for e in events)
    assert engine.on_quote(at(7, 10), 109.0) == []


def test_ready_at_inclusive_deadline_and_pending_shadow_does_not_consume_fresh_watch():
    engine = b_confirmed(window_minutes=2)
    # An intervening completed candle can rearm B while the preceding decision is still pending.
    events = engine.on_bar(bar(6, max_jump=0.7))
    assert any(e["kind"] == "WATCH" and e["setup"] == "B" for e in events)
    events = engine.on_quote(at(7, 50), 101.0)
    assert any(e["kind"] == "PAPER_ENTRY" and e["setup"] == "B" for e in events)
    assert engine.s["slots"]["B"]["BUY"]["watch_ms"] == at(6)
