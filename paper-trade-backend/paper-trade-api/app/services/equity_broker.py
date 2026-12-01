"""Equity Cash + ETF paper broker — BRD 4.3 + 4.4 + Phase 1 MVP segment.

Routes:
  CNC buy  → ``holdings.add_buy``  (T+1 settlement)
  CNC sell → ``holdings.reduce_for_sell``
  MIS buy  → ``paper_broker.open_position`` (existing F&O path, repurposed)
  MIS sell → ``paper_broker.close_position`` or short-side open

Fill simulation:
  MARKET order → next-tick LTP from samco3 + configurable slippage
  LIMIT order  → fill at limit if LTP touches it (best-effort one-shot
                 simulation; real queue-position modelling deferred to
                 Phase 2 per BRD section 4.3.3 "realism mode")

Margin model (BRD 4.5.4): CNC requires full cash. MIS leverage uses the
``trading.equity_mis_leverage`` config (default 5x — Samco-typical).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog

from . import holdings as holdings_svc
from . import rms as rms_svc
from . import samco3
from app.database import client as db
from app.repositories import audit as audit_repo
from app.repositories import users as users_data
from .user_context import require_uid

log = structlog.get_logger("equity-broker")


# ── Config knobs ──────────────────────────────────────────────────────


EQUITY_SLIPPAGE_PCT = 0.05   # 0.05 % for liquid equity (BRD default)
DEFAULT_MIS_LEVERAGE = 5.0   # used when no explicit override exists


# ── Order placement ───────────────────────────────────────────────────


class EquityOrderError(RuntimeError):
    """Order rejected — pre-trade RMS, insufficient funds, bad params."""


async def place_order(
    *, symbol: str, side: str, qty: int,
    product: str = "CNC",                # CNC | MIS
    order_type: str = "MARKET",          # MARKET | LIMIT
    price: float | None = None,          # LIMIT price (required for LIMIT)
    exchange: str = "NSE",
    strategy_id: int | None = None,
    validity: str = "DAY",
    generator: str | None = None,
    thesis: str | None = None,
) -> dict[str, Any]:
    """Place an equity order in paper-trade. Validates inputs, fetches
    a live LTP via samco3, simulates the fill, persists the order +
    routes the result to holdings or positions per ``product``.

    Returns ``{order_number, fill_price, holding | position, ...}``.
    Raises ``EquityOrderError`` on rejection.
    """
    uid = require_uid()
    user_id = await users_data.ensure_user(uid)

    # ── Validate inputs ───────────────────────────────────────────────
    side = (side or "").upper()
    product = (product or "CNC").upper()
    order_type = (order_type or "MARKET").upper()
    if side not in ("BUY", "SELL"):
        raise EquityOrderError("side must be BUY or SELL")
    if product not in ("CNC", "MIS"):
        raise EquityOrderError("product must be CNC or MIS")
    if order_type not in ("MARKET", "LIMIT"):
        raise EquityOrderError("order_type must be MARKET or LIMIT")
    if not symbol or qty <= 0:
        raise EquityOrderError("symbol + qty>0 required")
    if order_type == "LIMIT" and (price is None or price <= 0):
        raise EquityOrderError("price required for LIMIT")

    # ── Resolve symbol → token + live LTP ────────────────────────────
    quote = await samco3.get_quote(symbol)
    ltp = float(quote.get("ltp") or 0)
    token = quote.get("token")
    if ltp <= 0 or not token:
        raise EquityOrderError(f"no live quote for {symbol}")

    # ── RMS pre-trade chain (BRD 4.5.1) ───────────────────────────────
    # 10 steps in order. First hard-fail halts placement. Audit-logged.
    segment = "equity_etf" if symbol.endswith("ETF") or symbol.startswith("ETF") \
        else ("equity_mis" if product == "MIS" else "equity_cash")
    rms_check = await rms_svc.check_order(rms_svc.OrderIntent(
        uid=uid, symbol=symbol, side=side, qty=int(qty),
        segment=segment, product=product, order_type=order_type,
        price=(float(price) if price else None), ltp=ltp,
        exchange=exchange, strategy_id=strategy_id,
    ))
    if not rms_check.ok:
        # Surface the failure code in the message so callers (API + UI)
        # can branch on the structured reason while the message stays
        # human-readable.
        raise EquityOrderError(
            f"RMS step {rms_check.failed_step} ({rms_check.failed_code}): "
            f"{rms_check.failed_reason}")

    # ── Fill simulation ───────────────────────────────────────────────
    if order_type == "MARKET":
        slip = (1 + EQUITY_SLIPPAGE_PCT / 100) if side == "BUY" \
                else (1 - EQUITY_SLIPPAGE_PCT / 100)
        fill_price = round(ltp * slip, 2)
    else:  # LIMIT
        # One-shot fill: BUY limit fills if LTP <= price; SELL if LTP >= price.
        # RMS step 9 already rejected anything outside the circuit; here we
        # additionally require touch-the-line so the fill is realistic in
        # Phase 1. Open-order book + later-tick fills is Phase 2.
        if side == "BUY" and ltp > price:                # type: ignore[operator]
            raise EquityOrderError(
                f"LIMIT BUY price ₹{price} below LTP ₹{ltp:.2f} — would queue; "
                f"open-order book is Phase 2 (BRD 4.3.3)")
        if side == "SELL" and ltp < price:               # type: ignore[operator]
            raise EquityOrderError(
                f"LIMIT SELL price ₹{price} above LTP ₹{ltp:.2f} — would queue")
        fill_price = float(price)

    trade_value = qty * fill_price
    margin_required = trade_value if product == "CNC" \
                       else round(trade_value / DEFAULT_MIS_LEVERAGE, 2)

    # ── Persist order row ─────────────────────────────────────────────
    order_number = f"PAPER_EQ_{int(datetime.now(timezone.utc).timestamp() * 1000)}"
    await db.execute(
        """INSERT INTO paper_orders
             (user_id, strategy_id, order_number, symbol, exchange, side, qty,
              requested_price, ref_ltp, resolved_symbol, fill_price,
              order_type, product, status_message, paper, raw_json, created_at)
           VALUES (:uid, :sid, :oid, :sym, :exc, :side, :qty, :rp, :ltp,
                   :rs, :fp, :ot, :prod, 'FILLED', 1, NULL, :now)""",
        {
            "uid": user_id, "sid": strategy_id,
            "oid": order_number, "sym": symbol, "exc": exchange,
            "side": side, "qty": int(qty),
            "rp": float(price) if price else None,
            "ltp": ltp, "rs": token, "fp": fill_price,
            "ot": order_type, "prod": product,
            "now": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        },
    )
    order_row = await db.query_one(
        "SELECT id FROM paper_orders WHERE order_number = :o", {"o": order_number})
    order_id = int(order_row["id"]) if order_row else None

    # ── Route fill ────────────────────────────────────────────────────
    holding = position = None
    if product == "CNC":
        if side == "BUY":
            holding = await holdings_svc.add_buy(
                uid=uid, strategy_id=strategy_id,
                symbol=symbol, token=token, exchange=exchange,
                qty=qty, price=fill_price, paper_order_id=order_id,
            )
        else:
            holding = await holdings_svc.reduce_for_sell(
                uid=uid, symbol=symbol, qty=qty,
                price=fill_price, paper_order_id=order_id,
            )
    else:  # MIS — open intraday position; reuse the existing paper_broker path
        from . import paper_broker
        position = await paper_broker.open_position(
            symbol=symbol, exchange=exchange, product="MIS",
            side=side, qty=qty, entry_price=fill_price,
            order_id=order_number,
            thesis=thesis or f"manual equity MIS {side}",
            strategy_id=strategy_id,
            # GENERATOR MUST TRAVEL (2026-09-28). monitor resolves exit geometry
            # from the generator tag; a position that arrives with generator=NULL
            # is UNLISTED and inherits a stop capped at MAX_INHERITED_SL_PCT
            # (15%). On a Rs 1.6L equity position that is Rs 24,000 of risk. So
            # registering "orb-equity" in _GENERATOR_EXITS is worthless unless
            # the tag actually reaches the row — this parameter is what makes the
            # registered geometry real rather than decorative.
            generator=generator,
        )

        # REGISTER THE POSITION WITH THE EXIT MONITOR (2026-09-29).
        #
        # THIS WAS MISSING ENTIRELY, and it is why the equity strategy ran
        # without a stop. `open_position` creates the position row; the thing
        # that creates the `active_trade_monitors` row — the only row the exit
        # loop reads — is `monitor.register_trade`, which the OPTIONS path calls
        # from entry.py and this path never called at all.
        #
        # Measured 2026-09-29, the three orb-equity trades taken that morning:
        #   active_trade_monitors rows for orb-equity ......... 0
        #   paper_trades.sl / .target ......................... 0.00 / 0.00
        #   RAMCOCEM SELL 824.79 -> 850.63 = +3.13% against a 0.5% stop,
        #   exited only by the blanket 15:10 MIS cutoff, -Rs 3,933 on a
        #   Rs 600 risk budget — 6.5x, because nothing was watching.
        #
        # Passing the generator (the 2026-09-28 fix above) made the geometry
        # RESOLVABLE. This makes it ENFORCED. Both are needed; the first one
        # alone is what "decorative" meant.
        #
        # register_trade reads the uid from the task-local context rather than
        # an argument, so the bind is explicit here — a background job that
        # forgot it would raise instead of silently registering to nobody.
        try:
            from . import monitor as _monitor
            from .user_context import using_uid as _using_uid
            with _using_uid(uid):
                await _monitor.register_trade(
                    symbol=symbol, exchange=exchange, product="MIS",
                    side=side, qty=qty, entry_price=fill_price,
                    order_id=order_number,
                    thesis=thesis or f"equity MIS {side}",
                    generator=generator,
                )
        except Exception as e:  # noqa: BLE001
            # A fill that cannot be registered is a position with no stop. Say
            # so at ERROR: this is the exact silence that hid the bug above.
            log.error("equity_monitor_register_failed", symbol=symbol,
                      side=side, qty=qty, order=order_number, err=str(e)[:160],
                      detail="position is OPEN with NO stop — the exit loop "
                             "cannot see it")

    await audit_repo.write(
        action="equity.order_filled", user_id=user_id,
        target_type="paper_order", target_id=order_id,
        details={"symbol": symbol, "side": side, "qty": qty,
                 "product": product, "fill_price": fill_price,
                 "strategy_id": strategy_id},
    )
    return {
        # Provide both camelCase (matches paper_broker, used by frontend
        # TypeScript types) and snake_case (legacy callers).
        "orderNumber": order_number, "order_number": order_number,
        "order_id": order_id,
        "status": "PAPER_FILLED",
        "symbol": symbol, "side": side, "qty": qty,
        "product": product, "order_type": order_type,
        "ltp_at_submit": ltp,
        "fillPrice": fill_price, "fill_price": fill_price,
        "trade_value": round(trade_value, 2),
        "margin_required": margin_required,
        "holding": holding, "position": position,
    }
