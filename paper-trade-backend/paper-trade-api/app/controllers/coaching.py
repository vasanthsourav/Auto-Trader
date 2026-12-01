"""/api/coaching — the AI weekly coaching report."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import coaching as coaching_svc

router = APIRouter(prefix="/api/coaching", tags=["coaching"])


@router.get("/weekly")
async def weekly(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Your personal weekly practice coach — strengths + what to practise.
    Rule-based for everyone; a warm AI narrative for Managed-AI subscribers."""
    return {"success": True, **(await coaching_svc.weekly_report(uid))}
