"""/api/performance/* — forward-test scorecard: rolling win-rate, expectancy,
profit factor, max drawdown, Sharpe, equity curve, and an honest edge verdict.
Off the canonical net-of-cost P&L.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import require_uid
from app.services import performance

router = APIRouter(prefix="/api/performance", tags=["performance"])


@router.get("/report")
async def report(
    days: int = Query(30, ge=1, le=365),
    book: str = Query("paper", pattern="^(paper|live|all)$"),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Rolling forward-test scorecard over the last `days` days. `book`=paper|live|all
    so the LIVE real-money book gets the same scorecard (parity)."""
    return {"success": True, **(await performance.rolling(uid, days=days, book=book))}


@router.post("/snapshot")
async def snapshot(
    day: str | None = Query(None, description="YYYY-MM-DD; defaults to today"),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Persist a daily perf_daily row (durable forward-test record)."""
    return {"success": True, **(await performance.snapshot_daily(uid, day))}
