"""/api/trades/{id}/postmortem — the AI trade post-mortem ("explain the loss")."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.dependencies.auth import require_uid
from app.services import trade_postmortem as pm

router = APIRouter(prefix="/api/trades", tags=["postmortem"])


@router.get("/{trade_id}/postmortem")
async def get_postmortem(trade_id: str, uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Setup → what happened → the lesson for one closed trade. Rule-based for
    everyone; a warm AI narrative for Managed-AI subscribers."""
    out = await pm.postmortem(uid, trade_id)
    if out is None:
        raise HTTPException(status_code=404, detail="Trade not found")
    return {"success": True, **out}
