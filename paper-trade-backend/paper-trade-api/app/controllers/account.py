"""/api/account — subscription, AI model, and broker connections.

The product's settings surface. Written for the settings UI: secrets go
IN but never come back OUT (keys are stored encrypted and returned only
as "connected" flags).
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile
from app.exceptions import ValidationError
from app.services import entitlements, user_llm
from app.services.broker import get_broker_config, set_broker_config, remove_broker_config

router = APIRouter(prefix="/api/account", tags=["account"])

# Manual plan grants (until the payment gateway lands) need this header —
# a second secret ON TOP of the normal service auth, so a leaked service
# token alone can't mint subscriptions.
ADMIN_TOKEN = os.getenv("ITB_ADMIN_TOKEN", "")


@router.get("/subscription")
async def subscription(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **(await entitlements.status(uid))}


@router.post("/subscription/grant")
async def grant(payload: dict = Body(...),
                uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Manual activation (admin). Razorpay webhooks will call the same
    entitlements.grant() when billing automation lands."""
    if not ADMIN_TOKEN or payload.get("adminToken") != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    plan = str(payload.get("plan") or "monthly")
    target = str(payload.get("uid") or uid)
    return {"success": True, **(await entitlements.grant(target, plan, source="manual"))}


@router.get("/llm")
async def llm_config(uid: str = Depends(require_profile)) -> dict[str, Any]:
    cfg = await user_llm.get_public(uid)
    managed_active = await entitlements.has_addon(uid, "managed_ai")
    return {"success": True, "config": cfg,
            "connected": bool(cfg and cfg.get("connected")),
            "managedActive": managed_active,
            "managedAvailable": bool(user_llm.MANAGED_KEY),
            "managedPriceInr": 99,
            "fallback": "product default model" if not cfg else None}


@router.post("/llm/managed")
async def enable_managed(payload: dict = Body(default={}),
                         uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Enable the Managed AI add-on (+₹99/month). With Razorpay configured
    this returns a checkout link; on non-enforced (dev/founder) boxes it
    grants directly so the flow is testable end-to-end."""
    if await entitlements.has_addon(uid, "managed_ai"):
        return {"success": True, "active": True, "message": "already active"}
    from app.controllers import billing
    if billing._configured() and billing.PLAN_IDS.get("managed_ai"):
        return await billing.checkout({"plan": "managed_ai"}, uid)  # type: ignore[arg-type]
    if not entitlements.ENFORCE:
        r = await entitlements.grant(uid, "managed_ai", source="dev")
        return {"success": True, "active": True, **r}
    return {"success": True, "active": False,
            "message": "Online payment for Managed AI isn't enabled on this "
                       "deployment yet — contact support to activate."}


@router.post("/llm")
async def save_llm(payload: dict = Body(...),
                   uid: str = Depends(require_profile)) -> dict[str, Any]:
    base_url = str(payload.get("baseUrl") or "").strip()
    model = str(payload.get("model") or "").strip()
    api_key = str(payload.get("apiKey") or "").strip()
    if not (base_url.startswith("https://") and model and len(api_key) >= 8):
        raise ValidationError(
            "need baseUrl (https), model and apiKey — e.g. "
            "https://api.openai.com/v1 + gpt-4o-mini + sk-…")
    budget = float(payload.get("dailyBudgetInr") or 50)
    await user_llm.set_config(uid, base_url=base_url, model=model,
                              api_key=api_key, daily_budget_inr=budget)
    return {"success": True}


@router.delete("/llm")
async def remove_llm(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **(await user_llm.remove(uid))}


@router.get("/broker")
async def broker(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **(await get_broker_config(uid))}


@router.post("/broker")
async def save_broker(payload: dict = Body(...),
                      uid: str = Depends(require_profile)) -> dict[str, Any]:
    name = str(payload.get("broker") or "samco")
    creds = payload.get("creds") if isinstance(payload.get("creds"), dict) else None
    return {"success": True, **(await set_broker_config(uid, broker=name, creds=creds))}


@router.delete("/broker")
async def delete_broker(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **(await remove_broker_config(uid))}


@router.get("/live")
async def live_status(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Where the user stands on the three-key live-money chain."""
    from app.services import execution
    return {"success": True, **(await execution.live_ready(uid))}


@router.post("/live")
async def live_toggle(payload: dict = Body(...),
                      uid: str = Depends(require_profile)) -> dict[str, Any]:
    from app.services import execution
    return {"success": True,
            **(await execution.opt_in_live(uid, bool(payload.get("enable"))))}
