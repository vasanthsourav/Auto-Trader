"""/api/samco/recos — proxy to recows.example.invalid reco stats + placeholder
mutation routes.

The mutation routes (revise-sl, revise-target, update) return 501-style
stub responses today. Samco will expose the underlying APIs later; when
they do, we swap the implementations inside the placeholder handlers
without touching the route shape — so the frontend wiring stays valid.

Shaped + numeric-coerced output for the GET — see
app.services.samco_reports for the upstream contract notes."""

from __future__ import annotations

import structlog
from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from app.dependencies.auth import require_profile
from app.services import samco_reports as reports_mod

log = structlog.get_logger("samco-reports")

router = APIRouter(prefix="/api/samco", tags=["samco-reports"])


@router.get("/recos/category-stats")
async def category_stats(
    # 1825 days = 5 years; "All time" in the UI maps to this. The
    # upstream filters by date range so there's no true "all" — just
    # a wide enough window to capture every category that ever traded.
    days_back: int = Query(7, ge=1, le=1825),
    page_no: int = Query(0, ge=0),
    page_size: int = Query(10, ge=1, le=100),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    return await reports_mod.get_reco_category_stats(
        days_back=days_back, page_no=page_no, page_size=page_size,
    )


# ─── Samco Strategies mutation routes ─────────────────────────────────
# Mock implementations that mirror the production contract documented in
# SAMCO_STRATEGIES_API_REQUIREMENTS.md (sections 4.10-4.12). Returns
# realistic spec-shape responses so the frontend can be wired and demo'd
# today; when Samco ships the upstream APIs, swap the body of each
# handler to forward via `samco3` — the response shape doesn't change,
# so zero frontend rework. Every response carries `mock: true` for
# unambiguous identification in dev logs / network tab.

import random
import string
from datetime import datetime, timezone


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mock_order_id(prefix: str = "ORD") -> str:
    """Realistic-looking Samco-style order ID for mock responses."""
    rnd = "".join(random.choices(string.ascii_uppercase + string.digits, k=10))
    return f"{prefix}-{rnd}"


def _audit(action: str, reco_id: int, payload: dict[str, Any]) -> None:
    log.info("samco_strategies_mock_called",
             action=action, reco_id=reco_id, payload=payload)


# 4.10 — revise SL on an open reco.
# Request:  { newSl: float, reason?: str }
# Response: { success, recoId, previousSl, newSl, updatedAt, mock }
@router.post("/recos/{reco_id}/revise-sl")
async def revise_sl(
    reco_id: int,
    payload: dict = Body(default={}),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    _audit("revise-sl", reco_id, payload)
    new_sl = float(payload.get("newSl") or 0)
    # Mock prior SL ~5% below the new (give-or-take). Real impl will
    # read from the reco store.
    previous_sl = round(new_sl * 0.95, 2) if new_sl > 0 else 0.0
    return {
        "success": True,
        "recoId": reco_id,
        "previousSl": previous_sl,
        "newSl": new_sl,
        "reason": payload.get("reason"),
        "updatedAt": _now_iso(),
        "mock": True,
    }


# 4.11 — revise target on an open reco.
# Request:  { newTarget: float, reason?: str }
# Response: { success, recoId, previousTarget, newTarget, updatedAt, mock }
@router.post("/recos/{reco_id}/revise-target")
async def revise_target(
    reco_id: int,
    payload: dict = Body(default={}),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    _audit("revise-target", reco_id, payload)
    new_target = float(payload.get("newTarget") or 0)
    previous_target = round(new_target * 1.05, 2) if new_target > 0 else 0.0
    return {
        "success": True,
        "recoId": reco_id,
        "previousTarget": previous_target,
        "newTarget": new_target,
        "reason": payload.get("reason"),
        "updatedAt": _now_iso(),
        "mock": True,
    }


# Generic /update — dispatches to revise-sl / revise-target based on
# which field the payload carries. Kept for the dashboard's legacy
# single-button "Update" flow that lets the user change either knob.
# Request:  { newSl?: float, newTarget?: float, reason?: str }
@router.post("/recos/{reco_id}/update")
async def update_reco(
    reco_id: int,
    payload: dict = Body(default={}),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    _audit("update", reco_id, payload)
    changes: dict[str, Any] = {}
    if payload.get("newSl") is not None:
        new_sl = float(payload["newSl"])
        changes["sl"] = {"previous": round(new_sl * 0.95, 2), "new": new_sl}
    if payload.get("newTarget") is not None:
        new_target = float(payload["newTarget"])
        changes["target"] = {"previous": round(new_target * 1.05, 2), "new": new_target}
    return {
        "success": True,
        "recoId": reco_id,
        "changes": changes,
        "reason": payload.get("reason"),
        "updatedAt": _now_iso(),
        "mock": True,
    }


# Entry — place the entry trade on a reco the user has reviewed. Not in
# the original requirements doc (recos are auto-placed by the auto-
# execution settings in section 5), but the dashboard needs a "Take
# this reco" button for opt-in users. Real impl will call the same
# Samco order-place endpoint the auto-executor uses.
#
# Two sizing modes, mutually exclusive — caller picks one:
#   1. ``qty``       — explicit lot count (legacy).
#   2. ``amountInr`` — capital budget; backend computes
#                      lots = floor(amountInr / lotCostInr).
#                      Honours the per-strategy allocation the user
#                      sets at opt-in time (stored client-side in
#                      localStorage `samco:strategy-allocations` until
#                      spec section 5 / auto-execution settings move
#                      to the server). If the budget can't afford
#                      even one lot, returns lots=0 + a clear status
#                      so the UI / auto-executor can surface "skipped:
#                      insufficient budget" without faking a fill.
#
# Lot-cost mock: deterministic from recoId so dev runs are stable.
# Range ~₹1k-₹5k per lot, matching realistic equity-derivative lots.
# Real impl will use the reco's actual entryPrice × lotSize.
#
# Request:  { qty?: int, amountInr?: float, orderType: "MARKET" | "LIMIT", limitPrice?: float }
# Response: spec-shape JSON + lot-sizing fields (lotCostInr, lots, totalCostInr) when amountInr was used.
@router.post("/recos/{reco_id}/entry")
async def enter_reco(
    reco_id: int,
    payload: dict = Body(default={}),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    _audit("entry", reco_id, payload)
    order_type = (payload.get("orderType") or "MARKET").upper()

    # Per-lot capital required for this reco. Same seed used for
    # fill_price so a reco's per-lot cost stays stable across calls.
    lot_cost_inr = round((reco_id * 17) % 5000 + 100 + random.uniform(-5, 5), 2)
    # Floor at ₹100 just in case the seed math lands near zero on small ids.
    lot_cost_inr = max(100.0, lot_cost_inr)

    # Sizing: amountInr wins if both are supplied. floor(amount / lot_cost)
    # gives integer lots; 0 lots means the budget can't afford a single lot.
    if payload.get("amountInr") is not None:
        amount_inr = float(payload["amountInr"])
        lots = int(amount_inr // lot_cost_inr)
        sizing_mode = "amount"
    else:
        lots = int(payload.get("qty") or 1)
        amount_inr = round(lots * lot_cost_inr, 2)
        sizing_mode = "qty"

    if order_type == "LIMIT" and payload.get("limitPrice") is not None:
        fill_price = float(payload["limitPrice"])
    else:
        fill_price = lot_cost_inr  # per-lot fill ≈ per-lot cost in the mock
    total_cost_inr = round(lots * lot_cost_inr, 2)

    # Honest-fail when the budget is too small. Per the user's
    # feedback_fail_loud_not_fake rule, don't fake a 0-qty fill as if
    # it succeeded — return a clear SKIPPED status the caller can
    # surface.
    if lots <= 0:
        return {
            "success": False,
            "recoId": reco_id,
            "status": "SKIPPED_INSUFFICIENT_BUDGET",
            "reason": (f"budget ₹{amount_inr:,.0f} < per-lot cost ₹{lot_cost_inr:,.0f} "
                       f"— at least 1 lot required"),
            "sizingMode": sizing_mode,
            "amountInr": amount_inr,
            "lotCostInr": lot_cost_inr,
            "lots": 0,
            "mock": True,
        }

    return {
        "success": True,
        "recoId": reco_id,
        "entryOrderId": _mock_order_id("ORD-ENT"),
        "orderType": order_type,
        "sizingMode": sizing_mode,
        "amountInr": amount_inr,
        "lotCostInr": lot_cost_inr,
        "lots": lots,
        "filledQty": lots,
        "fillPrice": fill_price,
        "totalCostInr": total_cost_inr,
        "status": "ENTERED",
        "enteredAt": _now_iso(),
        "mock": True,
    }


# 4.12 — exit a reco (full or partial). qty=null means full exit.
# Request:  { exitType: "MARKET" | "LIMIT", limitPrice?: float, qty?: int, reason?: str }
# Response: { success, recoId, exitOrderId, filledQty, fillPrice, realisedPnlInr, status: "EXITED_MANUAL", mock }
@router.post("/recos/{reco_id}/exit")
async def exit_reco(
    reco_id: int,
    payload: dict = Body(default={}),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    _audit("exit", reco_id, payload)
    exit_type = (payload.get("exitType") or "MARKET").upper()
    qty = payload.get("qty")
    filled_qty = int(qty) if qty is not None else 10  # null = full = mock 10
    is_partial = qty is not None and int(qty) < 10
    if exit_type == "LIMIT" and payload.get("limitPrice") is not None:
        fill_price = float(payload["limitPrice"])
    else:
        seed = (reco_id * 23) % 5000 + 110
        fill_price = round(seed + random.uniform(-1.0, 1.0), 2)
    # Plausible mock P&L: ~5% gain on the position.
    realised_pnl = round(fill_price * filled_qty * 0.05, 2)
    return {
        "success": True,
        "recoId": reco_id,
        "exitOrderId": _mock_order_id("ORD-EXIT"),
        "exitType": exit_type,
        "filledQty": filled_qty,
        "fillPrice": fill_price,
        "realisedPnlInr": realised_pnl,
        "status": "EXITED_PARTIAL" if is_partial else "EXITED_MANUAL",
        "reason": payload.get("reason"),
        "exitedAt": _now_iso(),
        "mock": True,
    }


# ─── MCX commodity diagnostic ─────────────────────────────────────────
# Probe Samco's symbol master + quote endpoint for commodity tickers.
# Used to verify which ticker format Samco accepts for futures so we
# can wire commodity_signals.py to use the right name. Read-only —
# safe to hit from the dashboard during debugging.

@router.get("/commodity/probe")
async def commodity_probe(
    symbol: str = Query("CRUDEOIL", description="commodity ticker to probe"),
    _uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """Try multiple ticker formats against Samco and report which one
    (if any) resolves to a quote. Helpful for catching commodity-side
    integration gaps without staring at the cron logs."""
    from datetime import datetime, timezone
    from app.services import samco3
    now = datetime.now(timezone.utc)
    mon = now.strftime("%b").upper()
    yy = now.strftime("%y")
    next_mon = ((now.month % 12) + 1)
    next_mon_name = ["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"][next_mon - 1]

    candidates = [
        symbol.upper(),
        f"{symbol.upper()}{mon}{yy}FUT",
        f"{symbol.upper()}{mon}{yy}",
        f"{symbol.upper()}{next_mon_name}{yy}FUT",
        f"{symbol.upper()}FUT",
    ]

    results: list[dict[str, Any]] = []
    # Also call the symbol-search endpoint directly so the operator can
    # see what Samco's master DOES return for this query string.
    try:
        search_rows = await samco3.search_symbol(symbol.upper())
        search_summary = [
            {"sn": r.get("sn"), "sym": r.get("sym"),
             "tsym": r.get("tsym"), "exc": r.get("exc"),
             "inst": r.get("inst"), "lotSiz": r.get("lotSiz")}
            for r in search_rows[:20]
        ]
    except Exception as e:
        search_summary = [{"error": str(e)}]

    for ticker in candidates:
        try:
            q = await samco3.get_quote(ticker)
            ok = bool(q and q.get("ltp"))
            results.append({
                "ticker": ticker, "ok": ok,
                "ltp": q.get("ltp") if q else None,
                "exchange": q.get("exchange") if q else None,
                "symbol": q.get("symbol") if q else None,
                "token": q.get("token") if q else None,
            })
        except Exception as e:
            results.append({"ticker": ticker, "ok": False, "error": str(e)})

    working = next((r["ticker"] for r in results if r.get("ok")), None)
    return {
        "ok": working is not None,
        "queryFor": symbol.upper(),
        "candidatesTried": [r["ticker"] for r in results],
        "workingTicker": working,
        "quoteResults": results,
        "searchMasterResults": search_summary,
    }
