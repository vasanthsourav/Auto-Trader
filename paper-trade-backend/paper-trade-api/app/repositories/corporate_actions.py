"""Corporate-actions data access — BRD 4.4.2.

Manual / chat-app records pending splits, bonuses, dividends here; the
``corp_actions`` service applies them on ex-date via the daily cron.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.database import client as db


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "symbol": r["symbol"],
        "exchange": r["exchange"],
        "action_type": r["action_type"],
        "ex_date": r["ex_date"].isoformat() if hasattr(r["ex_date"], "isoformat") else r["ex_date"],
        "ratio_from": int(r["ratio_from"]) if r.get("ratio_from") is not None else None,
        "ratio_to": int(r["ratio_to"]) if r.get("ratio_to") is not None else None,
        "amount_per_share": float(r["amount_per_share"]) if r.get("amount_per_share") is not None else None,
        "source": r.get("source"),
        "source_ref": r.get("source_ref"),
        "applied": bool(r.get("applied")),
        "applied_at": r.get("applied_at"),
        "applied_holdings": r.get("applied_holdings"),
        "notes": r.get("notes"),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


async def create(*, symbol: str, exchange: str, action_type: str,
                 ex_date: str,
                 ratio_from: int | None = None,
                 ratio_to: int | None = None,
                 amount_per_share: float | None = None,
                 source: str | None = "manual",
                 source_ref: str | None = None,
                 notes: str | None = None) -> int:
    """Record one corporate action. Returns the new row id."""
    now = _now()
    return await db.insert(
        """INSERT INTO corporate_actions
             (symbol, exchange, action_type, ex_date,
              ratio_from, ratio_to, amount_per_share,
              source, source_ref, notes, created_at, updated_at)
           VALUES (:sym, :exc, :at, :exd, :rf, :rt, :amt,
                   :src, :sref, :n, :now, :now)""",
        {
            "sym": symbol, "exc": exchange, "at": action_type,
            "exd": ex_date, "rf": ratio_from, "rt": ratio_to,
            "amt": amount_per_share, "src": source,
            "sref": source_ref, "n": notes, "now": now,
        },
    )


async def list_all(limit: int = 200,
                    only_pending: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM corporate_actions"
    if only_pending:
        sql += " WHERE applied = 0"
    sql += " ORDER BY ex_date DESC, id DESC LIMIT :lim"
    rows = await db.query(sql, {"lim": int(limit)})
    return [_row(r) for r in rows]


async def list_pending_for_date(ex_date: str) -> list[dict[str, Any]]:
    """Rows with ``ex_date <= today AND applied = 0`` — the daily cron
    picks these up. Using ``<=`` instead of ``=`` catches actions whose
    cron missed a day (weekend/outage)."""
    rows = await db.query(
        """SELECT * FROM corporate_actions
            WHERE ex_date <= :d AND applied = 0
            ORDER BY ex_date ASC""",
        {"d": ex_date},
    )
    return [_row(r) for r in rows]


async def mark_applied(action_id: int, holdings_touched: int) -> None:
    await db.execute(
        """UPDATE corporate_actions
             SET applied = 1, applied_at = :now,
                 applied_holdings = :n, updated_at = :now
           WHERE id = :id""",
        {"id": int(action_id), "n": int(holdings_touched), "now": _now()},
    )
