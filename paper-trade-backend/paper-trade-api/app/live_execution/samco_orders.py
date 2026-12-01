"""Real Samco order placement via the Trade API, authenticated with the
user's pasted access token (broker_token). This is the ONLY function that
can send a real order. Every safety gate is re-checked here so it is safe
even if a caller forgets one.
"""
from __future__ import annotations

from typing import Any

import httpx
import structlog

from . import broker_token, config

log = structlog.get_logger("live_execution")


class LiveOrderError(RuntimeError):
    """Raised when a real order cannot be safely placed."""


# Samco Trade-API uses short order-type codes, not MARKET/LIMIT.
_ORDER_TYPE = {"MARKET": "MKT", "MKT": "MKT", "LIMIT": "L", "L": "L",
               "SL": "SL", "SL-M": "SL-M", "SLM": "SL-M"}


def _order_body(*, symbol: str, exchange: str, side: str, qty: int,
                price: float | None, order_type: str, product: str,
                validity: str, extra: dict[str, Any]) -> dict[str, Any]:
    """Samco Trade-API /order/placeOrder body (V3.2). ``symbol`` is the
    ScripMaster ``tradingSymbol`` (e.g. RELIANCE-EQ, NIFTY24JUL...CE)."""
    ot = _ORDER_TYPE.get(order_type.upper(), order_type.upper())
    body: dict[str, Any] = {
        "symbolName": symbol,
        "exchange": exchange.upper(),            # NSE / BSE / NFO / BFO / MCX / CDS
        "transactionType": side.upper(),         # BUY / SELL
        "orderType": ot,                          # MKT / L / SL / SL-M
        "quantity": str(int(qty)),
        "disclosedQuantity": "0",
        "price": str(price) if price is not None else "0",   # "0" for market
        "priceType": "LTP",
        "marketProtection": "--",
        "productType": product.upper(),          # MIS / CNC / NRML / BO / CO
        "orderValidity": validity.upper(),       # DAY / IOC
        "afterMarketOrderFlag": "NO",
    }
    body.update(extra or {})
    return body


async def place_order(uid: str, *, symbol: str, exchange: str, side: str,
                      qty: int, price: float | None = None,
                      order_type: str = "MARKET", product: str = "MIS",
                      validity: str = "DAY", **extra: Any) -> dict[str, Any]:
    """Place a REAL order. Refuses unless every safety gate is satisfied.
    Returns {ok, live, dryRun?, orderId?, status?, raw?}."""
    # 1) Master switch — hard stop.
    if not config.master_enabled():
        raise LiveOrderError("live execution is OFF (ITB_LIVE_EXECUTION_ENABLED=0)")

    body = _order_body(symbol=symbol, exchange=exchange, side=side, qty=qty,
                       price=price, order_type=order_type, product=product,
                       validity=validity, extra=extra)

    # 2) Dry-run — log the intended order and return WITHOUT sending.
    if config.DRY_RUN:
        log.warning("LIVE_ORDER_DRYRUN", uid=uid, order=body)
        return {"ok": True, "live": False, "dryRun": True, "order": body}

    # 3) The user's broker token must be connected — no token, no order.
    token = await broker_token.get_token(uid)
    if not token:
        raise LiveOrderError("no Samco Trade-API token connected — paste your "
                             "access token to enable live orders")
    if not config.order_api_configured():
        raise LiveOrderError("order endpoint not configured (ITB_SAMCO_ORDER_URL)")

    # 4) Send it — direct to Samco, OR via the relay (a VM with a Samco-
    # registered fixed IP) when ITB_SAMCO_ORDER_RELAY is set.
    via = "relay" if config.ORDER_RELAY_URL else "direct"
    log.warning("LIVE_ORDER_SEND", uid=uid, symbol=symbol, side=side, qty=qty,
                order_type=order_type, product=product, price=price, via=via)
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            if config.ORDER_RELAY_URL:
                rr = await client.post(
                    config.ORDER_RELAY_URL,
                    headers={"Content-Type": "application/json",
                             "X-Relay-Secret": config.ORDER_RELAY_SECRET},
                    json={"token": token, "body": body})
                if rr.status_code >= 400:
                    raise LiveOrderError(f"relay HTTP {rr.status_code}: {rr.text[:200]}")
                wrapped = rr.json()
                import json as _json
                data = _json.loads(wrapped.get("body") or "{}")
                if int(wrapped.get("status_code", 0)) >= 400:
                    raise LiveOrderError(f"broker HTTP {wrapped['status_code']}: "
                                         f"{data.get('statusMessage') or str(data)[:200]}")
            else:
                r = await client.post(
                    config.ORDER_URL,
                    headers={"Content-Type": "application/json", "Accept": "application/json",
                             config.ORDER_TOKEN_HEADER: token},
                    json=body)
                if r.status_code >= 400:
                    raise LiveOrderError(f"broker HTTP {r.status_code}: {r.text[:200]}")
                data = r.json()
    except LiveOrderError:
        raise
    except Exception as e:  # noqa: BLE001
        log.error("LIVE_ORDER_FAILED", uid=uid, symbol=symbol, err=str(e)[:200])
        raise LiveOrderError(f"order request failed: {str(e)[:200]}") from e

    # Samco returns statusMessage/orderNumber; surface generically.
    status = str(data.get("status") or data.get("statusMessage") or "").upper()
    if status and "FAIL" in status:
        raise LiveOrderError(f"broker rejected order: {data.get('statusMessage')}")
    log.warning("LIVE_ORDER_ACK", uid=uid, symbol=symbol,
                order_id=data.get("orderNumber") or data.get("orderId"))
    return {"ok": True, "live": True,
            "orderId": data.get("orderNumber") or data.get("orderId"),
            "status": status or "OK", "raw": data}
