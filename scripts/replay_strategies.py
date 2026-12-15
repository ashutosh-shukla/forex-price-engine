"""Replay paired engine_1m / analysis_candles exports through the production paper rules.

    python -m scripts.replay_strategies exports.zip --mode both --split-date 2026-12-02

No database, network or wallet is used. Input can also be an unpacked directory.
Outputs are written only when --trades, --events or --summary is specified.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
from datetime import date
import io
import json
import math
from pathlib import Path
import zipfile

from app.core.timeutil import ist_dt
from app.strategies.engine import StrategyEngine
from app.strategies.rules import FIELDS, PRICE

MINUTE = 60_000
SYMBOL = "XAU_USD"


@contextmanager
def _sources(path):
    if path.is_dir():
        files = sorted(path.rglob("*.csv"))
        yield ((p.name, lambda p=p: p.open(encoding="utf-8-sig", newline="")) for p in files)
    else:
        with zipfile.ZipFile(path) as archive:
            yield ((n, lambda n=n: io.TextIOWrapper(archive.open(n), encoding="utf-8-sig", newline=""))
                   for n in sorted(archive.namelist()) if n.endswith(".csv"))


def _numerical(value):
    if not value:
        return None
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("Non-finite price or metric")
    return x


def load_exports(path):
    """Pair by symbol and UTC minute, rejecting ambiguous overlapping exports."""
    tape, features = {}, {}
    with _sources(Path(path)) as sources:
        for name, opener in sources:
            engine_csv = "engine_1m" in Path(name).name.lower()
            if not engine_csv and "analysis_candles" not in Path(name).name.lower():
                continue
            with opener() as stream:
                for line, raw in enumerate(csv.DictReader(stream), start=2):
                    if raw.get("symbol") != SYMBOL or (not engine_csv and raw.get("tf") != "1m"):
                        continue
                    try:
                        ts = int(raw["ts_ms"])
                        row = {k: _numerical(raw[k]) for k in PRICE}
                        if ts % MINUTE or None in row.values() or min(row.values()) <= 0:
                            raise ValueError("Invalid minute or OHLC")
                        if row["high"] < max(row.values()) or row["low"] > min(row.values()):
                            raise ValueError("Inconsistent OHLC bounds")
                        if engine_csv:
                            row["source"] = raw["source"]
                        else:
                            row.update({k: _numerical(raw[k]) for k in FIELDS})
                            row.update(symbol=SYMBOL, tf="1m", ts_ms=ts, captured_ms=int(raw["captured_ms"]),
                                       run_id=int(raw["run_id"]))
                        dest = tape if engine_csv else features
                        if ts in dest and row != dest[ts]:
                            raise ValueError("Conflicting duplicate candle")
                        dest[ts] = row
                    except (KeyError, TypeError, ValueError) as exc:
                        raise ValueError(f"{name}, line {line}: {exc}") from exc
    if not tape or not features:
        raise ValueError("Need both XAU_USD engine_1m and analysis_candles CSVs for matching dates")
    if not tape.keys() & features.keys():
        raise ValueError("Engine and analysis timestamps do not overlap")
    return tape, features


def _mark_segment(engine, ts, price):
    # The OHLC does not reveal intermediate ticks. Treat intrabar travel as continuous.
    # Opening quotes go directly to the engine so an opening gap can overshoot a stop.
    position = engine.s["position"]
    output = []
    if position is not None:
        sign = 1 if position["side"] == "BUY" else -1
        if sign * (price - position["stop"]) <= 0:
            output.extend(engine.on_quote(ts-1, position["stop"]))
    output.extend(engine.on_quote(ts, price))
    return output


def replay_day(minutes, features, engine, emit):
    """Only the opening midpoint can become an entry. Futures labels/official OHLC are never inputs."""
    arrivals = defaultdict(list)
    for ts, bar in minutes:
        row = features.get(ts)
        if bar["source"] != "live":
            continue
        if row is None or row["run_id"] > ts or row["captured_ms"] >= ts + 2*MINUTE:
            # No usable published feature by the reference open. Reset before accepting a late decision.
            arrivals[ts+2*MINUTE].append((ts+2*MINUTE, None))
        else:
            available = max(ts+MINUTE, row["captured_ms"])
            arrivals[available//MINUTE*MINUTE].append((available, {**row, "captured_ms":available}))
    coverage = Counter()
    previous_live = False

    def publish(item):
        when, row = item
        if row is None:
            emit(engine.interrupt(when, "Missing or late native analysis row"))
        else:
            emit(engine.on_bar(row))
            coverage["published_bars"] += 1

    for ts, bar in minutes:
        notes = sorted(arrivals.pop(ts, []), key=lambda x:x[0])
        if bar["source"] != "live":
            if previous_live:
                emit(engine.interrupt(ts, "Historical engine candle is not live-source"))
            previous_live = False
            coverage["non_live_minutes"] += 1
            continue
        previous_live = True
        coverage["live_minutes"] += 1
        while notes and notes[0][0] <= ts:
            publish(notes.pop(0))
        emit(engine.on_quote(ts, bar["open"]))
        position = engine.s["position"]
        extremes = ("high","low") if position and position["side"]=="SELL" else ("low","high")
        for offset, field in ((20_000,extremes[0]), (40_000,extremes[1]), (59_999,"close")):
            when = ts+offset
            while notes and notes[0][0] <= when:
                publish(notes.pop(0))
            emit(_mark_segment(engine, when, bar[field]))
    # A last completed analysis row can arrive just after the last recorded candle closes.
    end = minutes[-1][0] + MINUTE
    for arrival_bucket in sorted(arrivals):
        if end <= arrival_bucket < end+MINUTE:
            for item in sorted(arrivals[arrival_bucket], key=lambda x:x[0]):
                publish(item)
    return coverage


def replay(tape, features, *, modes, window, target, risk, cost, risk_mode, split_date=None, on_event=None):
    days = defaultdict(list)
    for ts, row in sorted(tape.items()):
        days[ist_dt(ts).date().isoformat()].append((ts,row))
    trades, summaries = [], []
    for mode in modes:
        for day, minutes in days.items():
            engine = StrategyEngine(window_minutes=window, target=target, risk=risk, cost=cost,
                                    refined=mode=="refined", risk_mode=risk_mode)
            day_trades = {}
            def emit(events):
                for event in events:
                    if on_event:
                        on_event(mode,day,event)
                    trade = event.get("payload",{}).get("trade")
                    if trade:
                        day_trades[trade["id"]] = trade
            coverage = replay_day(minutes, features, engine, emit)
            if engine.s["position"]:
                still_open = engine.s["position"]
                day_trades[still_open["id"]] = still_open
            period = ("earlier" if day<split_date else "later") if split_date else "all"
            for trade in day_trades.values():
                trades.append(dict(trade, mode=mode, day=day, period=period,
                                   entry_ist=ist_dt(trade["entry_ms"]).isoformat(),
                                   exit_bar_ist=ist_dt(trade["exit_ms"]//MINUTE*MINUTE).isoformat() if "exit_ms" in trade else ""))
            summaries.append(dict(mode=mode,day=day,period=period,**coverage))
    return trades,summaries


def breakdown(trades, keys):
    buckets = defaultdict(list)
    for row in trades:
        buckets[tuple(row[k] for k in keys)].append(row)
    result = []
    for values, subset in sorted(buckets.items()):
        closed = [r for r in subset if r["status"]=="CLOSED"]
        total = sum(r["net"] for r in closed)
        count = len(closed)
        targets = sum(r["reason"]=="TARGET" for r in closed)
        result.append({**dict(zip(keys,values)), "entries":len(subset), "closed":count, "open":len(subset)-count,
                       "target_hits":targets, "target_pct":round(100*targets/count,2) if count else None,
                       "positive_net":sum(r["net"]>0 for r in closed),
                       "stops":sum(r["reason"]=="STOP" for r in closed), "data_gaps":sum(r["data_gap"] for r in closed),
                       "net_points":round(total,5), "mean_net":round(total/count,5) if count else None})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path)
    parser.add_argument("--mode",choices=["refined","baseline","both"],default="both")
    parser.add_argument("--window",type=int,default=10,help="Entry window in minutes. Zero selects no minute cap.")
    parser.add_argument("--target",type=float,default=8)
    parser.add_argument("--risk",type=float,default=3)
    parser.add_argument("--cost",type=float,default=.5)
    parser.add_argument("--risk-mode",choices=["fixed","structure"],default="fixed")
    parser.add_argument("--split-date",type=date.fromisoformat,help="First date of the later comparison period, IST.")
    parser.add_argument("--summary",type=Path,help="Write JSON totals, periods, dates and per-branch breakdown.")
    parser.add_argument("--trades",type=Path,help="Write the paper trade ledger as CSV.")
    parser.add_argument("--events",type=Path,help="Write full decision journal as JSON Lines (potentially large).")
    args = parser.parse_args(argv)
    outputs = [p.resolve() for p in (args.summary,args.trades,args.events) if p]
    if len(set(outputs)) != len(outputs) or args.input.resolve() in outputs:
        parser.error("Input and output paths must be distinct.")
    if args.input.is_dir() and any(p.is_file() and p.is_relative_to(args.input.resolve())
                                   and ("engine_1m" in p.name.lower() or "analysis_candles" in p.name.lower())
                                   for p in outputs):
        parser.error("An output path points to a source candle file.")
    if not 0 <= args.window <= 1440:
        parser.error("Window must be 0 to 1440 minutes.")
    modes = ("baseline","refined") if args.mode=="both" else (args.mode,)
    tape,features = load_exports(args.input)
    with (args.events.open("w",encoding="utf-8") if args.events else nullcontext()) as stream:
        def record(mode,day,event):
            stream.write(json.dumps({"mode":mode,"day":day,**event}, separators=(",",":"))+"\n")
        trades,coverage = replay(tape,features,modes=modes,window=args.window,target=args.target,risk=args.risk,
                                 cost=args.cost,risk_mode=args.risk_mode,
                                 split_date=args.split_date.isoformat() if args.split_date else None,
                                 on_event=record if stream else None)
    summary = {"engine_minutes":len(tape),"analysis_minutes":len(features),"coverage":coverage,
               "settings":{"symbol":SYMBOL,"window":args.window,"target":args.target,"risk":args.risk,
                           "risk_mode":args.risk_mode,"cost":args.cost},
               "assumptions":"Midpoint OHLC, open then adverse extreme first for an open trade, continuous intrabar crossings, then close. Quote seconds are synthetic. Missing live data interrupts watches. Last incomplete positions remain open.",
               "periods":breakdown(trades,["mode","period"]),
               "days":breakdown(trades,["mode","day"]),"branches":breakdown(trades,["mode","period","setup"])}
    print(json.dumps({k:summary[k] for k in ("engine_minutes","analysis_minutes","settings","periods")},indent=2))
    if args.summary:
        args.summary.write_text(json.dumps(summary,indent=2),encoding="utf-8")
    if args.trades:
        fields = "mode day period setup side entry_ist entry exit_bar_ist exit status reason gross net id entry_ms exit_ms target_points risk_points cost_points data_gap".split()
        with args.trades.open("w",encoding="utf-8-sig",newline="") as out:
            w=csv.DictWriter(out,fields,extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)


if __name__ == "__main__":
    main()

