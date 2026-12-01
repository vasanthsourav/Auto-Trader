"""/api/signals — latest generated trade signals."""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.dependencies.auth import require_profile
from app.services import signals as signals_mod
from app.services.user_context import using_uid

router = APIRouter(prefix="/api", tags=["signals"])
log = structlog.get_logger("signals-api")


class BuyRequest(BaseModel):
    """Manual BUY off the Signals page. ``lots`` is a LOT COUNT, not a share
    count — the real per-contract lot comes from ScripMaster at order time."""
    signalId: str = Field(..., min_length=1)
    lots: int = Field(1, ge=1, le=100)


@router.get("/signals")
async def get_signals(uid: str = Depends(require_profile)) -> dict[str, Any]:
    payload = await signals_mod.get_signals(uid)
    return {"success": True, **payload}


@router.post("/signals/refresh")
async def refresh(uid: str = Depends(require_profile)) -> dict[str, Any]:
    with using_uid(uid):
        payload = await signals_mod.generate_signals(uid)
    return {"success": True, **payload}


@router.post("/signals/buy")
async def buy(req: BuyRequest,
              uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Place a REAL order for one signal, at the user's chosen lot count.

    The signal is re-read from the live cache by id rather than trusted from the
    request body — the client may be showing a card that is seconds stale, and
    the price/strike/expiry that reach the broker must be the ones the engine
    currently believes. An id that is no longer live is refused, not guessed at.

    Every risk gate still applies (see live_sleeve.trader.place_manual); a
    refusal comes back as ``success: false`` with the broker's or the gate's own
    wording so the UI can show the user exactly what stopped it."""
    with using_uid(uid):
        payload = await signals_mod.get_signals(uid)
        sig = next((s for s in (payload.get("signals") or [])
                    if str(s.get("id")) == req.signalId), None)
        if not sig:
            return {"success": False,
                    "reason": "signal no longer live — refresh and try again"}
        from app.live_sleeve import trader as live
        res = await live.place_manual(uid, dict(sig), lots=req.lots,
                                      strategy="manual:signals-page")
    ok = bool(res.get("ok"))
    log.info("manual_buy", uid=uid, signal=req.signalId, lots=req.lots, ok=ok)
    return {"success": ok,
            "reason": res.get("reason"),
            "ordNum": res.get("ordNum"),
            "qty": (res.get("sizing") or {}).get("qty"),
            "symbol": sig.get("symbol"),
            "optionSymbol": sig.get("optionSymbol")}
