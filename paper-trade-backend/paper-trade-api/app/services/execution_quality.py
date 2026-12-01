"""Execution-quality analytics (2026-07-13).

Paper fills at the mark — zero slippage — so a strategy can look great on paper
and bleed on live purely from execution. This measures the real fill environment:
slippage (adverse fill vs requested price), fill rate, and rejections (the live
book had "Unable to process" failures). A degrading fill environment is a signal
to slow down before it eats the edge.
"""

from __future__ import annotations

from statistics import mean
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("exec_quality")


# Exits whose fill is meaningfully compared against the stop that triggered them.
# TARGET_HIT is measured against the target, not the stop; EXTERNAL_CLOSE / EOD /
# manual exits had no stop decision to slip against, so including them would
# report noise as execution cost.
_STOP_EXITS = ("SL_HIT", "TRAIL_SL", "TRAIL_HIT", "BREAKEVEN_HIT")


async def stop_slippage(uid: str, days: int = 30) -> dict[str, Any]:
    """How far the ACTUAL exit landed from the stop that fired it (2026-07-30).

    The order-level measure above needs `fill_price` on live_orders, and 0 of 689
    rows carry one — so it has never produced a number. This one answers the same
    trader question from data we already have: we decided to exit at
    ``stop_price`` and actually got out at ``exit_price``. On 2026-07-30 two
    SENSEX stops filled 21% below their level.

    Reported as a rupee cost, because basis points on a 40-lot option hide the
    thing that matters — the money. Negative `costInr` = filled worse than the
    stop.
    """
    from app.live_sleeve import execute as _ex
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        f"""SELECT sym, display, qty, exchange, entry_price, stop_price,
                   exit_price, exit_reason, pnl, closed_at
            FROM live_positions
            WHERE user_id = :u AND status = 'CLOSED'
              AND closed_at >= (UTC_TIMESTAMP() - INTERVAL :d DAY)
              AND exit_reason IN ({','.join(f"'{r}'" for r in _STOP_EXITS)})
              AND stop_price > 0 AND exit_price > 0
            ORDER BY closed_at DESC""",
        {"u": user_id, "d": int(days)})
    trades: list[dict[str, Any]] = []
    total_cost = 0.0
    for r in rows:
        stop = float(r["stop_price"] or 0)
        exit_px = float(r["exit_price"] or 0)
        if stop <= 0 or exit_px <= 0:
            continue
        units = _ex.units_for(str(r["sym"] or ""), int(r["qty"] or 0), r["exchange"])
        # Long options only fire a stop by falling THROUGH it, so a fill below
        # the stop is adverse. Signed so negative always means "worse than
        # intended", whatever the direction.
        cost = round((exit_px - stop) * units, 2)
        total_cost += cost
        trades.append({
            "sym": r["sym"], "display": r["display"],
            "exitReason": r["exit_reason"],
            "stop": round(stop, 2), "fill": round(exit_px, 2),
            "slipPct": round((exit_px - stop) / stop * 100, 2),
            "costInr": cost, "qty": int(r["qty"] or 0),
            "closedAt": str(r["closed_at"]) if r["closed_at"] else None,
        })
    worst = min(trades, key=lambda t: t["costInr"], default=None)
    slips = [t["slipPct"] for t in trades]
    return {
        "stopExits": len(trades),
        "totalCostInr": round(total_cost, 2),
        "avgSlipPct": round(mean(slips), 2) if slips else None,
        "worstSlipPct": round(min(slips), 2) if slips else None,
        "worstTrade": worst,
        "trades": trades[:20],
        "note": (None if trades else
                 "no stop-triggered exits in this window — nothing to measure"),
    }


async def stats(uid: str, days: int = 30) -> dict[str, Any]:
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT side, price, fill_price, ok, status, reason
           FROM live_orders
           WHERE user_id = :u AND placed_at >= (UTC_TIMESTAMP() - INTERVAL :d DAY)
             AND (strategy IS NULL OR strategy NOT LIKE 'exit:%')""",
        {"u": user_id, "d": int(days)})
    total = len(rows)
    filled, rejected, slips = 0, 0, []
    reject_reasons: dict[str, int] = {}
    priced = 0
    for r in rows:
        ok = bool(r["ok"]); fill = float(r["fill_price"] or 0); px = float(r["price"] or 0)
        if ok:                                   # accepted by the broker = placed
            filled += 1
            if fill > 0 and px > 0:              # slippage needs both prices
                priced += 1
                # adverse slippage: a BUY filling ABOVE, or a SELL BELOW, the
                # requested price is negative execution.
                sign = 1.0 if (r["side"] or "").upper() == "BUY" else -1.0
                slips.append(sign * (fill - px) / px * 10000.0)   # basis points
        else:
            rejected += 1
            key = (r["reason"] or r["status"] or "unknown")[:40]
            reject_reasons[key] = reject_reasons.get(key, 0) + 1
    return {
        "windowDays": days,
        "orders": total,
        "filled": filled,
        "rejected": rejected,
        "fillRatePct": round(100 * filled / total, 1) if total else None,
        "pricedForSlippage": priced,
        "slippageNote": (None if priced else
                         "order-level slippage not yet recorded — the table above measures STOP-vs-FILL on closed positions, which is captured; per-order entry slippage needs fill_price stored at placement (queued)"),
        "avgSlippageBps": round(mean(slips), 1) if slips else None,
        "worstSlippageBps": round(max(slips), 1) if slips else None,
        "bestSlippageBps": round(min(slips), 1) if slips else None,
        "rejectReasons": sorted(
            ({"reason": k, "count": v} for k, v in reject_reasons.items()),
            key=lambda x: -x["count"])[:6],
    }
