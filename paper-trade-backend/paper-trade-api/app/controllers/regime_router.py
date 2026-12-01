"""/api/regime-router — live regime + the shadow proof (does trading with the
trend beat fighting it?). Shadow-first; enforces nothing. Built 2026-07-20.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import regime_router

router = APIRouter(prefix="/api/regime-router", tags=["regime-router"])


@router.get("")
async def current(uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, **(await regime_router.current())}


@router.get("/report")
async def report(uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, **(await regime_router.report(uid))}
