"""The 90% scoreboard — per-sleeve green-day rate vs the goal. (2026-07-02)

"90% successful profit-booking days" is only meaningful measured per SLEEVE:
a red momentum day masking a green spread-selling day (or vice versa)
corrupts the metric the whole project is chasing. Sleeves:

  momentum    — strategy-2 long options (paper_trades, NFO/BFO)
  commodity   — MCX futures (paper_trades, exchange MCX)
  spreads     — credit spreads (spread_positions)
  combined    — everything (what the account actually feels)

A day is GREEN when its realized P&L > 0. Days with zero closed trades in a
sleeve don't count against that sleeve (no opportunity ≠ a failure).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.database import client as db
from app.repositories import users as users_data

IST = timezone(timedelta(hours=5, minutes=30))


def _sleeve_of_trade(r: dict[str, Any]) -> str:
    if (r.get("exchange") or "").upper() == "MCX":
        return "commodity"
    return "momentum"


async def scoreboard(uid: str, days: int = 20) -> dict[str, Any]:
    """Rolling green-day rate per sleeve over the last ``days`` trading days
    that had any activity, plus today-so-far and streaks."""
    user_id = await users_data.ensure_user(uid)
    cutoff = (datetime.now(IST).date() - timedelta(days=days * 2)).isoformat()

    trade_rows = await db.query(
        """SELECT DATE(exit_time) d, exchange, SUM(pnl) pnl, COUNT(*) n
           FROM paper_trades WHERE user_id = :u AND DATE(exit_time) >= :c
           GROUP BY DATE(exit_time), exchange ORDER BY d""",
        {"u": user_id, "c": cutoff})
    spread_rows = await db.query(
        """SELECT DATE(exit_time) d, SUM(pnl) pnl, COUNT(*) n
           FROM spread_positions WHERE user_id = :u AND status = 'CLOSED'
             AND DATE(exit_time) >= :c
           GROUP BY DATE(exit_time) ORDER BY d""",
        {"u": user_id, "c": cutoff})

    by_day: dict[str, dict[str, float]] = {}
    for r in trade_rows:
        day = r["d"].isoformat() if hasattr(r["d"], "isoformat") else str(r["d"])
        sleeve = _sleeve_of_trade(r)
        by_day.setdefault(day, {})
        by_day[day][sleeve] = by_day[day].get(sleeve, 0.0) + float(r["pnl"] or 0)
    for r in spread_rows:
        day = r["d"].isoformat() if hasattr(r["d"], "isoformat") else str(r["d"])
        by_day.setdefault(day, {})
        by_day[day]["spreads"] = by_day[day].get("spreads", 0.0) + float(r["pnl"] or 0)

    days_sorted = sorted(by_day.keys())[-days:]
    sleeves = ("momentum", "commodity", "spreads", "combined")
    out: dict[str, Any] = {"windowDays": days, "goalPct": 90.0, "sleeves": {}}
    for sleeve in sleeves:
        greens = reds = 0
        streak = 0            # current green streak (from most recent back)
        streak_alive = True
        series: list[dict[str, Any]] = []
        for day in days_sorted:
            vals = by_day[day]
            pnl = (sum(vals.values()) if sleeve == "combined"
                   else vals.get(sleeve))
            if pnl is None:
                continue
            green = pnl > 0
            greens += green
            reds += not green
            series.append({"day": day, "pnl": round(pnl, 0), "green": green})
        for row in reversed(series):
            if row["green"] and streak_alive:
                streak += 1
            else:
                streak_alive = False
        n = greens + reds
        out["sleeves"][sleeve] = {
            "days": n,
            "greenDays": greens,
            "greenRate": round(greens / n * 100, 1) if n else None,
            "onTrack": (greens / n * 100 >= 90.0) if n else None,
            "greenStreak": streak,
            "series": series,
        }

    # Today-so-far: realized + open unrealised, per book.
    today = datetime.now(IST).date().isoformat()
    t = await db.query_one(
        """SELECT COALESCE(SUM(pnl),0) p FROM paper_trades
           WHERE user_id=:u AND DATE(exit_time)=:d""", {"u": user_id, "d": today})
    s = await db.query_one(
        """SELECT COALESCE(SUM(pnl),0) p FROM spread_positions
           WHERE user_id=:u AND status='CLOSED' AND DATE(exit_time)=:d""",
        {"u": user_id, "d": today})
    # Unrealised from the canonical pnl module (2026-07-03) — money is
    # never added up outside app/services/pnl.py.
    from app.services import pnl as pnl_svc
    realized = float(t["p"]) + float(s["p"])
    unreal = await pnl_svc.open_unrealised(uid)
    from app.services import day_profit_lock
    lock_state = await day_profit_lock.get_state(uid)
    out["today"] = {
        "date": today,
        "realized": round(realized, 0),
        "unrealised": round(unreal, 0),
        "total": round(realized + unreal, 0),
        "greenSoFar": (realized + unreal) > 0,
        "profitLock": {k: lock_state[k] for k in
                       ("locked", "target", "total", "headroom", "enabled")},
    }
    return out
