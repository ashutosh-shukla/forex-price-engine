"""Actual fills typed by the operator. These records never submit a broker order."""

from decimal import Decimal

from app.store.strategy_repo import StrategyRepository

ZERO = Decimal(0)
COLUMNS = ("fill_id", "leg", "ts_ms", "price", "quantity", "fee_usd")


class UnknownPaperTrade(Exception):
    pass


class FillConflict(Exception):
    pass


def _dec(value):
    return Decimal(str(value))


def summarize(fills, side):
    """Realized USD for XAU/USD quantities expressed in troy ounces, using average cost."""
    held = basis = unused_fees = realized = ZERO
    entered = exited = entry_value = exit_value = ZERO
    sign = 1 if side == "BUY" else -1
    for f in sorted(fills, key=lambda f: (f["ts_ms"], f["leg"] != "ENTRY", f["fill_id"])):
        qty, price, fee = (_dec(f[k]) for k in ("quantity", "price", "fee_usd"))
        if f["leg"] == "ENTRY":
            held += qty
            entered += qty
            basis += qty * price
            entry_value += qty * price
            unused_fees += fee
        else:
            if qty > held:
                raise FillConflict("Exit quantity exceeds the recorded open ounces at this fill time.")
            ratio = qty / held
            used_basis, used_fee = basis * ratio, unused_fees * ratio
            realized += sign * (price * qty - used_basis) - used_fee - fee
            held -= qty
            basis -= used_basis
            unused_fees -= used_fee
            if not held:
                basis = unused_fees = ZERO
            exited += qty
            exit_value += price * qty
    return {
        "entry_qty": entered,
        "exit_qty": exited,
        "open_qty": held,
        "entry_vwap": entry_value / entered if entered else None,
        "exit_vwap": exit_value / exited if exited else None,
        "realized_net_usd": realized,
    }


async def journal(repo: StrategyRepository, symbol, trade_id, new_fill=None):
    """Serialize writes for one paper trade. Replaying an identical client UUID is idempotent."""

    async def transaction():
        async with repo.db.pool.acquire() as conn:
            with conn.cursor() as cur:
                params = {"sym": symbol, "trade": trade_id}
                lock = " FOR UPDATE" if new_fill else ""
                await cur.execute(
                    "SELECT side_code FROM pe_strategy_trades WHERE symbol=:sym AND trade_id=:trade" + lock,
                    params,
                )
                parent = await cur.fetchone()
                if not parent:
                    raise UnknownPaperTrade()
                await cur.execute(
                    """SELECT fill_id, leg, filled_ms,
                              TO_CHAR(fill_price,'TM9','NLS_NUMERIC_CHARACTERS=''.,'''),
                              TO_CHAR(quantity,'TM9','NLS_NUMERIC_CHARACTERS=''.,'''),
                              TO_CHAR(fee_usd,'TM9','NLS_NUMERIC_CHARACTERS=''.,''')
                       FROM pe_strategy_manual_fills WHERE symbol=:sym AND trade_id=:trade
                       ORDER BY filled_ms,leg,fill_id""",
                    params,
                )
                fills = [dict(zip(COLUMNS, record)) for record in await cur.fetchall()]
                for saved in fills:
                    for name in ("price", "quantity", "fee_usd"):
                        saved[name] = _dec(saved[name])
                if new_fill:
                    previous = next((f for f in fills if f["fill_id"] == new_fill["fill_id"]), None)
                    if previous:
                        if any(
                            _dec(previous[k]) != _dec(new_fill[k]) for k in ("price", "quantity", "fee_usd")
                        ) or any(previous[k] != new_fill[k] for k in ("leg", "ts_ms")):
                            raise FillConflict("That fill ID already belongs to a different execution.")
                    else:
                        fills.append(new_fill)
                totals = summarize(fills, parent[0])
                if new_fill and previous is None:
                    await cur.execute(
                        """INSERT INTO pe_strategy_manual_fills
                        (symbol,trade_id,fill_id,leg,filled_ms,fill_price,quantity,fee_usd)
                        VALUES (:sym,:trade,:fill_id,:leg,:ts_ms,:price,:quantity,:fee_usd)""",
                        {**params, **new_fill},
                    )
                if new_fill:
                    await conn.commit()
                return {
                    "symbol": symbol,
                    "trade_id": trade_id,
                    "fills": sorted(fills, key=lambda f: (f["ts_ms"], f["leg"], f["fill_id"])),
                    "summary": totals,
                }

    return await repo.db._run(transaction)
