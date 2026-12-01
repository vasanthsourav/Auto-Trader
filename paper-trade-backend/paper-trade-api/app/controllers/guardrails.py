"""/api/guardrails/* — guardrail health + effective config. Makes every cap/lock's
REAL state observable so a silent no-op (mis-wired cap, lowered floor, mis-tagged
MCX, unenforced lesson, analyst grading fiction) is caught, not discovered after a
loss.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import guardrails

router = APIRouter(prefix="/api/guardrails", tags=["guardrails"])


@router.get("/health")
async def health(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Full guardrail health report (per-user checks included)."""
    return {"success": True, **(await guardrails.health_report(uid))}
