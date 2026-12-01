"""/api/referral — invite a friend, both get Managed AI."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_uid
from app.services import referral

router = APIRouter(prefix="/api/referral", tags=["referral"])


@router.get("")
async def my_referral(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Your referral code, link, and how many friends you've brought."""
    return {"success": True, **(await referral.stats(uid))}


@router.post("/claim")
async def claim(payload: dict = Body(...), uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Claim a referral code (the new user calls this once). Rewards both."""
    res = await referral.claim(uid, str(payload.get("code") or ""))
    return {"success": res.get("ok", False), **res}
