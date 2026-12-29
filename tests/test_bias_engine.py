"""Deterministic bias rules, replay parity and checkpoint regressions; synthetic candles only."""

from datetime import datetime

from app.core.timeutil import IST
from app.strategies.bias_engine import BiasEngine
from app.strategies.catalog import MINUTE
from app.strategies.engine import StrategyEngine

BASE = int(datetime(2026, 12, 8, 11, 0, tzinfo=IST).timestamp() * 1000)


def t(i):
    return BASE + MINUTE * i


def bar(i, **kwargs):
    return dict(
        {
            "ts_ms": t(i),
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "rv_pct": 0.05,
            "move_up": 5,
            "move_down": 4,
            "up_ticks": 30,
            "down_ticks": 20,
            "max_run_up": 6,
            "max_run_down": 3,
            "max_jump_up": 0.75,
            "max_jump_down": 0.40,
            "max_jump": 0.75,
            "momentum": 0.3,
            "momentum_accel": 0.2,
            "imbalance": 0.2,
            "move_imbalance": 0.11,
            "tick_count": 90,
            "run_id": 1,
        },
        **kwargs,
    )


def mirror(row):
    result = dict(row)
    for key in ("open", "close"):
        result[key] = 200 - row[key]
    result.update(high=200 - row["low"], low=200 - row["high"])
    for a, b in (
        ("move_up", "move_down"),
        ("up_ticks", "down_ticks"),
        ("max_run_up", "max_run_down"),
        ("max_jump_up", "max_jump_down"),
    ):
        result[a], result[b] = row[b], row[a]
    for key in ("max_jump", "momentum", "momentum_accel", "imbalance", "move_imbalance"):
        result[key] *= -1
    return result


def play(engine, bars, side):
    return [event for row in bars for event in engine.on_bar(row if side == "BUY" else mirror(row))]


def kinds(events, key=None):
    return [e["kind"] for e in events if key is None or e["setup"] == key]


def cont_bars():
    return [bar(i) for i in range(14)] + [bar(14, close=100.30), bar(15, high=102, low=100, close=101.8)]


def open_cont(side="BUY"):
    e = BiasEngine()
    e.set_bias(side, BASE)
    events = play(e, cont_bars(), side)
    assert kinds(events, "continuation")[-2:] == ["WATCH", "CONFIRMED"]
    assert e.on_quote(t(16), 101.4 if side == "BUY" else 98.6) == []
    entry = e.on_quote(t(17), 101.4 if side == "BUY" else 98.6)
    assert kinds(entry) == ["ENTRY_READY", "PAPER_ENTRY"]
    return e


def test_default_off_requires_operator_and_forming_is_preview_only():
    e = BiasEngine()
    assert not play(e, cont_bars(), "BUY")
    closed = e.closed_features()
    before = e.snapshot()
    preview = e.board(forming=bar(16, high=110, close=110))
    assert preview["forming_features"]["close"] == 110 and preview["features"] == closed
    assert before == e.snapshot()
    assert [c["id"] for c in preview["cards"]] == ["reversal", "continuation", "consolidation"]
    assert all(c["state"] == "DISARMED" for c in preview["cards"])


def test_continuation_requires_new_close_and_first_reference_quote_and_is_symmetric():
    for side in ("BUY", "SELL"):
        e = open_cont(side)
        p = e.s["position"]
        assert p["side"] == side and p["version"] == e.s["version"] and p["setup"] == "continuation"
        assert abs(p["risk_points"] - 1.65) < 1e-8 and p["target_points"] == 9
        assert p["entry_evidence"]["watch_features"]["ts_ms"] == t(14)
        assert p["entry_evidence"]["trigger_features"]["ts_ms"] == t(15)
        direction = 1 if side == "BUY" else -1
        exit_events = e.on_quote(t(17) + 1, p["entry"] + direction * 10)
        assert exit_events[-1]["payload"]["trade"]["net"] == 8.5
        assert exit_events[-1]["payload"]["reason"] == "TARGET"


def test_missing_opposing_extreme_reference_rejection_and_bias_flip_block_entry():
    e = BiasEngine()
    e.set_bias("BUY", BASE)
    rows = cont_bars()
    rows[-1]["max_jump_down"] = None
    assert "CONFIRMED" not in kinds(play(e, rows, "BUY"), "continuation")
    assert e.on_quote(t(17), 101.4) == []
    assert any(evt["kind"] == "CANCELLED" for evt in e.set_bias("SELL", t(17)))
    for quote, expected in ((101.0, "CANCELLED"), (105.0, "SKIPPED")):
        book = BiasEngine()
        book.set_bias("BUY", BASE)
        play(book, cont_bars(), "BUY")
        assert kinds(book.on_quote(t(17), quote)) == [expected]


