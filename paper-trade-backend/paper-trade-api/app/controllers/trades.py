"""/api/trades/* — closed-trade history + paper-orders audit log."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_profile
from app.repositories import positions as positions_data

router = APIRouter(prefix="/api", tags=["trades"])


@router.get("/trades/history")
async def history(uid: str = Depends(require_profile),
                  limit: int = 200) -> dict[str, Any]:
    rows = await positions_data.get_history(uid, limit=int(limit))
    # Frontend expects `history`, not `trades`.
    return {"success": True, "history": rows}


@router.get("/trades/orders")
async def orders(uid: str = Depends(require_profile),
                 limit: int = 200) -> dict[str, Any]:
    rows = await positions_data.get_orders(uid, limit=int(limit))
    return {"success": True, "orders": rows}
