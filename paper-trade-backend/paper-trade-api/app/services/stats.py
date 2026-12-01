"""
Aggregate stats — win rate, avg P&L, best/worst trade. Python port of
`src/core/stats.js`. Pure aggregation over `paper_trades`.

Default window: TODAY (UTC). The dashboard's WIN RATE tile renders this
alongside the "Closed (today)" position tab, so they have to agree —
otherwise the user sees "2W/2L of 4" in the tile but only 3 rows in the
table (the discrepancy that surfaced 2026-05-21 because yesterday's
POLICYBZR EOD-squareoff leaked into the lifetime count). Callers can
request all-time stats explicitly via ``scope='all'``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal



async def get_stats(uid: str,
                    scope: Literal["today", "all"] = "today",
                    ) -> dict[str, Any]:
    # Closed-trade outcomes come from the CANONICAL pnl module (2026-07-03)
    # — every book counts (single-leg AND spreads). This tile previously
    # read paper_trades alone, so it said "2W/0L of 2" beside a Closed tab
    # showing 4. Rule of this codebase: trades are never counted or summed
    # outside app/services/pnl.py.
    from app.services import pnl as pnl_svc
    if scope == "today":
        # UTC start-of-day. Exit times are written in UTC, so this matches
        # what the "Closed today" tab shows.
        start = datetime.now(timezone.utc).strftime("%Y-%m-%d 00:00:00")
        pnls = await pnl_svc.closed_pnls(uid, since_utc=start)
    else:
        pnls = await pnl_svc.closed_pnls(uid)
    if not pnls:
        return {"trades": 0, "wins": 0, "losses": 0, "winRate": 0,
                "totalPnl": 0, "avgPnl": 0, "bestPnl": 0, "worstPnl": 0,
                "scope": scope}
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    return {
        "trades": len(pnls), "wins": len(wins), "losses": len(losses),
        "winRate": round((len(wins) / len(pnls)) * 100, 2),
        "totalPnl": round(sum(pnls), 2),
        "avgPnl": round(sum(pnls) / len(pnls), 2),
        "bestPnl": round(max(pnls), 2),
        "worstPnl": round(min(pnls), 2),
        "scope": scope,
    }
