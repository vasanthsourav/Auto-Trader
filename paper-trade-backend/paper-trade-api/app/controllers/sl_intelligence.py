"""/api/sl-intelligence/* — smart stop-loss: dwell-confirm (L1), proximity alert
(L2), and confidence-hold shadow measurement (L3). Report proves whether holding
a stop when the agent is confident actually helps, before it ever touches money.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.live_sleeve import sl_intelligence

router = APIRouter(prefix="/api/sl-intelligence", tags=["sl-intelligence"])


@router.get("/report")
async def report(day: str | None = None,
                 uid: str = Depends(require_uid)) -> dict[str, Any]:
    """would-hold vs actual outcome for each shadow-logged stop touch."""
    return {"success": True, **(await sl_intelligence.report(uid, day))}
