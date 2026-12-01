"""/api/errors — recent server errors from the built-in error monitor."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import errors as errors_mod

router = APIRouter(prefix="/api/errors", tags=["errors"])


@router.get("/recent")
async def recent(limit: int = 50, uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Most recent unhandled server errors (summary; auth-gated)."""
    return {"errors": await errors_mod.recent(limit)}
