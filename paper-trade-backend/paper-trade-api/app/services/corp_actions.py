"""Corporate-action application — BRD 4.4.2.

Daily 09:00 IST cron iterates pending rows in ``corporate_actions``
(ex_date <= today, applied=0) and applies them to every user holding
that matches by ``symbol``. Idempotent — once a row is ``applied=1``
the cron skips it.

Action math:
  * SPLIT  (ratio_from:ratio_to, e.g. 1:5 meaning 5-for-1 split)
        new_qty = old_qty * ratio_to / ratio_from
        new_avg = old_avg * ratio_from / ratio_to
        invested_value unchanged
  * BONUS  (ratio_from:ratio_to, e.g. 1:2 meaning 1 free for every 2)
        new_qty = old_qty * (ratio_from + ratio_to) / ratio_to
        new_avg = old_avg * ratio_to / (ratio_from + ratio_to)
        invested_value unchanged
  * DIVIDEND (amount_per_share)
        cash credited to corpus: qty * amount_per_share
        qty + avg unchanged

For SPLIT and BONUS, fractional new_qty is rounded DOWN (exchanges
truncate fractional shares; cash-in-lieu is Phase 2). For DIVIDEND, the
holding's t1_qty + settled_qty are both included in the credit math —
matches the real broker convention that record-date holders get the div.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db
from app.repositories import audit as audit_repo
from app.repositories import corporate_actions as corp_repo
from app.repositories import holdings as holdings_repo

log = structlog.get_logger("corp-actions")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def _apply_split_or_bonus(action: dict[str, Any]) -> list[int]:
    """Apply a SPLIT or BONUS to every OPEN holding of ``action['symbol']``.
    Returns the ids of holdings touched."""
    rf = int(action["ratio_from"] or 0)
    rt = int(action["ratio_to"] or 0)
    if rf <= 0 or rt <= 0:
        raise ValueError(
            f"action {action['id']}: ratio_from + ratio_to must be > 0 "
            f"for {action['action_type']}")
    rows = await db.query(
        """SELECT id, user_id, settled_qty, t1_qty, avg_buy_price, invested_value
             FROM holdings WHERE symbol = :s AND status='OPEN'""",
        {"s": action["symbol"]},
    )
    touched: list[int] = []
    for h in rows:
        cur_qty = int(h["settled_qty"] or 0) + int(h["t1_qty"] or 0)
        if cur_qty <= 0:
            continue
        avg = float(h["avg_buy_price"] or 0)
        if action["action_type"] == "SPLIT":
            new_qty = (cur_qty * rt) // rf  # truncate fractional
            new_avg = round(avg * rf / rt, 4) if rt else avg
        else:  # BONUS
            new_qty = (cur_qty * (rf + rt)) // rt
            new_avg = round(avg * rt / (rf + rt), 4) if (rf + rt) else avg
        delta_qty = new_qty - cur_qty
        new_invested = round(new_avg * new_qty, 4)
        # Split-proportionally between settled_qty and t1_qty.
        s_old = int(h["settled_qty"] or 0)
        s_new = (new_qty * s_old) // cur_qty if cur_qty > 0 else 0
        t_new = new_qty - s_new
        await db.execute(
            """UPDATE holdings SET
                 settled_qty = :s, t1_qty = :t,
                 avg_buy_price = :avg, invested_value = :iv,
                 updated_at = :now
               WHERE id = :id""",
            {"id": int(h["id"]), "s": s_new, "t": t_new, "avg": new_avg,
             "iv": new_invested, "now": _now()},
        )
        await holdings_repo.write_movement(
            holding_id=int(h["id"]), user_id=int(h["user_id"]),
            movement_type=action["action_type"].lower(),
            qty_delta=delta_qty, price=new_avg, cash_delta=0.0,
            reason=(f"{action['action_type']} {rf}:{rt} — "
                    f"qty {cur_qty}→{new_qty}, avg ₹{avg:.2f}→₹{new_avg:.2f}"),
        )
        touched.append(int(h["id"]))
    return touched


async def _apply_dividend(action: dict[str, Any]) -> list[int]:
    """Credit ``amount_per_share × qty`` to each holder's corpus."""
    amount = float(action["amount_per_share"] or 0)
    if amount <= 0:
        raise ValueError(
            f"action {action['id']}: amount_per_share must be > 0 for DIVIDEND")
    rows = await db.query(
        """SELECT id, user_id, settled_qty, t1_qty
             FROM holdings WHERE symbol = :s AND status='OPEN'""",
        {"s": action["symbol"]},
    )
    touched: list[int] = []
    for h in rows:
        qty = int(h["settled_qty"] or 0) + int(h["t1_qty"] or 0)
        if qty <= 0:
            continue
        cash = round(qty * amount, 2)
        # Credit cash by bumping corpus_accounts.current_corpus directly —
        # mirrors what realised P&L does on a sell fill.
        uid_row = await db.query_one(
            "SELECT samco_uid FROM users WHERE id = :u", {"u": h["user_id"]})
        if uid_row:
            # corpus_accounts uses ``last_updated`` (not the more common
            # ``updated_at``). Schema verified 2026-05-12.
            await db.execute(
                """UPDATE corpus_accounts
                     SET current_corpus = current_corpus + :c,
                         last_updated = :now
                   WHERE user_id = :u""",
                {"c": cash, "u": h["user_id"], "now": _now()},
            )
        await holdings_repo.write_movement(
            holding_id=int(h["id"]), user_id=int(h["user_id"]),
            movement_type="dividend",
            qty_delta=0, price=amount, cash_delta=cash,
            reason=f"DIVIDEND ₹{amount:.2f}/share × {qty} = ₹{cash:.2f}",
        )
        touched.append(int(h["id"]))
    return touched


