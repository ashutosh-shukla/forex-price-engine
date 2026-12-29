"""Replay checks for causal inputs and the opportunity denominator."""

from scripts.replay_bias import _features_before, _label, opportunity_audit
from scripts.replay_strategies import MINUTE
from tests.test_strategy_replay import _fixture


def test_barrier_study_resolves_opening_gaps_before_intraminute_ties():
    base, _tape, _ = _fixture()
    first = {"open": 100, "high": 101, "low": 99, "close": 100}
    for side, gap in (("BUY", 110), ("SELL", 90)):
        hit = {"open": gap, "high": 111, "low": 89, "close": 100}
        tied = dict(hit, open=100)
        assert _label([(base, first), (base + MINUTE, hit)], side) == (
            "TARGET",
            base + MINUTE,
        )
        assert _label([(base, first), (base + MINUTE, tied)], side) == (
            "STOP",
            base + MINUTE,
        )


def test_anchors_require_every_minute_and_features_precede_synthetic_entry():
    base, tape, native = _fixture()
    for i in range(30):
        ts = base + i * MINUTE
        tape[ts] = dict(tape[base])
        native[ts] = dict(native[base], ts_ms=ts, captured_ms=ts + MINUTE + 1)
    checks = _features_before(base + 4 * MINUTE, tape, native)
    assert checks["ts_ms"] == base + 2 * MINUTE
    anchors, _, missing, profile = opportunity_audit(tape, native, [])
    assert len(anchors) == 2 and len(missing) == 24 and len(profile) == 1
    tape[base + 9 * MINUTE]["source"] = "official"
    anchors, _, missing, _ = opportunity_audit(tape, native, [])
    assert not anchors and len(missing) == 25
