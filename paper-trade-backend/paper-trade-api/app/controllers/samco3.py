"""Market data + account reads for the terminal, via the user's Samco Trade API
session. The browser never talks to the broker: it calls these routes, and each
call binds the signed-in user's own session (or the service account's, for
account-agnostic quotes) before reading."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from app.dependencies.auth import require_profile, require_uid
from app.exceptions import AppError, ValidationError
from app.services import paper_broker, samco3, samco_auth
from app.services.user_context import using_uid


async def _bind(uid: str, own_account: bool = False) -> bool:
    """Bind a broker session for this request. Account reads (portfolio,
    orders) must use the user's own session; quotes may borrow the service one."""
    if own_account:
        tok = await samco_auth.get_token_for(uid)
        if tok:
            samco3.set_session(uid, tok)
        return bool(tok)
    q = await samco_auth.quote_session_for(uid)
    if q:
        samco3.set_session(*q)
    return bool(q)


_NO_BROKER = {"success": False, "error": "Connect your Samco Trade API key in Account settings."}

router = APIRouter(prefix="/api/samco3", tags=["samco3"])


@router.get("/status")
async def status(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Adapter state — is it enabled, is a session token bound, sample URL."""
    return {"success": True, **samco3.status()}


@router.get("/rate-limiter")
async def rate_limiter(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Live snapshot of the Samco outbound rate limiter — feeds the
    "External API rate" card on the paper-trade dashboard.

    Returns the configured cap, lifetime acquired/throttled totals, the
    current per-second rate (`in_window`), uptime, and a 60-second hits
    timeline so the UI can render a sparkline. Cheap call — reads
    counters and a 60-slot ring buffer, no I/O. Safe to poll every
    1-2 seconds."""
    return {"success": True, **samco3.rate_limiter_stats()}


@router.get("/quote")
async def quote(symbol: str = Query(..., min_length=1, max_length=32),
                _uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Single-symbol live quote probe. Accepts a name (``RELIANCE``) or a
    token (``2885_NSE``) — the adapter resolves names via the cached
    symbolSearch. Returns the projected ``{symbol, ltp, change, ...}``
    shape or an error string."""
    if not await _bind(_uid):
        return {**_NO_BROKER, "symbol": symbol}
    try:
        q = await samco3.get_quote(symbol)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "symbol": symbol,
                "error": f"{type(e).__name__}: {e}"}
    return {"success": True, "symbol": symbol, "quote": q}


@router.get("/search")
async def search(q: str = Query(..., min_length=1, max_length=32),
                 segment: str = Query("All"),
                 limit: int = Query(20, ge=1, le=100),
                 _uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Symbol-master search. Powers the Paper Trade search bar's
    autocomplete. Returns up to ``limit`` matches (indices first, then
    equities) — each row carries Samco's native fields (sn = short
    name, tsym = trading symbol, exc = exchange, inst = instrument)."""
    try:
        rows = await samco3.search_symbol(q, segment=segment)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "query": q,
                "error": f"{type(e).__name__}: {e}", "results": []}
    return {"success": True, "query": q,
            "count": len(rows), "results": rows[:limit]}


@router.get("/expiries")
async def expiries(symbol: str = Query(..., min_length=1, max_length=32),
                    exchange: str = Query("NFO"),
                    instrument: str = Query("Index Option"),
                    uid: str = Depends(require_uid)) -> dict[str, Any]:
    """List option expiries for an underlying — used by the option-chain
    panel to populate its expiry tabs. ``instrument`` accepts Samco's
    standard codes (Index Option / Stock Option / Index Future / Stock
    Future)."""
    await _bind(uid)
    with using_uid(uid):
        try:
            res = await samco3.expiry_list(symbol, exchange=exchange,
                                             instrument=instrument)
        except Exception as e:  # noqa: BLE001
            return {"success": False, "symbol": symbol,
                    "error": f"{type(e).__name__}: {e}", "expiries": []}
    # Samco's `getDerivativeExpiryDetails.res` keys the list as `expL`
    # (see gates.py + samco3.py callers); fall back to other shapes for
    # safety.
    if isinstance(res, dict):
        out = res.get("expL") or res.get("expiries") or res.get("expDtList") or []
    elif isinstance(res, list):
        out = res
    else:
        out = []
    return {"success": True, "symbol": symbol, "exchange": exchange,
            "instrument": instrument, "count": len(out), "expiries": out}


@router.get("/option-chain")
async def option_chain(symbol: str = Query(..., min_length=1, max_length=32),
                        expiry: str = Query(..., min_length=4, max_length=20),
                        exchange: str = Query("NFO"),
                        uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Full option chain for ``(symbol, expiry)``. Returns CE/PE rows
    grouped by strike — same payload the auto-trader uses when scoring
    candidates, exposed for the Paper Trade option-chain panel."""
    if not await _bind(uid):
        return {**_NO_BROKER, "symbol": symbol, "expiry": expiry, "chain": []}
    with using_uid(uid):
        try:
            res = await samco3.get_option_chain(symbol, expiry,
                                                  exchange=exchange)
        except Exception as e:  # noqa: BLE001
            return {"success": False, "symbol": symbol, "expiry": expiry,
                    "error": f"{type(e).__name__}: {e}", "chain": []}
    return {"success": True, "symbol": symbol, "expiry": expiry,
            "exchange": exchange, "chain": res}


@router.get("/quotes")
async def quotes(symbols: str = Query(..., min_length=1, max_length=2000),
                 uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Batch quotes for a comma-separated list (indices like -21, contract ids,
    engine option symbols). Powers the index ticker and chain prices (polled)."""
    if not await _bind(uid):
        return {**_NO_BROKER, "quotes": []}
    syms = [x.strip() for x in symbols.split(",") if x.strip()][:200]
    try:
        rows = await samco3.multi_quote(syms)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"{type(e).__name__}: {e}", "quotes": []}
    return {"success": True, "quotes": rows}


@router.get("/portfolio")
async def portfolio(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """The user's REAL broker holdings and positions (read-only)."""
    if not await _bind(uid, own_account=True):
        return {**_NO_BROKER, "holdings": [], "positions": []}
    out: dict[str, Any] = {"success": True}
    for key, fn in (("holdings", samco3.holdings), ("positions", samco3.positions)):
        try:
            out[key] = await fn()
        except Exception as e:  # noqa: BLE001 — one failing must not hide the other
            out[key] = {"error": f"{type(e).__name__}: {e}"}
    return out


@router.get("/orders")
async def orders(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """The user's REAL broker order book for today (read-only)."""
    if not await _bind(uid, own_account=True):
        return {**_NO_BROKER, "orders": []}
    try:
        ob = await samco3.order_book("ALL")
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"{type(e).__name__}: {e}", "orders": []}
    return {"success": True, "orders": (ob.get("res") or {}).get("orderBookList") or []}


@router.post("/option-order")
async def place_option_order(payload: dict = Body(...),
                              uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Place a paper option order AND track the resulting position.

    Mirrors the auto-trader's two-step flow (see ``entry.place_entry``):
    ``paper_broker.place_order`` records the order + fill; the position
    is created by a follow-up ``open_position`` (BUY) or ``close_position``
    (SELL). Without the second step, orders are logged but the Open
    Positions panel never sees them.
    """
    symbol = (payload.get("symbol") or "").strip().upper()
    side = (payload.get("side") or "").upper()
    qty = int(payload.get("qty") or 0)
    if not symbol or side not in ("BUY", "SELL") or qty <= 0:
        raise ValidationError("symbol + side(BUY|SELL) + qty>0 required")

    exchange = payload.get("exchange") or "NFO"
    product = payload.get("product") or "MIS"

    await _bind(uid)
    try:
        with using_uid(uid):
            order = await paper_broker.place_order(
                symbol=symbol,
                exchange=exchange,
                side=side, qty=qty,
                product=product,
                order_type=(payload.get("order_type") or "MARKET"),
                price=(float(payload["price"]) if payload.get("price") else None),
            )

            fill_price = float(order.get("fillPrice") or 0)
            order_number = order.get("orderNumber") or ""

            if side == "BUY":
                # Open / scale-in to a paper_position so the position
                # surfaces in /api/positions and the dashboard's Open
                # Positions panel.
                position = await paper_broker.open_position(
                    symbol=symbol, exchange=exchange, product=product,
                    side=side, qty=qty,
                    entry_price=fill_price,
                    order_id=order_number,
                    thesis=payload.get("thesis", "Manual paper buy via /api/samco3/option-order"),
                    meta={"source": payload.get("source") or "manual"},
                    strategy_id=payload.get("strategy_id"),
                )
                order["position"] = position
            else:  # SELL — close the matching open position.
                try:
                    closed = await paper_broker.close_position(
                        symbol, reason=payload.get("reason") or "MANUAL_EXIT",
                    )
                    order["closed_position"] = closed
                except Exception as e:  # noqa: BLE001
                    # No open position to close yet → record the exit-side
                    # order anyway, surface a hint in the response.
                    order["close_note"] = (
                        f"sell recorded; no matching open position to close: {e}"
                    )
    except Exception as e:  # noqa: BLE001
        raise AppError(f"option order failed: {e}", status_code=500)
    return {"success": True, **(order or {})}
