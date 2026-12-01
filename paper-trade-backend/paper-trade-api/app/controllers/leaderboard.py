"""/api/leaderboard — the discipline leaderboard (risk control, not returns)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import leaderboard as lb

router = APIRouter(prefix="/api", tags=["leaderboard"])


@router.get("/leaderboard")
async def get_leaderboard(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Traders ranked by discipline score — risk control + consistency + edge.
    Others anonymised; the caller is marked and always included if they qualify."""
    return {"success": True, **(await lb.leaderboard(uid))}
