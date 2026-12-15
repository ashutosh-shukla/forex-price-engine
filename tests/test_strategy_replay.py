"""End-to-end replay of a synthetic minute path with an actionable jump."""
import csv
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import tempfile
import zipfile

from scripts.replay_strategies import MINUTE, SYMBOL, load_exports, replay


def _fixture(side=1):
    base = int(datetime(2026,12,2,10,tzinfo=timezone(timedelta(hours=5,minutes=30))).timestamp()*1000)
    tape, analysis = {}, {}
    for i in range(9):
        ts = base+i*MINUTE
        op = 100 if i<6 else 100+side
        close = op if i<5 else 100+side
        row = dict(open=op, high=max(op,close)+.6, low=min(op,close)-.6, close=close)
        if i==7:
            row.update(high=op+11,low=op-11)  # the held side's initial stop and target are both in range
        tape[ts] = {**row,"source":"live"}
        analysis[ts] = dict(row,symbol=SYMBOL,tf="1m",ts_ms=ts,captured_ms=ts+MINUTE+250,run_id=base-1,
                            rv_pct=.05,move_up=2,move_down=2,up_ticks=10,down_ticks=10,max_run_up=3,
                            max_run_down=3,max_jump=.6*side if i==4 else .1,momentum=side,momentum_accel=0,
                            imbalance=0,move_imbalance=.2*side)
    return base,tape,analysis


def _run(tape,features):
    return replay(tape,features,modes=("baseline","refined"),window=10,target=8,risk=3,cost=.5,risk_mode="fixed")


def test_replay_reference_open_and_both_barriers_for_buy_and_sell():
    for sign in (1,-1):
        base,tape,analysis = _fixture(sign)
        rows,coverage = _run(tape,analysis)
        assert len(rows)==2
        for r in rows:
            assert r["entry_ms"]==base+7*MINUTE and r["entry"]==100+sign
            assert r["setup"]=="B" and r["side"]==("BUY" if sign==1 else "SELL")
            assert r["reason"]=="STOP" and round(r["net"],6)==-3.5
        assert len(coverage)==2
        # Missing or tardy native input cannot generate an entry at the original reference price.
        analysis[base+5*MINUTE]["captured_ms"]=base+7*MINUTE+100
        later,_ = _run(tape,analysis)
        assert not any(r["entry_ms"]==base+7*MINUTE for r in later)


def test_export_archive_joins_native_and_engine_without_future_labels():
    base,tape,analysis = _fixture()
    def text(rows):
        stream=io.StringIO()
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        return stream.getvalue()
    engine = [dict(row,symbol=SYMBOL,ts_ms=ts) for ts,row in tape.items()]
    native = [dict(row,actual_direction="LOOKAHEAD_MUST_BE_IGNORED") for row in analysis.values()]
    with tempfile.TemporaryDirectory() as temp:
        archive=Path(temp)/"record.zip"
        with zipfile.ZipFile(archive,"w") as z:
            z.writestr("exports/session_engine_1m_candles.csv",text(engine))
            z.writestr("exports/session_analysis_candles.csv",text(native))
        out,features=load_exports(archive)
        assert out==tape and features[base]["captured_ms"]==analysis[base]["captured_ms"]
        assert not any("actual_direction" in r for r in features.values())
        assert len(_run(out,features)[0])==2


def test_unlimited_entry_window_can_take_a_confirmation_after_ten_minutes():
    base,tape,analysis = _fixture()
    for i in range(5,21):
        ts=base+i*MINUTE
        open_price=100 if i<=17 else 101
        close=100 if i<17 else 101
        prices=dict(open=open_price,high=max(open_price,close)+.6,low=min(open_price,close)-.6,close=close)
        tape[ts]=dict(prices,source="live")
        analysis[ts]=dict(analysis[base],**prices,ts_ms=ts,captured_ms=ts+MINUTE+250,max_jump=.1)
    def replay_window(minutes):
        rows,_=replay(tape,analysis,modes=("baseline",),window=minutes,target=8,risk=3,cost=.5,risk_mode="fixed")
        return [r["entry_ms"] for r in rows if r["setup"]=="B"]
    assert base+19*MINUTE in replay_window(0)
    assert replay_window(10)==[]

