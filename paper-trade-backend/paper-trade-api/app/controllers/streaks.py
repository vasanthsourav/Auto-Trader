"""/api/streaks — streaks & goals (habit-formation)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import streaks as streaks_svc

router = APIRouter(prefix="/api", tags=["streaks"])


@router.get("/streaks")
async def get_streaks(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Current + best green-day streak, consistency, and streak goal."""
    return {"success": True, **(await streaks_svc.streaks(uid))}
