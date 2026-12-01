"""/api/live — the live-trade toggle + status (real-money control)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_uid
from app.live_execution import broker_token
from app.live_execution import toggle as live_toggle

router = APIRouter(prefix="/api/live", tags=["live"])


@router.get("/status")
async def status(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """The full live-trade picture — what's on and what (if anything) blocks
    a real order."""
    return {"success": True, **(await live_toggle.status(uid))}


@router.post("/connect")
async def connect(payload: dict = Body(...),
                  uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Paste your Samco Trade-API access token — stored encrypted; unlocks the
    live toggle. The token is never returned or logged (only a masked hint)."""
    res = await broker_token.set_token(uid, str(payload.get("accessToken") or ""))
    if not res.get("ok"):
        return {"success": False, "reason": res.get("reason")}
    return {"success": True, **(await live_toggle.status(uid))}


@router.post("/generate-token")
async def generate_token(payload: dict = Body(...),
                         uid: str = Depends(require_uid)) -> dict[str, Any]:
    """V3.2: generate a session token from your Samco API Key + Secret and store
    it. Simpler than the OTP flow — the dashboard's key/secret are used as-is."""
    res = await broker_token.generate_from_api_key(
        uid, str(payload.get("apiKey") or ""), str(payload.get("apiSecret") or ""))
    if not res.get("ok"):
        return {"success": False, "reason": res.get("reason")}
    return {"success": True, **(await live_toggle.status(uid))}


@router.post("/disconnect")
async def disconnect(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Remove the stored token and force the toggle back to paper."""
    await broker_token.clear(uid)
    await live_toggle.set_on(uid, False)   # connecting is required for live
    return {"success": True, **(await live_toggle.status(uid))}


@router.post("/toggle")
async def set_toggle(payload: dict = Body(...),
                     uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Flip the user's live-trade intent switch. Real orders still require the
    server master switch, authorisation, a configured order API, and dry-run
    OFF — status() reports whether the toggle actually takes effect."""
    await live_toggle.set_on(uid, bool(payload.get("enabled")))
    return {"success": True, **(await live_toggle.status(uid))}
