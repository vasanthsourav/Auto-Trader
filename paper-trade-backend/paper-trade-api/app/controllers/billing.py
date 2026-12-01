"""/api/billing — Razorpay subscription automation. (2026-07-03, Phase 3)

Flow when keys are configured (RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET /
RAZORPAY_WEBHOOK_SECRET / RAZORPAY_PLAN_MONTHLY|YEARLY):

  UI "Subscribe" → POST /checkout → Razorpay subscription (uid in notes)
  → user pays on Razorpay's page → Razorpay calls POST /razorpay/webhook
  → signature verified → entitlements.grant()/cancel().

Without keys the endpoints answer {configured: false} so the UI shows
"payments not enabled yet" instead of erroring — dev boxes and the
founder machine keep working with manual grants.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any

import structlog
from fastapi import APIRouter, Body, Depends, Request

from app.dependencies.auth import require_profile
from app.services import entitlements

log = structlog.get_logger("billing")

router = APIRouter(prefix="/api/billing", tags=["billing"])

KEY_ID = os.getenv("RAZORPAY_KEY_ID", "")
KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")
WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
PLAN_IDS = {
    "monthly": os.getenv("RAZORPAY_PLAN_MONTHLY", ""),
    "yearly": os.getenv("RAZORPAY_PLAN_YEARLY", ""),
    "managed_ai": os.getenv("RAZORPAY_PLAN_MANAGED_AI", ""),
}
PRICES_INR = {"monthly": 199, "yearly": 1999, "managed_ai": 99}


def _configured() -> bool:
    return bool(KEY_ID and KEY_SECRET and WEBHOOK_SECRET)


@router.get("/plans")
async def plans(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, "configured": _configured(),
            "plans": [{"id": k, "priceInr": v,
                       "available": bool(PLAN_IDS.get(k))}
                      for k, v in PRICES_INR.items()]}


@router.post("/checkout")
async def checkout(payload: dict = Body(...),
                   uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Create a Razorpay subscription and hand back its short URL."""
    if not _configured():
        return {"success": True, "configured": False,
                "message": "Online payments aren't enabled on this "
                           "deployment yet — contact support to activate."}
    plan = str(payload.get("plan") or "monthly")
    plan_id = PLAN_IDS.get(plan)
    if not plan_id:
        return {"success": False, "reason": f"plan '{plan}' not configured"}
    import httpx
    async with httpx.AsyncClient(auth=(KEY_ID, KEY_SECRET), timeout=15) as client:
        r = await client.post("https://api.razorpay.com/v1/subscriptions", json={
            "plan_id": plan_id, "total_count": 120, "quantity": 1,
            "notes": {"uid": uid, "plan": plan},
        })
    if r.status_code >= 400:
        log.error("razorpay_checkout_failed", status=r.status_code, body=r.text[:200])
        return {"success": False, "reason": "payment provider error — try again"}
    sub = r.json()
    return {"success": True, "configured": True,
            "subscriptionId": sub.get("id"), "shortUrl": sub.get("short_url")}


@router.post("/razorpay/webhook")
async def webhook(request: Request) -> dict[str, Any]:
    """Razorpay → entitlements. Signature is the only authentication —
    verify before parsing anything."""
    raw = await request.body()
    sig = request.headers.get("X-Razorpay-Signature", "")
    if not WEBHOOK_SECRET:
        return {"ok": False, "reason": "webhooks not configured"}
    expected = hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        log.warning("razorpay_webhook_bad_signature")
        return {"ok": False, "reason": "bad signature"}
    event = json.loads(raw or b"{}")
    kind = event.get("event") or ""
    sub = (((event.get("payload") or {}).get("subscription") or {})
           .get("entity") or {})
    notes = sub.get("notes") or {}
    uid = str(notes.get("uid") or "")
    plan = str(notes.get("plan") or "monthly")
    if not uid:
        log.warning("razorpay_webhook_no_uid", kind=kind)
        return {"ok": True, "ignored": "no uid in notes"}
    if kind in ("subscription.activated", "subscription.charged"):
        await entitlements.grant(uid, plan, source="razorpay")
        log.info("razorpay_grant", uid=uid, plan=plan, kind=kind)
    elif kind in ("subscription.cancelled", "subscription.halted",
                  "subscription.expired"):
        await entitlements.cancel(uid)
        log.info("razorpay_cancel", uid=uid, kind=kind)
    return {"ok": True}
