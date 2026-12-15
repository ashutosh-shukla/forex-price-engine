"""Oracle journal for one atomic paper-strategy decision batch per symbol.

The locked checkpoint row serializes event sequence allocation, the paper ledger
and state replacement. Only committed batches are available to polling clients.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

import oracledb

from app.store.candle_explorer import EVIDENCE, save_minutes

TABLES = ("PE_STRATEGY_STATE", "PE_STRATEGY_EVENTS", "PE_STRATEGY_TRADES", "PE_STRATEGY_MANUAL_FILLS", EVIDENCE)


class CheckpointConflict(RuntimeError):
    """Another writer committed first. Reload the stored engine before continuing."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"), sort_keys=True)


async def _decode(value):
    # LOB locators must be read while the acquisition that returned them is live.
    raw = await value.read() if hasattr(value, "read") else value
    if isinstance(raw, dict):
        return raw  # The Oracle driver can materialize JSON columns directly.
    return json.loads(raw) if raw is not None else None


def _page_size(limit):
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    return int(limit)


class StrategyRepository:
    def __init__(self, db):
        self.db = db
        self._schema_present = False

    async def ready(self) -> bool:
        if not self._schema_present:
            params = {f"t{i}": name for i, name in enumerate(TABLES)}
            names = await self.db.fetchall(
                "SELECT table_name FROM user_tables WHERE table_name IN (" +
                ", ".join(":" + key for key in params) + ")", params,
            )
            self._schema_present = {row["table_name"] for row in names} == set(TABLES)
        return self._schema_present

    async def load(self, symbol: str) -> tuple[int, dict | None]:
        async def query():
            async with self.db.pool.acquire() as conn:
                with conn.cursor() as cur:
                    await cur.execute("SELECT revision, state_json FROM pe_strategy_state WHERE symbol=:sym",
                                      {"sym": symbol})
                    row = await cur.fetchone()
                    return (int(row[0]), await _decode(row[1])) if row else (0, None)
        return await self.db._run(query)

    async def save(self, symbol: str, expected_revision: int, state: dict, events, trades=(), *, minutes=()) -> int:
        """Atomically commit an engine snapshot, emitted events and affected reference trades.

        The same batch can be retried after an uncertain commit. A stale *different*
        batch fails CAS. Pass whole event dicts, including their original check values.
        Optional explicit trade records must also have a corresponding event in the batch.
        """
        events = list(events)
        minutes = list(minutes)
        state_text = _json(state)
        trade_events = [e["payload"]["trade"] for e in events if e.get("payload", {}).get("trade")]
        if any(trade not in trade_events for trade in trades):
            raise ValueError("A paper trade update requires the same snapshot in its journal event")
        if any(e.get("symbol") != symbol or not e.get("id") for e in events):
            raise ValueError("All events need a stable ID and the checkpoint symbol")
        batch = [expected_revision, state_text, events]
        if minutes:
            batch.append(minutes)
        digest = hashlib.sha256(_json(batch).encode()).hexdigest()

        async def commit():
            async with self.db.pool.acquire() as conn:
                with conn.cursor() as cur:
                    if expected_revision == 0:
                        await cur.execute("""BEGIN
                            INSERT INTO pe_strategy_state(symbol) VALUES (:sym);
                            EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;""", {"sym": symbol})
                    await cur.execute("""SELECT revision, last_cursor, commit_hash FROM pe_strategy_state
                                          WHERE symbol=:sym FOR UPDATE""", {"sym": symbol})
                    row = await cur.fetchone()
                    if row and row[0] == expected_revision + 1 and row[2] == digest:
                        return int(row[0])
                    if not row or row[0] != expected_revision:
                        raise CheckpointConflict(f"Stale checkpoint for {symbol} at revision {expected_revision}")
                    last_cursor = int(row[1])
                for event in events:
                    # A deterministic transition may be seen again after feed redelivery.
                    with conn.cursor() as cur:
                        cur.setinputsizes(body=oracledb.DB_TYPE_CLOB)
                        await cur.execute("""INSERT INTO pe_strategy_events
                          (symbol,event_seq,event_id,decision_ms,event_kind,setup_code,side_code,event_json)
                          SELECT :sym,:seq,:eid,:ms,:kind,:setup,:side,:body FROM dual
                           WHERE NOT EXISTS (SELECT 1 FROM pe_strategy_events
                                              WHERE symbol=:sym AND event_id=:eid)""",
                            {"sym": symbol, "seq": last_cursor+1, "eid": event["id"], "ms": event["ts_ms"],
                             "kind": event["kind"], "setup": event.get("setup"), "side": event.get("side"),
                             "body": _json(event)})
                        if not cur.rowcount:
                            continue
                        last_cursor += 1
                    trade = event.get("payload", {}).get("trade")
                    if trade:
                        await self._save_trade(conn, symbol, last_cursor, trade)
                await save_minutes(conn, symbol, minutes)
                with conn.cursor() as cur:
                    cur.setinputsizes(body=oracledb.DB_TYPE_CLOB)
                    await cur.execute("""UPDATE pe_strategy_state SET revision=:rev, last_cursor=:seq,
                                state_json=:body, commit_hash=:digest, updated_at=SYSTIMESTAMP WHERE symbol=:sym""",
                                      {"sym": symbol, "rev": expected_revision+1, "seq": last_cursor,
                                       "body": state_text, "digest": digest})
                await conn.commit()
                return expected_revision + 1
        return await self.db._run(commit)

    @staticmethod
    async def _save_trade(conn, symbol: str, seq: int, trade: dict) -> None:
        if trade.get("symbol", symbol) != symbol:
            raise ValueError("Trade and event symbol differ")
        params = {"sym": symbol, "tid": trade["id"], "seq": seq, "setup": trade["setup"],
                  "ver": trade["version"], "cfg": trade.get("config_id") or trade["version"],
                  "side": trade["side"], "entered": trade["entry_ms"],
                  "exited": trade.get("exit_ms"), "status_": trade["status"], "reason": trade.get("reason"),
                  "window_": trade.get("window_minutes"), "target_": trade.get("target_points"),
                  "risk_": trade.get("risk_points"), "cost_": trade.get("cost_points"),
                  "mode_": trade.get("risk_mode"), "gap_": int(bool(trade.get("data_gap"))),
                  "gross_": trade.get("gross"), "net_": trade.get("net"),
                  "body": _json(trade)}
        # Preserve the first event cursor so pages remain stable when an open trade closes.
        with conn.cursor() as cur:
            cur.setinputsizes(body=oracledb.DB_TYPE_CLOB)
            await cur.execute("""MERGE INTO pe_strategy_trades t
               USING (SELECT :sym AS sym, :tid AS tid FROM dual) s
               ON (t.symbol=s.sym AND t.trade_id=s.tid)
               WHEN MATCHED THEN UPDATE SET t.exit_ms=:exited, t.trade_status=:status_,
                 t.exit_reason=:reason, t.gross_points=:gross_, t.net_points=:net_, t.data_gap=:gap_, t.trade_json=:body
                 WHERE t.trade_status='OPEN'
               WHEN NOT MATCHED THEN INSERT
                 (symbol,trade_id,entry_seq,setup_code,rule_version,config_id,side_code,entry_ms,exit_ms,trade_status,
                  exit_reason,window_minutes,target_points,risk_points,cost_points,risk_mode,data_gap,gross_points,
                  net_points,trade_json)
                 VALUES (s.sym,s.tid,:seq,:setup,:ver,:cfg,:side,:entered,:exited,:status_,:reason,:window_,
                         :target_,:risk_,:cost_,:mode_,:gap_,:gross_,:net_,:body)""", params)

    async def _journal(self, sql, params):
        async def query():
            async with self.db.pool.acquire() as conn:
                with conn.cursor() as cur:
                    await cur.execute(sql, params)
                    return [{**await _decode(body), "cursor": int(seq)} for seq, body in await cur.fetchall()]
        return await self.db._run(query)

    async def events(self, symbol, after=None, limit=100, setup=None):
        limit = _page_size(limit)
        params = {"sym": symbol, "page_limit": limit + 1}
        where = ["symbol=:sym"]
        if setup:
            where.append("setup_code=:setup")
            params["setup"] = setup
        if after is not None:
            where.append("event_seq>:since_seq")
            params["since_seq"] = after
        direction = "DESC" if after is None else "ASC"
        rows = await self._journal(f"""SELECT event_seq,event_json FROM
          (SELECT event_seq,event_json FROM pe_strategy_events WHERE {' AND '.join(where)}
            ORDER BY event_seq {direction}) WHERE ROWNUM<=:page_limit""", params)
        more = after is not None and len(rows) > limit
        rows = rows[:limit]
        if after is None:
            rows.reverse()
        return {"events": rows, "cursor": rows[-1]["cursor"] if rows else (after or 0), "has_more": more}

    async def trades(self, symbol, limit=100, before=None, setup=None):
        limit = _page_size(limit)
        params = {"sym": symbol, "page_limit": limit + 1}
        where = ["symbol=:sym"]
        if setup:
            where.append("setup_code=:setup")
            params["setup"] = setup
        if before is not None:
            where.append("entry_seq<:before_seq")
            params["before_seq"] = before
        rows = await self._journal(f"""SELECT entry_seq,trade_json FROM
          (SELECT entry_seq,trade_json FROM pe_strategy_trades WHERE {' AND '.join(where)}
           ORDER BY entry_seq DESC) WHERE ROWNUM<=:page_limit""", params)
        return {"trades": rows[:limit], "next_before": rows[limit-1]["cursor"] if len(rows)>limit else None}

    async def stats(self, symbol, setup=None):
        params = {"sym": symbol}
        extra = ""
        if setup:
            extra = " AND setup_code=:setup"
            params["setup"] = setup
        risk_group = "CASE WHEN risk_mode='fixed' THEN risk_points END"
        rows = await self.db.fetchall(f"""SELECT rule_version AS version, config_id, setup_code AS setup,side_code AS side,
            target_points,{risk_group} AS risk_points,window_minutes,cost_points,risk_mode,COUNT(*) AS closed,
            SUM(data_gap) AS data_gaps,
            SUM(CASE WHEN exit_reason='TARGET' THEN 1 ELSE 0 END) AS targets,
            SUM(CASE WHEN net_points>0 THEN 1 ELSE 0 END) AS positive,
            SUM(net_points) AS net_points, AVG(net_points) AS mean_net
            FROM pe_strategy_trades WHERE symbol=:sym AND trade_status='CLOSED'{extra}
            GROUP BY rule_version,config_id,setup_code,side_code,target_points,{risk_group},window_minutes,cost_points,risk_mode
            ORDER BY rule_version,config_id,setup_code,side_code,target_points,{risk_group},window_minutes,cost_points,risk_mode""",
            params)
        for r in rows:
            r["target_pct"] = 100 * r["targets"] / r["closed"]
            r["positive_pct"] = 100 * r["positive"] / r["closed"]
        return {"stats": rows}

