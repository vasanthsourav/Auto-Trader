"""/api/reversal-shadow/* — measure (don't enforce) a full-session reversal-entry
confirmation filter. Shadow-only: correlates would-fire vs outcome so we can
prove it removes the immediate-adverse losers before enforcing it live.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import require_uid
from app.services import reversal_shadow

router = APIRouter(prefix="/api/reversal-shadow", tags=["reversal-shadow"])


@router.post("/evaluate")
async def evaluate(
    day: str | None = Query(None, description="YYYY-MM-DD; defaults to today"),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Post-hoc eval (limited: Samco keeps only ~9h of 1-min bars, so older
    entries are ungradeable — use the at-entry capture + /report instead)."""
    return {"success": True, **(await reversal_shadow.evaluate_day(uid, day))}


@router.get("/report")
async def report(
    day: str | None = Query(None, description="YYYY-MM-DD; defaults to today"),
    uid: str = Depends(require_uid),
) -> dict[str, Any]:
    """Score each reversal signal (captured at entry) vs realised outcome —
    win-rate + P&L for would-fire vs would-block, per signal variant."""
    return {"success": True, **(await reversal_shadow.report(uid, day))}
