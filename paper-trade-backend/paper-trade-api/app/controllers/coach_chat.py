"""/api/coach/chat — the AI portfolio chat (coach over your own data)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_uid
from app.services import coach_chat

router = APIRouter(prefix="/api/coach", tags=["coach"])


@router.post("/chat")
async def chat(payload: dict = Body(...), uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Ask the coach about your own trading. Body: {message, history?: [{role,content}]}."""
    return {"success": True,
            **(await coach_chat.answer(uid, str(payload.get("message") or ""),
                                       payload.get("history") or []))}


@router.get("/pre-trade")
async def pre_trade(symbol: str = "", side: str = "",
                    uid: str = Depends(require_uid)) -> dict[str, Any]:
    """A fast second opinion before a manual trade, grounded in your edge map."""
    return {"success": True, **(await coach_chat.pre_trade(uid, symbol, side))}
