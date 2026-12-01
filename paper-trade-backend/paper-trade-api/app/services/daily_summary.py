"""
End-of-day summary generator. Phase-1 produces a structured dict from
the day's `paper_trades`; LLM-driven prose commentary lands in a follow-up.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.database import client as db
from app.repositories import users as users_data
from . import stats as stats_mod

IST = ZoneInfo("Asia/Kolkata")


async def generate_for(uid: str, book: str = "paper") -> dict[str, Any]:
    """Today's closed trades + a rolled-up stat block.

    `book` (2026-07-31) — this read `paper_trades` unconditionally, so the LIVE
    dashboard rendered PRACTICE numbers under the heading "Today's summary",
    directly beneath the real positions: a -Rs 5,525 paper day shown as if it
    were real money, with paper MFO symbols in the exit list. A summary that
    cannot tell you which book it describes is worse than no summary.
    """
    user_id = await users_data.ensure_user(uid)
    today_ist = datetime.now(IST).date().isoformat()
    if (book or "paper").lower() == "live":
        rows = await db.query(
            """SELECT COALESCE(display, sym) AS symbol, side, qty,
                      entry_price, exit_price, pnl, exit_reason,
                      opened_at AS entry_time, closed_at AS exit_time
               FROM live_positions
               WHERE user_id = :u AND status = 'CLOSED'
                 AND DATE(closed_at) = :d
               ORDER BY closed_at""",
            {"u": user_id, "d": today_ist},
        )
    else:
        rows = await db.query(
            """SELECT symbol, side, qty, entry_price, exit_price, pnl,
                      exit_reason, entry_time, exit_time
               FROM paper_trades
               WHERE user_id = :u AND DATE(exit_time) = :d
               ORDER BY exit_time""",
            {"u": user_id, "d": today_ist},
        )
    today = []
    for r in rows:
        today.append({
            "symbol": r["symbol"], "side": r["side"], "qty": int(r["qty"]),
            "entry": float(r["entry_price"]), "exit": float(r["exit_price"]),
            "pnl": float(r["pnl"]), "reason": r.get("exit_reason"),
            "entryTime": (r["entry_time"].isoformat()
                          if hasattr(r.get("entry_time"), "isoformat") else r.get("entry_time")),
            "exitTime": (r["exit_time"].isoformat()
                         if hasattr(r.get("exit_time"), "isoformat") else r.get("exit_time")),
        })
    if (book or "paper").lower() == "live":
        # Roll the stats from THIS book's rows — get_stats() is paper-scoped.
        _pnls = [t["pnl"] for t in today]
        _w = [x for x in _pnls if x > 0]
        _l = [x for x in _pnls if x < 0]
        s = {
            "trades": len(_pnls), "wins": len(_w), "losses": len(_l),
            "winRate": round(100 * len(_w) / len(_pnls), 1) if _pnls else 0.0,
            "totalPnl": round(sum(_pnls), 2),
            "avgPnl": round(sum(_pnls) / len(_pnls), 2) if _pnls else 0.0,
            "bestPnl": round(max(_pnls), 2) if _pnls else 0.0,
            "worstPnl": round(min(_pnls), 2) if _pnls else 0.0,
        }
    else:
        s = await stats_mod.get_stats(uid)
    return {"date": today_ist, "book": (book or "paper").lower(),
            "trades": today, "summary": s}
