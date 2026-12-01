"""/api/segment-prefs — per-segment SL/target/lot preferences (MCX / index option
/ stock option). Drives BOTH paper and live entry sizing + exits.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_uid
from app.services import segment_prefs

router = APIRouter(prefix="/api/segment-prefs", tags=["segment-prefs"])


@router.get("")
async def get_prefs(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Effective SL%/target%/lots for each of the three segments."""
    return {"success": True, **(await segment_prefs.get_all(uid))}


@router.post("")
async def save_prefs(payload: dict[str, Any] = Body(...),
                     uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Save one segment's prefs. Body: {segment, slPct?, targetPct?, lots?,
    trailActivatePct?, trailBufferPct?, trailFloorPct?}."""
    return {"success": True, **(await segment_prefs.save(
        uid, str(payload.get("segment", "")),
        sl_pct=payload.get("slPct"), target_pct=payload.get("targetPct"),
        lots=payload.get("lots"),
        trail_activate_pct=payload.get("trailActivatePct"),
        trail_buffer_pct=payload.get("trailBufferPct"),
        trail_floor_pct=payload.get("trailFloorPct")))}
