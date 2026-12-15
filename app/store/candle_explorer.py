"""Persist the actual decision-time readings and page the available one-minute history in IST."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone

import oracledb

from app.analysis.columns import CAPTURE
from app.core.metrics import DB_COLUMNS

IST = timezone(timedelta(hours=5, minutes=30))
EVIDENCE = "PE_STRATEGY_CANDLE_EVIDENCE"
ENGINE = "PE_CANDLES_1M"
ANALYSIS = "PE_ANALYSIS"
KEYS = {"symbol", "tf", "ts_ms"}
SOURCES = {
    ENGINE: ("c", [name for name in DB_COLUMNS if name not in KEYS]),
    ANALYSIS: ("a", [name for name in CAPTURE if name not in KEYS]),
    EVIDENCE: ("e", ["evidence_json"]),
}


def _raw_name(name):
    return name[:-3] if name.endswith("_px") else name


def _append_checks(algo, namespace, checks, active=None):
    counts = {}
    for check in checks:
        key = check.get("key")
        if not key:
            continue
        prefix = ".".join(str(p) for p in (namespace, check.get("stage"), key) if p)
        counts[prefix] = counts.get(prefix, 0) + 1
        if counts[prefix] > 1:
            prefix += f".{counts[prefix]}"
        for field in ("label", "value", "operator", "threshold", "unit", "passed"):
            algo[f"{prefix}.{field}"] = check.get(field)
        if active is not None:
            algo[f"{prefix}.active"] = check in active


def minute_evidence(row, board, events=()):
    """A detached, close-time snapshot. Historical queries never rerun current rules."""
    raw = {_raw_name(k): v for k, v in row.items()
           if k not in KEYS and (k in CAPTURE or k in DB_COLUMNS or k in ("open", "high", "low", "close"))}
    algo = dict(board.get("confirmed_features") or board.get("features") or {})
    for key in ("bias", "bias_since_ms", "version", "config_id"):
        if key in board:
            algo[key] = board[key]
    for group in ("box", "tick_meter"):
        for key, value in (board.get(group) or {}).items():
            algo[f"{group}.{key}"] = value
    for card in board.get("cards", []):
        name = card.get("id")
        if not name:
            continue
        for field in ("state", "phase", "side", "level"):
            algo[f"{name}.{field}"] = card.get(field)
        active = card.get("checks", [])
        inventory = card.get("all_checks", active)
        # The active box edge may oppose the selected bias after a failed breakout.
        checks = inventory + [check for check in active if check not in inventory]
        _append_checks(algo, name, checks, active)
    for i, event in enumerate(events, start=1):
        prefix = f"decision.{i}"
        for key in ("kind", "setup", "side", "id"):
            algo[f"{prefix}.{key}"] = event.get(key)
        _append_checks(algo, prefix, event.get("payload", {}).get("checks") or [])
    return {"ts_ms": int(row["ts_ms"]), "raw": raw, "algo": algo}


async def save_minutes(conn, symbol, minutes):
    if not minutes:
        return
    # The transaction already holds the symbol checkpoint lock. Preserve first-seen evidence.
    sql = """INSERT INTO pe_strategy_candle_evidence (symbol,ts_ms,evidence_json)
             SELECT :sym,:ms,:body FROM dual WHERE NOT EXISTS
                (SELECT 1 FROM pe_strategy_candle_evidence WHERE symbol=:sym AND ts_ms=:ms)"""
    with conn.cursor() as cur:
        cur.setinputsizes(body=oracledb.DB_TYPE_CLOB)
        await cur.executemany(sql, [
            {"sym": symbol, "ms": row["ts_ms"],
             "body": json.dumps(row, separators=(",", ":"), allow_nan=False)}
            for row in minutes
        ])


def clock_minute(value, allow_end=False):
    if allow_end and value == "24:00":
        return 1440
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Use HH:MM in IST, for example 12:30.")
    hh, mm = map(int, value.split(":"))
    return 60 * hh + mm


def window_params(start_date: date, end_date: date, start_time: str, end_time: str):
    if start_date > end_date or end_date == date.max:
        raise ValueError("Choose an end date on or after the start date and below 9999-12-31.")
    first = clock_minute(start_time)
    last = clock_minute(end_time, allow_end=True)
    if first == last:
        raise ValueError("Choose two different times. Use 00:00 to 24:00 for a full day.")
    start = datetime.combine(start_date, time(), tzinfo=IST)
    end = datetime.combine(end_date + timedelta(days=1), time(), tzinfo=IST)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    # Datetime subtraction also supports dates before 1970 on Windows.
    return {"lo": int((start - epoch).total_seconds() * 1000),
            "hi": int((end - epoch).total_seconds() * 1000), "first": first, "last": last}


def _history_query(tables, symbol, limit, window, after, recent):
    binds = {"sym": symbol, "count_rows": limit + (0 if recent else 1)}
    filters = ["symbol=:sym"]
    if after is not None:
        binds["after_ms"] = after
        filters.append("ts_ms>:after_ms")
    if window:
        binds.update(lo=window["lo"], hi=window["hi"])
        filters += ["ts_ms>=:lo", "ts_ms<:hi"]
        if (window["first"], window["last"]) != (0, 1440):
            minute = "MOD(FLOOR(ts_ms/60000)+330,1440)"
            op = "AND" if window["first"] < window["last"] else "OR"
            filters.append(f"({minute}>=:first_min {op} {minute}<:last_min)")
            binds.update(first_min=window["first"], last_min=window["last"])
    direction = "DESC" if recent else "ASC"
    branches, columns, joins = [], ["k.ts_ms"], []
    for table, (alias, names) in SOURCES.items():
        if table not in tables:
            continue
        tf = ["tf='1m'"] if table == ANALYSIS else []
        where = " AND ".join(filters + tf)
        # Each indexed branch needs at most one page of keys to build the union.
        branches.append(f"""SELECT ts_ms FROM (SELECT ts_ms FROM {table} WHERE {where}
                            ORDER BY ts_ms {direction}) WHERE ROWNUM<=:count_rows""")
        join = f"LEFT JOIN {table} {alias} ON {alias}.symbol=:sym AND {alias}.ts_ms=k.ts_ms"
        if tf:
            join += f" AND {alias}.tf='1m'"
        joins.append(join)
        columns.append(f"{alias}.ts_ms AS {alias}_ms")
        columns.extend(f"{alias}.{name} AS {alias}_{name}" for name in names)
    keys = " UNION ".join(branches)
    query = f"""WITH chosen AS (
                 SELECT ts_ms FROM (SELECT ts_ms FROM ({keys}) ORDER BY ts_ms {direction})
                 WHERE ROWNUM<=:count_rows)
               SELECT {', '.join(columns)} FROM chosen k {' '.join(joins)}
               ORDER BY k.ts_ms {direction}"""
    return query, binds


async def _assemble(row):
    raw = {}
    for alias, names in (SOURCES[ENGINE], SOURCES[ANALYSIS]):
        if row.get(alias + "_ms") is None:
            continue
        for name in names:
            value = row.get(alias + "_" + name)
            if value is not None or _raw_name(name) not in raw:
                raw[_raw_name(name)] = value
    algo = {}
    source = "native_analysis" if row.get("a_ms") is not None else "engine"
    if row.get("e_ms") is not None:
        from app.store.strategy_repo import _decode

        evidence = await _decode(row["e_evidence_json"])
        raw.update(evidence["raw"])
        algo = evidence["algo"]
        source = "strategy"
    return {"ts_ms": int(row["ts_ms"]), "raw": raw, "algo": algo, "source": source}


async def read_candles(db, symbol, limit=500, window=None, after=None, recent=False):
    names = await db.fetchall("""SELECT table_name FROM user_tables WHERE table_name IN
                                 ('PE_CANDLES_1M','PE_ANALYSIS','PE_STRATEGY_CANDLE_EVIDENCE')""")
    tables = {r["table_name"] for r in names} & set(SOURCES)
    if not tables:
        return {"symbol": symbol, "rows": [], "next_after": None}
    sql, binds = _history_query(tables, symbol, limit, window, after, recent)

    async def query():
        async with db.pool.acquire() as conn:
            with conn.cursor() as cur:
                await cur.execute(sql, binds)
                columns = [d[0].lower() for d in cur.description]
                # CLOB locators must be consumed before releasing this connection.
                records = await cur.fetchall()
                rows = [await _assemble(dict(zip(columns, row))) for row in records[:limit]]
                next_after = rows[-1]["ts_ms"] if len(records) > limit else None
                if recent:
                    rows.reverse()
                return {"symbol": symbol, "rows": rows, "next_after": next_after}
    return await db._run(query)