async def apply_action(action_id: int) -> dict[str, Any]:
    """Apply one corporate action. Skips if already applied. Returns
    ``{action_id, type, holdings_touched, applied: bool}``."""
    rows = await db.query(
        "SELECT * FROM corporate_actions WHERE id = :id", {"id": int(action_id)})
    if not rows:
        return {"action_id": action_id, "applied": False,
                "reason": "not_found"}
    action = corp_repo._row(rows[0])
    if action["applied"]:
        return {"action_id": action_id, "applied": False,
                "reason": "already_applied"}

    at = action["action_type"].upper()
    if at in ("SPLIT", "BONUS"):
        touched = await _apply_split_or_bonus(action)
    elif at == "DIVIDEND":
        touched = await _apply_dividend(action)
    else:
        return {"action_id": action_id, "applied": False,
                "reason": f"unknown_action_type:{at}"}

    await corp_repo.mark_applied(action_id, len(touched))
    await audit_repo.write(
        action=f"corp_action.{at.lower()}_applied",
        target_type="corporate_action", target_id=action_id,
        details={
            "symbol": action["symbol"], "ex_date": action["ex_date"],
            "ratio_from": action.get("ratio_from"),
            "ratio_to": action.get("ratio_to"),
            "amount_per_share": action.get("amount_per_share"),
            "holdings_touched": len(touched),
        },
    )
    log.info("corp_action_applied", action_id=action_id, type=at,
             symbol=action["symbol"], touched=len(touched))
    return {"action_id": action_id, "applied": True, "type": at,
            "symbol": action["symbol"], "holdings_touched": len(touched)}


async def apply_all_pending() -> dict[str, Any]:
    """Daily cron entry-point. Applies every row whose ``ex_date <= today``
    and ``applied=0``. Returns a summary."""
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pending = await corp_repo.list_pending_for_date(today_iso)
    out: list[dict[str, Any]] = []
    for a in pending:
        try:
            r = await apply_action(a["id"])
            out.append(r)
        except Exception as e:
            log.warning("corp_action_failed", id=a["id"], err=str(e))
            out.append({"action_id": a["id"], "applied": False,
                        "error": str(e)})
    return {"applied": [r for r in out if r.get("applied")],
            "skipped": [r for r in out if not r.get("applied")],
            "total_pending": len(pending)}
