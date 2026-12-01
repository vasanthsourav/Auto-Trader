"""/api/digest — the end-of-day digest (P&L, lessons, edge, watchlist)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import digest as digest_svc

router = APIRouter(prefix="/api/digest", tags=["digest"])


@router.get("")
async def get_digest(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Today's digest (data + text), without sending it."""
    return {"success": True, **(await digest_svc.build(uid))}


@router.post("/send")
async def send_digest(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Build and push the digest now (Telegram if configured)."""
    return {"success": True, **(await digest_svc.send(uid))}
