"""/api/equity + /api/holdings — BRD 4.3 + 4.4.2.

Manual paper trading surface for Equity Cash + ETFs (Phase 1 MVP
segment). The order endpoint validates inputs, routes through
``equity_broker.place_order`` which RMS-gates + simulates the fill,
and returns the resulting holding or position.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile
from app.exceptions import AppError, ValidationError
from app.repositories import holdings as holdings_repo
from app.services import equity_broker, holdings as holdings_svc, rms as rms_svc
from app.services import samco3
from app.services.user_context import using_uid

router = APIRouter(prefix="/api", tags=["equity"])


# ── Order placement ──────────────────────────────────────────────────


@router.post("/equity/order")
async def place_equity_order(payload: dict = Body(...),
                              uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Place a manual equity order (BRD 4.3). Body shape:

    ::

        {
          "symbol": "RELIANCE",
          "side": "BUY",
          "qty": 10,
          "product": "CNC",          // CNC | MIS
          "order_type": "MARKET",    // MARKET | LIMIT
          "price": 1390.50,          // required for LIMIT
          "strategy_id": null,       // optional — attribute to a strategy
          "exchange": "NSE"
        }
    """
    symbol = (payload.get("symbol") or "").strip().upper()
    side = (payload.get("side") or "").upper()
    qty = int(payload.get("qty") or 0)
    if not symbol or side not in ("BUY", "SELL") or qty <= 0:
        raise ValidationError("symbol + side(BUY|SELL) + qty>0 required")
    try:
        with using_uid(uid):
            result = await equity_broker.place_order(
                symbol=symbol, side=side, qty=qty,
                product=payload.get("product") or "CNC",
                order_type=payload.get("order_type") or "MARKET",
                price=(float(payload["price"]) if payload.get("price") else None),
                exchange=payload.get("exchange") or "NSE",
                strategy_id=payload.get("strategy_id"),
                validity=payload.get("validity") or "DAY",
            )
    except equity_broker.EquityOrderError as e:
        raise ValidationError(str(e))
    except Exception as e:  # noqa: BLE001
        raise AppError(f"equity order failed: {e}", status_code=500)
    return {"success": True, **result}


# ── Holdings ─────────────────────────────────────────────────────────


@router.get("/holdings")
async def list_holdings(uid: str = Depends(require_profile),
                         include_closed: bool = False) -> dict[str, Any]:
    """List all holdings for the current user. ?include_closed=1 returns
    rows that were fully sold (status=CLOSED)."""
    rows = await holdings_svc.list_for(uid, include_closed)
    return {"success": True, "holdings": rows, "count": len(rows)}


@router.get("/holdings/{holding_id}/movements")
async def list_movements(holding_id: int,
                          limit: int = 100,
                          uid: str = Depends(require_profile),
                          ) -> dict[str, Any]:
    """Per-holding movement log — buys, sells, settles, corporate actions."""
    rows = await holdings_repo.list_movements(holding_id, limit=limit)
    return {"success": True, "movements": rows, "count": len(rows)}


@router.post("/holdings/settle-t1")
async def settle_t1_now(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """On-demand T+1 rollover for the current user. The daily 09:00 IST
    cron does this automatically; this endpoint is for manual testing
    and for the rare "I want to sell now" workflow."""
    n = await holdings_svc.settle_t1(uid)
    return {"success": True, "rows_settled": n}


# ── RMS preview ──────────────────────────────────────────────────────


@router.post("/rms/check")
async def rms_preview(payload: dict = Body(...),
                       uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Dry-run the BRD 4.5.1 10-step pre-trade chain without persisting
    or placing the order. Returns the full step trace so the UI can
    surface every check + reason before the user confirms.

    Body shape mirrors ``/api/equity/order``. ``ltp`` is fetched live if
    omitted so the UI can preview from just symbol/side/qty/product.
    """
    symbol = (payload.get("symbol") or "").strip().upper()
    side = (payload.get("side") or "").upper()
    qty = int(payload.get("qty") or 0)
    if not symbol or side not in ("BUY", "SELL") or qty <= 0:
        raise ValidationError("symbol + side(BUY|SELL) + qty>0 required")
    product = (payload.get("product") or "CNC").upper()
    order_type = (payload.get("order_type") or "MARKET").upper()
    price = float(payload["price"]) if payload.get("price") else None
    ltp = payload.get("ltp")
    if ltp is None:
        try:
            quote = await samco3.get_quote(symbol)
            ltp = float(quote.get("ltp") or 0)
        except Exception as e:  # noqa: BLE001
            raise AppError(f"quote fetch failed: {e}", status_code=502)
    segment = ("equity_etf" if symbol.endswith("ETF") or symbol.startswith("ETF")
               else ("equity_mis" if product == "MIS" else "equity_cash"))
    with using_uid(uid):
        result = await rms_svc.check_order(rms_svc.OrderIntent(
            uid=uid, symbol=symbol, side=side, qty=qty,
            segment=segment, product=product, order_type=order_type,
            price=price, ltp=float(ltp),
            exchange=payload.get("exchange") or "NSE",
            strategy_id=payload.get("strategy_id"),
        ), audit=False)
    return {"success": True, **result.as_dict()}
