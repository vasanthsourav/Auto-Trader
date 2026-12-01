"""/api/share — public shareable track-record cards.

`GET /api/share/token`         (auth)   → this user's share token + URL
`GET /api/share/card/{token}`  (public) → an honest, trimmed snapshot
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.dependencies.auth import require_uid
from app.services import share as share_svc

router = APIRouter(prefix="/api/share", tags=["share"])


@router.get("/token")
async def get_share_token(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """The signed token for the caller's public card (stable per user)."""
    token = share_svc.share_token(uid)
    return {"token": token, "path": f"#/card/{token}"}


@router.get("/card/{token}")
async def get_public_card(token: str) -> dict[str, Any]:
    """PUBLIC — no auth. Honest, trimmed track-record snapshot for a token."""
    card = await share_svc.public_card(token)
    if card is None:
        raise HTTPException(status_code=404, detail="Invalid or expired share link")
    return {"success": True, "card": card}
