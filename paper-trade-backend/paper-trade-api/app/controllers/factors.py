"""/api/factors/* — Alpha Zoo daily cross-sectional factor scores (shadow-only).

Read surface over ``daily_factor_scores`` plus a manual compute trigger. This
layer never places, sizes, or gates a real trade — it exists so the
Analyst/Learner (and you) can inspect factor exposure per symbol per day and
test whether any alpha adds edge before it is ever wired into entries.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.alpha_zoo.registry import get_default_registry
from app.dependencies.auth import require_uid
from app.services import factor_edge, factor_engine

router = APIRouter(prefix="/api/factors", tags=["factors"])


@router.get("/health")
async def health(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Registry load status + how many alphas are India-tagged."""
    reg = get_default_registry()
    h = reg.health()
    return {
        "success": True,
        "loaded": h["loaded"],
        "failed": h["failed"],
        "india_tagged": len(reg.list(universe="equity_in")),
        "errors": h["errors"][:10],
    }


@router.get("/scores")
async def scores_for_day(
    day: str = Query(..., description="Trading day YYYY-MM-DD"),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """All symbols' factor percentiles for one day (scores parsed from JSON)."""
    rows = await factor_engine.scores_for_day(day)
    return {
        "success": True,
        "day": day,
        "count": len(rows),
        "symbols": [
            {"symbol": r["symbol"], "n_factors": r["n_factors"],
             "scores": json.loads(r["scores_json"])}
            for r in rows
        ],
    }


@router.get("/scores/{symbol}")
async def scores_for_symbol(
    symbol: str,
    limit: int = Query(5, ge=1, le=60),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Most recent daily factor rows for one symbol."""
    rows = await factor_engine.latest_scores(symbol, limit=limit)
    return {
        "success": True,
        "symbol": symbol.upper(),
        "days": [
            {"day": str(r["day"]), "n_factors": r["n_factors"],
             "scores": json.loads(r["scores_json"])}
            for r in rows
        ],
    }


@router.get("/edge")
async def edge(
    days: int = Query(180, ge=7, le=1000),
    min_n: int = Query(8, ge=2, le=500),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Which factors predicted our trade outcomes? Correlates each factor's
    pre-entry percentile against closed-trade win/pnl (lookahead-safe). Grows
    as daily scores accumulate against future trades."""
    return await factor_edge.attribute(days=days, min_n=min_n)


@router.post("/run")
async def run_now(
    lookback_days: int = Query(320, ge=90, le=1000),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Manually trigger a full-universe compute+persist (heavy: yfinance backfill).

    Shadow-only; useful for the first run and ad-hoc refresh. Returns the run
    summary (day, symbols, computed/skipped/errored, rows)."""
    return await factor_engine.compute_and_store(lookback_days=lookback_days)
