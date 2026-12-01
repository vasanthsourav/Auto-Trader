"""/api/macro — global macro snapshot."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import macro as macro_mod

router = APIRouter(prefix="/api", tags=["macro"])


@router.get("/macro")
async def get_macro(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    snap = await macro_mod.latest_snapshot()
    return {"success": True, "snapshot": snap}
