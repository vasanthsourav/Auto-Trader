"""/api/profile — GET + POST. Onboarding + per-user trading parameters."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_uid
from app.exceptions import ValidationError
from app.repositories import users as users_data

router = APIRouter(prefix="/api", tags=["profile"])


@router.get("/profile")
async def get_profile(uid: str = Depends(require_uid)) -> dict[str, Any]:
    profile = await users_data.get_profile(uid)
    if not profile:
        return {"success": True, "onboarded": False, "profile": None}
    return {"success": True, "onboarded": True, "profile": profile}


@router.post("/profile")
async def save_profile(payload: dict = Body(...),
                       uid: str = Depends(require_uid)) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        raise ValidationError("profile body required")
    # Starting corpus must be below the target — otherwise the goal has no room
    # to grow and the progress math divides by ~0 (2026-07-21).
    try:
        _start = float(payload.get("startCorpus") or 0)
        _target = float(payload.get("targetCorpus") or 0)
    except (TypeError, ValueError):
        _start = _target = 0.0
    if _start and _target and _target <= _start:
        raise ValidationError(
            f"Target corpus (₹{_target:,.0f}) must be greater than the starting "
            f"corpus (₹{_start:,.0f}).")
    saved = await users_data.save_profile(uid, payload)
    return {"success": True, "profile": saved}
