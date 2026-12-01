"""/api/track-record/* — tamper-evident seal over the closed-trade history.

`record` returns the current chain head; `seal` checkpoints it; `verify`
recomputes the chain over the sealed trades and proves they're unaltered.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import track_seal

router = APIRouter(prefix="/api/track-record", tags=["track-record"])


@router.get("/seal")
async def get_record(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Current verifiable record — chain head + latest checkpoint."""
    return {"success": True, **(await track_seal.record(uid))}


@router.post("/seal")
async def make_seal(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Checkpoint the current chain head."""
    return {"success": True, **(await track_seal.seal(uid))}


@router.get("/verify")
async def verify(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Recompute + verify the record against the latest seal."""
    return {"success": True, **(await track_seal.verify(uid))}
