"""/api/stats — aggregate win-rate + P&L + journal."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import require_profile
from app.services import stats as stats_mod
from app.services import daily_summary
from app.services import track_record as track_record_mod

router = APIRouter(prefix="/api", tags=["stats"])


@router.get("/track-record")
async def get_track_record(
    book: str = Query("paper", pattern="^(paper|live|all)$"),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """Verifiable, honest performance record — auditable against the trade list.
    `book`=paper|live|all so the LIVE real-money history gets the same record."""
    return {"success": True, **(await track_record_mod.build(uid, book=book))}


@router.get("/stats")
async def get_stats(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **(await stats_mod.get_stats(uid))}


@router.get("/daily-summary")
async def daily_summary_route(book: str = "paper",
                              uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Today's closed trades for the selected book. `book=live` reads the real
    account; anything else reads the practice book. Defaults to paper so
    existing callers are unchanged."""
    _b = "live" if (book or "").lower() == "live" else "paper"
    return {"success": True, **(await daily_summary.generate_for(uid, book=_b))}


@router.get("/generator-performance")
async def generator_performance(
    days: int = Query(90, ge=1, le=365),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """P&L and conviction calibration PER SIGNAL GENERATOR (2026-08-03).

    Every generator pools into one strategy_id, so a losing generator hides
    inside a winning strategy — index-trend lost ₹49,510 unnoticed inside
    "Agentic Bounce + News". `paper_trades.generator` / `.conviction_pct` (added
    2026-08-03) make the split visible.

    Also returns a conviction CALIBRATION curve: win rate bucketed by claimed
    conviction. If the high bucket does not beat the low bucket, that generator's
    conviction number is noise — which is exactly the check that would have
    caught the index-trend bug months earlier, and was impossible before because
    conviction was never persisted on a trade.

    Rows only exist for trades opened after 2026-08-03; older trades report under
    `generator = null` and CANNOT be backfilled (the signal was never stored).
    """
    from app.database import client as db
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT COALESCE(generator, '(pre-attribution)') AS generator,
                  COUNT(*)                                  AS trades,
                  SUM(pnl > 0)                              AS wins,
                  ROUND(SUM(pnl), 2)                        AS pnl,
                  ROUND(AVG(pnl), 2)                        AS avg_pnl,
                  ROUND(AVG(conviction_pct), 2)             AS avg_conviction
             FROM paper_trades
            WHERE user_id = :u
              AND entry_time >= DATE_SUB(CURDATE(), INTERVAL :d DAY)
              AND trade_key NOT LIKE '%\\_P%'
            GROUP BY COALESCE(generator, '(pre-attribution)')
            ORDER BY pnl""",
        {"u": user_id, "d": int(days)})
    calib = await db.query(
        """SELECT COALESCE(generator, '(pre-attribution)') AS generator,
                  CASE WHEN conviction_pct < 60 THEN 'a <60'
                       WHEN conviction_pct < 75 THEN 'b 60-75'
                       WHEN conviction_pct < 90 THEN 'c 75-90'
                       ELSE 'd 90+' END                     AS bucket,
                  COUNT(*)                                  AS trades,
                  SUM(pnl > 0)                              AS wins,
                  ROUND(SUM(pnl), 2)                        AS pnl
             FROM paper_trades
            WHERE user_id = :u AND conviction_pct IS NOT NULL
              AND entry_time >= DATE_SUB(CURDATE(), INTERVAL :d DAY)
              AND trade_key NOT LIKE '%\\_P%'
            GROUP BY generator, bucket ORDER BY generator, bucket""",
        {"u": user_id, "d": int(days)})

    def _pct(w: Any, n: Any) -> float | None:
        return round(100.0 * float(w or 0) / float(n), 1) if n else None

    gens = [{
        "generator": r["generator"], "trades": int(r["trades"]),
        "wins": int(r["wins"] or 0), "winPct": _pct(r["wins"], r["trades"]),
        "pnl": float(r["pnl"] or 0), "avgPnl": float(r["avg_pnl"] or 0),
        "avgConviction": float(r["avg_conviction"]) if r["avg_conviction"] is not None else None,
    } for r in rows]
    return {
        "success": True, "days": int(days), "generators": gens,
        "calibration": [{
            "generator": r["generator"], "bucket": r["bucket"],
            "trades": int(r["trades"]), "wins": int(r["wins"] or 0),
            "winPct": _pct(r["wins"], r["trades"]), "pnl": float(r["pnl"] or 0),
        } for r in calib],
        # Attribution started 2026-08-03; anything older has generator = NULL.
        "attributedTrades": sum(g["trades"] for g in gens
                                if g["generator"] != "(pre-attribution)"),
    }
