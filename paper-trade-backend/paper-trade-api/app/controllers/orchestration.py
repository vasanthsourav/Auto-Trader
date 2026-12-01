"""/api/orchestration/* — visibility into the shadow-running orchestration layer.

Read-only. Surfaces what the new multi-agent stack WOULD have done (shadow) and
how that compares to what the real engine actually did — the review surface for
deciding whether to promote it to live.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.orchestration import shadow_log

router = APIRouter(prefix="/api/orchestration", tags=["orchestration"])


@router.get("/shadow")
async def shadow(day: str | None = None, uid: str = Depends(require_uid)) -> dict[str, Any]:
    """The orchestrator's would-place decisions for a day (default today)."""
    return {"success": True, "decisions": await shadow_log.for_day(uid, day)}


@router.get("/shadow/compare")
async def shadow_compare(day: str | None = None,
                         uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Shadow-vs-real: where the orchestrator agreed with / diverged from the
    real engine's actual entries for the day (default today)."""
    return {"success": True, **(await shadow_log.compare(uid, day))}


@router.get("/shadow/scoreboard")
async def shadow_scoreboard(day: str | None = None,
                            uid: str = Depends(require_uid)) -> dict[str, Any]:
    """P&L attribution: what the trades the orchestrator would take vs skip
    actually netted — the selectivity-edge signal for the live-promotion call."""
    return {"success": True, **(await shadow_log.scoreboard(uid, day))}
