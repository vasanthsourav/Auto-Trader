"""Holdings data access — BRD 4.4.2.

Holdings are delivery-based (CNC) long positions. They follow T+1
settlement: the qty bought today lives in ``t1_qty`` until next IST
trading day at 09:00, when it rolls into ``settled_qty``. Total holding
displayed to the user = ``settled_qty + t1_qty``.

This repo is pure data-access — settlement scheduling, average-in math,
and movement-log writes live in the service layer.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.database import client as db


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "user_id": r["user_id"],
        "strategy_id": r.get("strategy_id"),
        "symbol": r["symbol"],
        "token": r.get("token"),
        "exchange": r["exchange"],
        "isin": r.get("isin"),
        "settled_qty": int(r.get("settled_qty") or 0),
        "t1_qty": int(r.get("t1_qty") or 0),
        "total_qty": int(r.get("settled_qty") or 0) + int(r.get("t1_qty") or 0),
        "avg_buy_price": float(r.get("avg_buy_price") or 0),
        "ltp": float(r["ltp"]) if r.get("ltp") is not None else None,
        "invested_value": float(r.get("invested_value") or 0),
        "status": r["status"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


async def list_for_user(user_id: int,
                         include_closed: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM holdings WHERE user_id = :u"
    if not include_closed:
        sql += " AND status = 'OPEN'"
    sql += " ORDER BY symbol"
    rows = await db.query(sql, {"u": user_id})
    return [_row(r) for r in rows]


async def get_open(user_id: int, symbol: str) -> dict[str, Any] | None:
    rows = await db.query(
        """SELECT * FROM holdings
           WHERE user_id = :u AND symbol = :s AND status = 'OPEN'
           LIMIT 1""",
        {"u": user_id, "s": symbol},
    )
    return _row(rows[0]) if rows else None


async def create(*, user_id: int, strategy_id: int | None,
                 symbol: str, token: str | None, exchange: str,
                 qty: int, price: float) -> int:
    """Open a brand-new holding row. ``qty`` lands in ``t1_qty`` since
    CNC delivery hasn't settled yet."""
    now = _now()
    return await db.insert(
        """INSERT INTO holdings
             (user_id, strategy_id, symbol, token, exchange,
              settled_qty, t1_qty, avg_buy_price, invested_value,
              status, created_at, updated_at)
           VALUES (:u, :sid, :sym, :tok, :exc, 0, :q, :p, :iv,
                   'OPEN', :now, :now)""",
        {
            "u": user_id, "sid": strategy_id,
            "sym": symbol, "tok": token, "exc": exchange,
            "q": int(qty), "p": float(price),
            "iv": float(qty) * float(price),
            "now": now,
        },
    )


async def add_qty(holding_id: int, *, qty: int, price: float) -> None:
    """Buy more of an existing holding. Recomputes weighted-avg price
    and adds the new qty to ``t1_qty`` (settles next day)."""
    row = await db.query_one(
        "SELECT * FROM holdings WHERE id = :id", {"id": holding_id})
    if not row:
        raise ValueError(f"holding {holding_id} not found")
    cur_total = int(row["settled_qty"] or 0) + int(row["t1_qty"] or 0)
    new_total = cur_total + qty
    if new_total <= 0:
        return
    new_avg = round(
        (float(row["avg_buy_price"]) * cur_total + price * qty) / new_total, 4)
    new_invested = round(new_avg * new_total, 4)
    await db.execute(
        """UPDATE holdings
             SET t1_qty = t1_qty + :q, avg_buy_price = :p,
                 invested_value = :iv, updated_at = :now
           WHERE id = :id""",
        {"id": holding_id, "q": int(qty), "p": new_avg,
         "iv": new_invested, "now": _now()},
    )


async def reduce_qty(holding_id: int, *, qty: int) -> None:
    """Sell. Removes from ``settled_qty`` first (intraday/delivery rule
    says you can only sell what's settled); throws if not enough.
    Closes the holding when both buckets hit zero."""
    row = await db.query_one(
        "SELECT * FROM holdings WHERE id = :id", {"id": holding_id})
    if not row:
        raise ValueError(f"holding {holding_id} not found")
    settled = int(row["settled_qty"] or 0)
    if qty > settled:
        raise ValueError(
            f"holding {holding_id}: only {settled} qty settled, "
            f"can't sell {qty} (BTST not supported in paper-trade Phase 1)")
    new_settled = settled - qty
    new_total = new_settled + int(row["t1_qty"] or 0)
    new_invested = round(float(row["avg_buy_price"]) * new_total, 4)
    status = "CLOSED" if new_total == 0 else "OPEN"
    await db.execute(
        """UPDATE holdings
             SET settled_qty = :s, invested_value = :iv,
                 status = :st, updated_at = :now
           WHERE id = :id""",
        {"id": holding_id, "s": new_settled, "iv": new_invested,
         "st": status, "now": _now()},
    )


async def settle_all_t1(user_id: int | None = None) -> int:
    """T+1 rollover: move every row's ``t1_qty`` into ``settled_qty``.
    Returns row count touched. Idempotent — running twice is a no-op."""
    sql = ("UPDATE holdings SET settled_qty = settled_qty + t1_qty, "
           "t1_qty = 0, updated_at = :now "
           "WHERE t1_qty > 0 AND status = 'OPEN'")
    params: dict[str, Any] = {"now": _now()}
    if user_id is not None:
        sql += " AND user_id = :u"
        params["u"] = user_id
    return await db.execute(sql, params)


async def update_ltp(holding_id: int, ltp: float) -> None:
    await db.execute(
        "UPDATE holdings SET ltp = :ltp, updated_at = :now WHERE id = :id",
        {"id": holding_id, "ltp": float(ltp), "now": _now()},
    )


# ── Movements (audit trail) ───────────────────────────────────────────


async def write_movement(*, holding_id: int, user_id: int,
                          movement_type: str, qty_delta: int,
                          price: float | None = None,
                          cash_delta: float = 0.0,
                          paper_order_id: int | None = None,
                          reason: str | None = None) -> None:
    await db.execute(
        """INSERT INTO holdings_movements
             (holding_id, user_id, movement_type, qty_delta, price,
              cash_delta, paper_order_id, reason, ts)
           VALUES (:hid, :uid, :mt, :qd, :p, :cd, :poid, :r, :now)""",
        {
            "hid": holding_id, "uid": user_id,
            "mt": movement_type[:32], "qd": int(qty_delta),
            "p": float(price) if price is not None else None,
            "cd": float(cash_delta),
            "poid": paper_order_id,
            "r": reason[:191] if reason else None,
            "now": _now(),
        },
    )


async def list_movements(holding_id: int,
                          limit: int = 100) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT * FROM holdings_movements
           WHERE holding_id = :hid
           ORDER BY ts DESC LIMIT :lim""",
        {"hid": holding_id, "lim": int(limit)},
    )
    return [{
        "id": r["id"],
        "holding_id": r["holding_id"],
        "movement_type": r["movement_type"],
        "qty_delta": int(r["qty_delta"]),
        "price": float(r["price"]) if r.get("price") is not None else None,
        "cash_delta": float(r["cash_delta"]),
        "paper_order_id": r.get("paper_order_id"),
        "reason": r.get("reason"),
        "ts": r["ts"],
    } for r in rows]