def test_bias_flip_off_restart_and_legacy_migration_keep_open_risk():
    book = open_cont()
    trade = book.snapshot()["position"]
    book.set_bias("SELL", t(17) + 100)
    assert book.s["position"] == trade
    book.set_bias("OFF", t(17) + 200)
    restored = BiasEngine(state=book.snapshot())
    restored.interrupt(t(17) + 201, "RECONNECT")
    assert restored.s["bias"] == "OFF" and restored.s["position"]["id"] == trade["id"]
    assert restored.on_quote(t(17) + 202, 98)[-1]["payload"]["reason"] == "STOP"
    old = StrategyEngine().snapshot()
    old["position"] = dict(trade, version=old["version"])
    migrated = BiasEngine(state=old)
    assert migrated.s["position"] == old["position"] and migrated.s["bias"] == "OFF"
    assert migrated.on_quote(t(17) + 203, 120)[0]["payload"]["reason"] == "TARGET"


def test_reversal_requires_independent_hour_then_sweep_and_later_directional_proof():
    for side in ("BUY", "SELL"):
        e = BiasEngine()
        e.set_bias(side, BASE)
        # No pressure imbalance and no narrow-box candidates in the warm-up period.
        rows = [bar(i, up_ticks=20, down_ticks=20) for i in range(74)]
        events = play(e, rows, side)
        assert "WATCH" not in kinds(events, "reversal")
        rows = [bar(74, low=97.7, high=100.4), bar(75, high=101.0, low=99.80, close=100.9, tick_count=112)]
        events = play(e, rows, side)
        assert kinds(events, "reversal") == ["WATCH", "CONFIRMED"]
        f = e.closed_features()
        assert f["support60"] == 99 and f["resistance60"] == 101
        entry = e.on_quote(t(77), 100.95 if side == "BUY" else 99.05)
        assert kinds(entry, "reversal") == ["ENTRY_READY", "PAPER_ENTRY"]
        assert abs(e.s["position"]["risk_points"] - 3.50) < 1e-8


def test_consolidation_holding_extension_and_fakeout_obey_bias():
    for side in ("BUY", "SELL"):
        book = BiasEngine()
        book.set_bias(side, BASE)
        rows = [bar(i, low=99, high=102, close=100) for i in range(20)]
        assert "BOX_FORMED" in kinds(play(book, rows, side), "consolidation")
        rows = [bar(20, high=102.5, close=102.1), bar(21, open=102.1, low=101.5, high=102.7, close=102.4)]
        events = play(book, rows, side)
        assert kinds(events, "consolidation") == ["BREAKOUT", "WATCH", "HOLDING", "CONFIRMED"]
        entry = book.on_quote(t(23), 102.3 if side == "BUY" else 97.7)
        assert "PAPER_ENTRY" in kinds(entry, "consolidation")
        events = play(book, [bar(22, open=102.3, high=107.9, low=102, close=107.5)], side)
        assert "EXTENSION" in kinds(events, "consolidation")
    book = BiasEngine()
    book.set_bias("BUY", BASE)
    rows = [bar(i, low=99, high=102) for i in range(20)]
    rows += [bar(20, high=102.6, close=102.2), bar(21)]
    assert "FAKEOUT" in kinds(play(book, rows, "BUY"))
    assert not book.on_quote(t(23), 102.7)
    book = BiasEngine()
    book.set_bias("SELL", BASE)
    assert "AGAINST_BIAS" in kinds(play(book, rows, "BUY"))
    assert book.s["position"] is None


def test_trade_protection_and_two_failed_closes_exit_on_quote():
    e = open_cont()
    play(e, [bar(16, close=101.4, high=102), bar(17, open=101.4, high=105, close=104.5)], "BUY")
    p = e.s["position"]
    assert p["protect_from_ms"] == t(19) and not p["protected"]
    assert not e.on_quote(t(18), 104.5)
    events = e.on_quote(t(19), p["entry"])
    assert kinds(events) == ["PROTECTED", "EXIT"]
    assert events[-1]["payload"]["trade"]["net"] == -0.5
    e = open_cont()
    rows = [bar(16), bar(17, close=100.8, imbalance=-0.2), bar(18, close=100.75, imbalance=-0.2)]
    events = play(e, rows, "BUY")
    assert "WARNING" in kinds(events)
    assert e.s["position"]["exit_after_ms"] == t(19)
    assert not e.on_quote(t(18) + 10, 100.8)
    assert e.on_quote(t(19), 100.75)[-1]["payload"]["trade"]["reason"] == "FAILED_LEVEL"


