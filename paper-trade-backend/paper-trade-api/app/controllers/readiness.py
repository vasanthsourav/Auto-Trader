"""/api/readiness — system readiness checks."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import readiness as readiness_mod

router = APIRouter(prefix="/api", tags=["readiness"])


@router.get("/readiness")
async def get_readiness(uid: str = Depends(require_uid)) -> dict[str, Any]:
    return await readiness_mod.get_readiness(uid)


@router.post("/readiness/run")
async def run_readiness(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Force a fresh readiness sweep — same payload as GET /readiness, but
    the dashboard's 'Run now' button triggers this so the user knows it's
    being recomputed (no caching in the service, but the verb signals intent)."""
    return await readiness_mod.get_readiness(uid)
