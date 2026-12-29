"""Atomic versioned Execution checkpoint, immutable evidence and result projections."""

from __future__ import annotations

import hashlib

import oracledb

from app.execution.rules import SYMBOL, VERSION
from app.store.strategy_repo import CheckpointConflict, _decode, _json

BOOK = SYMBOL + "-" + VERSION
UPSERT = """MERGE INTO pe_exec_records e
USING (SELECT :rid rid FROM dual) d ON (e.record_id=d.rid)
WHEN MATCHED THEN UPDATE SET status_code=:st,side_code=:side_,correct_flag=:ok,
 net_points=:net,payload=:body
WHEN NOT MATCHED THEN INSERT (record_id,book_id,kind,day_ist,item_key,ts_ms,status_code,
 side_code,correct_flag,net_points,payload)
 VALUES(d.rid,:book,:kind,:day_,:ikey,:ms,:st,:side_,:ok,:net,:body)"""


def bindings(r):
    return {
        "rid": r["id"],
        "book": BOOK,
        "kind": r["kind"],
        "day_": r["day"],
        "ikey": r["key"],
        "ms": r["ts_ms"],
        "st": r["status"],
        "side_": r["side"],
        "ok": None if r["correct"] is None else int(r["correct"]),
        "net": r["net"],
        "body": _json(r["detail"]),
    }


class ExecutionRepository:
    def __init__(self, db):
        self.db = db

    async def load(self):
        async def query():
            async with self.db.pool.acquire() as conn:
                with conn.cursor() as cur:
                    await cur.execute("SELECT record_id FROM pe_exec_records WHERE 1=0")
                    await cur.execute(
                        "SELECT revision,payload FROM pe_exec_state WHERE book_id=:book",
                        {"book": BOOK},
                    )
                    row = await cur.fetchone()
                    return (int(row[0]), await _decode(row[1])) if row else (0, None)

        return await self.db._run(query)

    async def save(self, rev, state, records):
        data = _json(state)
        rows = [bindings(r) for r in records]
        ident = hashlib.sha256(_json([rev, data, rows]).encode()).hexdigest()

        async def commit():
            async with self.db.pool.acquire() as conn:
                with conn.cursor() as cur:
                    if rev == 0:
                        await cur.execute(
                            """BEGIN INSERT INTO pe_exec_state(book_id) VALUES(:book);
                            EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;""",
                            {"book": BOOK},
                        )
                    await cur.execute(
                        "SELECT revision,commit_id FROM pe_exec_state WHERE book_id=:book FOR UPDATE",
                        {"book": BOOK},
                    )
                    v = await cur.fetchone()
                    if v and v[0] == rev + 1 and v[1] == ident:
                        return rev + 1
                    if not v or v[0] != rev:
                        raise CheckpointConflict("Execution writer revision changed")
                if rows:
                    with conn.cursor() as cur:
                        cur.setinputsizes(
                            body=oracledb.DB_TYPE_CLOB,
                            ok=oracledb.DB_TYPE_NUMBER,
                            net=oracledb.DB_TYPE_NUMBER,
                            side_=12,
                        )
                        await cur.executemany(UPSERT, rows)
                with conn.cursor() as cur:
                    cur.setinputsizes(body=oracledb.DB_TYPE_CLOB)
                    await cur.execute(
                        """UPDATE pe_exec_state SET revision=:rev,commit_id=:digest,
                         payload=:body,updated_at=SYSTIMESTAMP WHERE book_id=:book""",
                        {"book": BOOK, "rev": rev + 1, "digest": ident, "body": data},
                    )
                await conn.commit()
                return rev + 1

        return await self.db._run(commit)

    async def history(self, kind, day, limit, offset):
        where = "book_id=:book AND kind IN ('strategy','forecast')"
        args = {"book": BOOK}
        if kind != "all":
            where += " AND kind=:k"
            args["k"] = kind
        if day:
            where += " AND day_ist=:dt"
            args["dt"] = day
        group = "CASE WHEN kind='forecast' THEN SUBSTR(item_key,1,INSTR(item_key,'-')-1) ELSE item_key END"

        async def query():
            async with self.db.pool.acquire() as conn:
                with conn.cursor() as cur:
                    await cur.execute(
                        f"""SELECT record_id,ts_ms,day_ist,kind,{group},side_code,status_code,net_points,correct_flag,payload
                        FROM pe_exec_records WHERE {where} ORDER BY ts_ms DESC,record_id DESC
                        OFFSET :skip_ ROWS FETCH NEXT :take_ ROWS ONLY""",
                        dict(**args, skip_=offset, take_=limit + 1),
                    )
                    items = []
                    for r in await cur.fetchall():
                        items.append(
                            {
                                "id": r[0],
                                "ts_ms": r[1],
                                "day": r[2],
                                "kind": r[3],
                                "key": r[4],
                                "side": r[5],
                                "status": r[6],
                                "net": r[7],
                                "correct": bool(r[8]) if r[8] is not None else None,
                                "detail": await _decode(r[9]),
                            }
                        )
                    await cur.execute(
                        f"""SELECT {group},COUNT(correct_flag),SUM(correct_flag),SUM(net_points),
                        SUM(CASE WHEN status_code IN ('SKIP','INTERRUPTED','MISSED','UNSCORED') THEN 1 ELSE 0 END)
                        FROM pe_exec_records WHERE {where} GROUP BY {group} ORDER BY 1""",
                        args,
                    )
                    summary = [
                        {
                            "key": r[0],
                            "n": r[1],
                            "correct": r[2] or 0,
                            "net": r[3],
                            "skipped": r[4],
                        }
                        for r in await cur.fetchall()
                    ]
                    return {
                        "items": items[:limit],
                        "more": len(items) > limit,
                        "summary": summary,
                    }

        return await self.db._run(query)
