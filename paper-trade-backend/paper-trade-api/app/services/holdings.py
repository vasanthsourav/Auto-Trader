"""Holdings service — BRD 4.4.2.

Lifecycle:
  Buy CNC equity → ``holdings.t1_qty`` increments
  Next IST 09:00 → scheduler runs ``settle_t1_all_users()`` →
                    t1_qty rolls into settled_qty
  Sell CNC      → reduce ``settled_qty`` (BTST disallowed in Phase 1)
  Corporate action (split/bonus/dividend) — Phase 2

This module owns the average-in math + movement-log entries so callers
(equity_broker, manual trade controller) don't have to repeat them.
"""

from __future__ import annotations

from typing import Any

import structlog

from app.repositories import audit as audit_repo
from app.repositories import holdings as holdings_repo
from app.repositories import users as users_data

log = structlog.get_logger("holdings")


async def list_for(uid: str,
                   include_closed: bool = False) -> list[dict[str, Any]]:
    """List the user's holdings with live LTP + computed P&L. Frontend-
    friendly aliases (``qty`` / ``avg_price``) are added alongside the
    raw schema columns so existing snake_case consumers keep working.

    LTP fetch is best-effort: any failure leaves the cached ``ltp`` from
    the row in place (or null) — the row still renders, P&L just stays
    null on the bad symbol."""
    from app.services import samco3
    from app.services.user_context import using_uid

    user_id = await users_data.ensure_user(uid)
    rows = await holdings_repo.list_for_user(user_id, include_closed)

    # Batch-fetch LTPs for OPEN rows.
    open_syms = [r["symbol"] for r in rows if r.get("status") == "OPEN"]
    ltps: dict[str, float] = {}
    if open_syms:
        try:
            with using_uid(uid):
                quotes = await samco3.multi_quote(open_syms)
            for q in quotes:
                sym = q.get("symbol")
                ltp = float(q.get("ltp") or 0)
                if sym and ltp > 0:
                    ltps[sym] = ltp
        except Exception as e:  # noqa: BLE001
            log.warning("holdings_ltp_refresh_failed", err=str(e))

    enriched: list[dict[str, Any]] = []
    for r in rows:
        out = dict(r)
        qty = int(r.get("total_qty") or
                   (int(r.get("settled_qty") or 0) + int(r.get("t1_qty") or 0)))
        avg = float(r.get("avg_buy_price") or 0)
        invested = float(r.get("invested_value") or qty * avg)
        live_ltp = ltps.get(r["symbol"])
        ltp = live_ltp if live_ltp else (float(r["ltp"]) if r.get("ltp") else None)
        curr_value = ltp * qty if ltp and qty else None
        pnl = (ltp - avg) * qty if ltp and avg and qty else None
        pnl_pct = (pnl / invested * 100) if pnl is not None and invested > 0 else None
        out.update({
            "qty": qty,
            "avg_price": round(avg, 4),
            "ltp": round(ltp, 4) if ltp else None,
            "curr_value": round(curr_value, 2) if curr_value is not None else None,
            "invested": round(invested, 2),
            "pnl": round(pnl, 2) if pnl is not None else None,
            "pnl_pct": round(pnl_pct, 2) if pnl_pct is not None else None,
            # holdings are always CNC equity (MIS / NRML go to paper_positions).
            "product": "CNC",
        })
        enriched.append(out)
    return enriched


async def add_buy(*, uid: str, strategy_id: int | None,
                   symbol: str, token: str | None, exchange: str,
                   qty: int, price: float,
                   paper_order_id: int | None = None) -> dict[str, Any]:
    """Apply a CNC buy fill to the user's holdings. Creates a new row
    if none exists for ``symbol``; otherwise averages into the existing
    one and adds the qty to ``t1_qty``."""
    user_id = await users_data.ensure_user(uid)
    existing = await holdings_repo.get_open(user_id, symbol)
    if existing:
        await holdings_repo.add_qty(existing["id"], qty=qty, price=price)
        holding_id = existing["id"]
    else:
        holding_id = await holdings_repo.create(
            user_id=user_id, strategy_id=strategy_id,
            symbol=symbol, token=token, exchange=exchange,
            qty=qty, price=price,
        )
    await holdings_repo.write_movement(
        holding_id=holding_id, user_id=user_id, movement_type="buy",
        qty_delta=qty, price=price, cash_delta=-(qty * price),
        paper_order_id=paper_order_id, reason="CNC buy fill",
    )
    log.info("holding_buy", uid=uid, symbol=symbol, qty=qty, price=price,
              holding_id=holding_id, strategy_id=strategy_id)
    h = await _get_by_id(holding_id)
    return h


async def reduce_for_sell(*, uid: str, symbol: str, qty: int,
                            price: float,
                            paper_order_id: int | None = None) -> dict[str, Any]:
    """Apply a CNC sell fill. Reduces ``settled_qty`` (T1 qty is locked
    until settled), throws if insufficient."""
    user_id = await users_data.ensure_user(uid)
    existing = await holdings_repo.get_open(user_id, symbol)
    if not existing:
        raise ValueError(f"no open holding for {symbol}")
    avg = float(existing["avg_buy_price"])
    realised = (price - avg) * qty
    await holdings_repo.reduce_qty(existing["id"], qty=qty)
    await holdings_repo.write_movement(
        holding_id=existing["id"], user_id=user_id, movement_type="sell",
        qty_delta=-qty, price=price, cash_delta=qty * price,
        paper_order_id=paper_order_id,
        reason=f"CNC sell · realised ₹{realised:+.2f}",
    )
    log.info("holding_sell", uid=uid, symbol=symbol, qty=qty, price=price,
              realised=realised, holding_id=existing["id"])
    return await _get_by_id(existing["id"])


async def settle_t1(uid: str) -> int:
    """Per-user T+1 rollover. Called by scheduler at IST 09:00 + on demand."""
    user_id = await users_data.ensure_user(uid)
    n = await holdings_repo.settle_all_t1(user_id)
    if n:
        await audit_repo.write(
            action="holdings.t1_settled", user_id=user_id,
            target_type="holdings", target_id=None,
            details={"rows_settled": n},
        )
        log.info("t1_settled", uid=uid, rows=n)
    return n


async def settle_t1_all_users() -> dict[str, int]:
    """System-wide settlement — used by the scheduler cron. Returns
    per-uid counts."""
    out: dict[str, int] = {}
    for uid in await users_data.list_users():
        try:
            n = await settle_t1(uid)
            if n: out[uid] = n
        except Exception as e:
            log.warning("t1_settle_failed", uid=uid, err=str(e))
    return out


async def _get_by_id(holding_id: int) -> dict[str, Any]:
    """Internal — fetch + project a single holding row."""
    from app.database import client as db
    rows = await db.query("SELECT * FROM holdings WHERE id = :id",
                            {"id": holding_id})
    return holdings_repo._row(rows[0]) if rows else {}