def test_quote_sequence_is_indicative_and_gap_resets_windows_and_meter():
    e = BiasEngine()
    e.set_bias("BUY", BASE)
    for i, price in enumerate((100.0, 99.8, 99.65, 100.25)):
        assert not e.on_quote(BASE + i, price)
    meter = e.board()["tick_meter"]
    assert meter["last_absorption_ms"] == BASE + 3 and abs(meter["last_absorption_counter"] - 0.35) < 1e-8
    play(e, cont_bars(), "BUY")
    assert "CANCELLED" in kinds(e.on_quote(t(20), 102.0))
    assert e.board()["warm_bars"] == 0 and e.board()["tick_meter"]["last_absorption_ms"] is None
    assert not e.closed_features()


def test_deadline_and_missed_reference_never_take_late_trade():
    for minutes, quote_index, expected in ((3, 18, "CANCELLED"), (3, 19, "EXPIRED"), (0, 18, "CANCELLED")):
        e = BiasEngine(window_minutes=minutes)
        e.set_bias("BUY", BASE)
        play(e, cont_bars(), "BUY")
        assert kinds(e.on_quote(t(quote_index), 101.5)) == [expected]
        assert e.s["position"] is None
    e = BiasEngine(window_minutes=1)
    e.set_bias("BUY", BASE)
    assert "EXPIRED" in kinds(play(e, cont_bars(), "BUY"))
    assert not e.on_quote(t(17), 101.5)


def test_quoting_with_shared_position_and_protective_sizing():
    book = open_cont()
    trade = book.s["position"]
    # A concurrent, independently confirmed signal cannot open a second position.
    plan = {
        **book.s["slots"]["reversal"],
        "state": "CONFIRMED",
        "watch_ms": t(14),
        "level": 101.0,
        "structural_wick": 100.0,
        "trigger_ms": t(15),
        "reference_ms": t(17),
    }
    book.s["slots"]["reversal"] = plan
    skipped = book.on_quote(t(17) + 100, 101.50)
    assert (
        kinds(skipped) == ["SKIPPED"]
        and skipped[0]["payload"]["reason"] == "Shared paper book already occupied"
    )
    assert book.s["position"]["id"] == trade["id"]
    assert book._eligible_risk({"structural_wick": 102.0}, 100.0, "BUY") is None
    assert book._eligible_risk({"structural_wick": 98.0}, 100.0, "SELL") is None
    assert book._eligible_risk({"structural_wick": 100.0}, 100.0, "BUY") == 1.50
    assert book._eligible_risk({"structural_wick": 96.5}, 100.0, "BUY") == 3.75
    assert book._eligible_risk({"structural_wick": 96.4}, 100.0, "BUY") is None


def test_bias_selection_is_idempotent_persistent_and_waits_for_a_full_new_bar():
    book = BiasEngine()
    for row in cont_bars()[:-2]:
        book.on_bar(row)
    assert len(book.set_bias("BUY", t(14) + 3000)) == 1
    assert book.set_bias("BUY", t(14) + 3100) == []
    assert "WATCH" not in kinds(book.on_bar(cont_bars()[-2]))
    restored = BiasEngine(state=book.snapshot())
    assert restored.s["bias_since_ms"] == t(14) + 3000
    assert "WATCH" in kinds(restored.on_bar(cont_bars()[-1]))
    assert restored.board()["cards"][1]["all_checks"]
    assert "CONFIRMED" not in kinds(restored.on_bar(cont_bars()[-1]))
    try:
        restored.set_bias("both", t(16))
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid direction accepted")


def test_data_arrival_and_session_changes_clear_plans_and_keep_selected_side():
    for issue in ("late", "forming", "historical", "new run", "missing"):
        e = BiasEngine()
        e.set_bias("BUY", BASE)
        play(e, cont_bars()[:-1], "BUY")
        row = cont_bars()[-1]
        if issue == "late":
            row["captured_ms"] = row["ts_ms"] + 2 * MINUTE
        elif issue == "forming":
            row["forming"] = True
        elif issue == "historical":
            row["source"] = "hist"
        elif issue == "new run":
            row["run_id"] = 2
        else:
            row["ts_ms"] += MINUTE
        assert "CANCELLED" in kinds(e.on_bar(row))
        assert e.s["bias"] == "BUY" and e.board()["warm_bars"] <= 1
    e = open_cont()
    next_day = t(17) + 24 * 60 * MINUTE
    events = e.on_quote(next_day, 103)
    assert events[-1]["payload"]["trade"]["reason"] == "SESSION_GAP"
    assert e.s["bias"] == "BUY"
