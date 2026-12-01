"""/api/corporate-actions/* — record + apply corporate actions (BRD 4.4.2).

Workflow:
  1. Admin / chat-app records a pending action via ``POST /api/corporate-actions``
  2. Daily 09:00 IST cron applies every row whose ``ex_date <= today``
  3. Manual ``POST /api/corporate-actions/apply-today`` is also exposed
     for ad-hoc re-runs (testing or catching up after an outage)
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile
from app.exceptions import ValidationError
from app.repositories import corporate_actions as corp_repo
from app.services import corp_actions

router = APIRouter(prefix="/api", tags=["corporate-actions"])


@router.post("/corporate-actions")
async def record_action(payload: dict = Body(...),
                         _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Record a pending corporate action.

    Body shapes::

        # SPLIT 1:5 — every 1 old share becomes 5 new
        {"symbol":"RELIANCE", "action_type":"SPLIT",
         "ex_date":"2026-06-01", "ratio_from":1, "ratio_to":5}

        # BONUS 1:2 — 1 bonus share for every 2 held
        {"symbol":"TCS", "action_type":"BONUS",
         "ex_date":"2026-06-15", "ratio_from":1, "ratio_to":2}

        # DIVIDEND — ₹15/share
        {"symbol":"HDFCBANK", "action_type":"DIVIDEND",
         "ex_date":"2026-06-20", "amount_per_share":15.0}
    """
    symbol = (payload.get("symbol") or "").strip().upper()
    action_type = (payload.get("action_type") or "").strip().upper()
    ex_date = payload.get("ex_date")
    if not symbol:
        raise ValidationError("symbol required")
    if action_type not in ("SPLIT", "BONUS", "DIVIDEND"):
        raise ValidationError("action_type ∈ {SPLIT, BONUS, DIVIDEND}")
    if not ex_date:
        raise ValidationError("ex_date required (YYYY-MM-DD)")
    if action_type in ("SPLIT", "BONUS"):
        rf = payload.get("ratio_from")
        rt = payload.get("ratio_to")
        if not rf or not rt or int(rf) <= 0 or int(rt) <= 0:
            raise ValidationError("ratio_from + ratio_to required for SPLIT/BONUS")
    if action_type == "DIVIDEND" and not payload.get("amount_per_share"):
        raise ValidationError("amount_per_share required for DIVIDEND")

    action_id = await corp_repo.create(
        symbol=symbol, exchange=payload.get("exchange") or "NSE",
        action_type=action_type, ex_date=ex_date,
        ratio_from=(int(payload["ratio_from"]) if payload.get("ratio_from") else None),
        ratio_to=(int(payload["ratio_to"]) if payload.get("ratio_to") else None),
        amount_per_share=(float(payload["amount_per_share"])
                          if payload.get("amount_per_share") else None),
        source=payload.get("source") or "manual",
        source_ref=payload.get("source_ref"),
        notes=payload.get("notes"),
    )
    return {"success": True, "id": action_id}


@router.get("/corporate-actions")
async def list_actions(limit: int = 100, only_pending: bool = False,
                        _uid: str = Depends(require_profile)) -> dict[str, Any]:
    rows = await corp_repo.list_all(limit=limit, only_pending=only_pending)
    return {"success": True, "actions": rows, "count": len(rows)}


@router.post("/corporate-actions/apply-today")
async def apply_today(_uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Ad-hoc trigger of the daily apply job. Idempotent — already-applied
    rows are skipped."""
    result = await corp_actions.apply_all_pending()
    return {"success": True, **result}


@router.post("/corporate-actions/{action_id}/apply")
async def apply_one(action_id: int,
                     _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Apply a single specific corporate action — used by tests + the
    admin UI's "Apply now" button."""
    result = await corp_actions.apply_action(action_id)
    return {"success": True, **result}
