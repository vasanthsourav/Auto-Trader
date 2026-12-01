"""/api/live-sleeve/* — the REAL-money sleeve, isolated from paper.

Its own settings/goals, its own order book, and REAL account funds/P&L. The
kill switch (settings.enabled) is OFF until the user turns it on here.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_uid
from app.live_sleeve import trader, settings as live_settings, book

router = APIRouter(prefix="/api/live-sleeve", tags=["live-sleeve"])


@router.get("/status")
async def status(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Settings, real funds, day P&L, caps, and exactly why a real order can /
    can't fire right now."""
    return {"success": True, **(await trader.status(uid))}


@router.post("/settings")
async def update_settings(payload: dict = Body(...),
                          uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Update the sleeve's OWN settings/goals (enable, per-trade risk, max
    orders/day, day loss cap, day profit lock, live goal, fund segment).
    Enabling here is the kill switch — real orders can fire only after this."""
    allowed = {"enabled", "perTradeRiskInr", "maxOrdersPerDay", "dayLossCapInr",
               "dayProfitLockInr", "goalTargetInr", "fundSegment",
               "maxConsecutiveLosses", "requireApproval", "fixedLots",
               # LIVE-owned segment switches + risk envelope + conviction bars
               # (full parity 2026-07-21).
               "enableIndexOptions", "enableStockOptions", "enableMcx",
               "slPct", "targetPct", "trailActivatePct", "trailBufferPct",
               "trailFloorPct", "indexThreshold", "stockThreshold", "mcxThreshold",
               # Per-segment daily trade caps (2026-08-03). null = unlimited for
               # that segment; 0 = that segment is off for the day. The pooled
               # maxOrdersPerDay remains the hard ceiling on top of these.
               "maxIndexTradesPerDay", "maxStockTradesPerDay", "maxMcxTradesPerDay"}
    patch = {k: v for k, v in payload.items() if k in allowed}
    s = await live_settings.update(uid, patch)
    return {"success": True, "settings": s}


@router.post("/position/protect")
async def protect_position(payload: dict = Body(...),
                           uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Operator adjusts a REAL open position's SL and/or target from the UI.
    Keyed by broker `sym`; only the fields sent are changed. The exit monitor
    reads these on its next tick, so the new stop/target takes effect live."""
    sym = str(payload.get("sym") or "").strip()
    if not sym:
        return {"success": False, "reason": "sym required"}

    def _num(v: Any) -> float | None:
        if v in (None, ""):
            return None
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None

    res = await book.set_protect(uid, sym, sl=_num(payload.get("sl")),
                                 target=_num(payload.get("target")))
    return {"success": bool(res.get("ok")), **res}


@router.post("/position/exit")
async def exit_one_position(payload: dict = Body(...),
                            uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Square off ONE real open position now (opposite-side MKT for the full
    qty). Keyed by broker `sym`. REAL money — the frontend confirms first."""
    sym = str(payload.get("sym") or "").strip()
    if not sym:
        return {"success": False, "reason": "sym required"}
    res = await trader.exit_position(uid, sym)
    return {"success": bool(res.get("ok")), **res}


@router.post("/position/exit-all")
async def exit_all_positions(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """EMERGENCY square-off of every open real position. REAL money — the
    frontend confirms first. Each leg uses the same path as a single manual
    exit; one failure never stops the rest, and every leg is reported."""
    res = await trader.exit_all(uid)
    return {"success": bool(res.get("ok")), **res}


@router.get("/orders")
async def orders(limit: int = 50, uid: str = Depends(require_uid)) -> dict[str, Any]:
    """This account's REAL orders placed by the sleeve (its own ledger)."""
    return {"success": True, "orders": await book.recent(uid, limit=limit),
            "ordersToday": await book.orders_today(uid)}


@router.get("/dashboard")
async def dashboard(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """REAL account view for LIVE mode — funds, positions, day/total P&L, and
    live-goal progress, straight from the Samco account (isolated from paper)."""
    return {"success": True, **(await trader.dashboard(uid))}


@router.get("/holdings")
async def holdings(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """REAL equity holdings (delivery + pledged) from the user's Samco account —
    for LIVE mode's Holdings tab (2026-07-24). Binds the user's OWN session."""
    from app.services import samco3, samco_auth
    sid = await samco_auth.get_token_for(uid)
    if not sid:
        return {"success": False, "holdings": [], "reason": "no Samco session — log in"}
    prev = samco3.current_session()
    samco3.set_session(uid, sid, await samco_auth.get_order_token_for(uid))
    try:
        return {"success": True, **(await samco3.holdings())}
    except Exception as e:  # noqa: BLE001 — never 500 the dashboard on a broker blip
        return {"success": False, "holdings": [], "reason": str(e)[:140]}
    finally:
        samco3.set_session(*prev)


@router.get("/queue")
async def queue(book: str = "live", uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Trades in line — signals grouped by segment (index/stock/MCX) with
    conviction and WHY each will or won't fire, so the user can read the pipeline
    on the dashboard instead of asking. `book` = "paper" | "live" selects the
    affordability wallet (parity 2026-07-20) — the panel now works in both books."""
    from app.live_sleeve import signal_queue
    _book = "paper" if (book or "").lower() == "paper" else "live"
    # Served from the warmed cache (2026-08-07) so the panel can poll at 1s.
    # build() costs 3.1-5.6s; the scheduler recomputes it off the request path.
    # `asOf` / `ageMs` ride along so the UI can show how fresh the read is.
    return {"success": True, "book": _book,
            **(await signal_queue.build_cached(uid, _book))}


@router.get("/feed-integrity")
async def feed_integrity(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Cross-check arya against the broker on the contracts actually held.

    The single-canary staleness check can't see per-contract drift and fails
    open; this compares both sources for every open position. Read-only."""
    return {"success": True, **(await trader.feed_integrity(uid))}


@router.get("/ticks")
async def ticks(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Live prices + unrealised P&L for open real positions — the FAST poll.

    Deliberately touches no Samco endpoint: open rows come from our own book and
    prices from arya, so it answers in ~300ms and sustains a 1s cadence. Use
    /dashboard for funds, day P&L and the position list, which change slowly."""
    return await trader.ticks(uid)


@router.get("/readiness")
async def readiness(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Morning go/no-go checklist — every gate that must hold for the sleeve to
    trade at market open, so the user knows the system is up (or what to fix)."""
    return {"success": True, **(await trader.readiness(uid))}


@router.post("/reconcile")
async def reconcile(uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Sync — adopt any real derivative position opened manually / outside the
    sleeve so it shows in the portal and gets managed (trailing SL / target)."""
    return {"success": True, **(await trader.reconcile(uid))}
