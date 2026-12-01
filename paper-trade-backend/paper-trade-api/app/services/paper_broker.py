"""
Paper broker — virtual order placement + position bookkeeping.
Python port of `src/core/paper-broker.js`.

No real broker is ever called for orders. Slippage is applied symmetrically
(BUY pays above LTP, SELL gets below). Buying-power gate replicated for
parity with feedback_buying_power_required.md (Standing Directive 2026-05-05).
"""

from __future__ import annotations

import os
import random
import string
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

_IST_TZ = ZoneInfo("Asia/Kolkata")


def _opened_prior_ist_day(entry_time: Any) -> bool:
    """True ONLY if a position is confirmed to have opened on an EARLIER IST
    day (the strict no-overnight-F&O rule, 2026-07-07). entry_time is UTC-naive
    or an ISO string (positions repo).

    Fail SAFE: if the age can't be determined (missing/unparseable), return
    False so TODAY's live trades are NEVER closed by mistake — only a
    confirmed prior-day date triggers a close."""
    et = entry_time
    if isinstance(et, str):
        try:
            et = datetime.fromisoformat(et.replace("Z", "").strip())
        except ValueError:
            return False
    if not isinstance(et, datetime):
        return False
    if et.tzinfo is None:
        et = et.replace(tzinfo=timezone.utc)      # stored UTC-naive
    return et.astimezone(_IST_TZ).date() < datetime.now(_IST_TZ).date()

from . import samco3
from . import samco_auth  # noqa: F401  (kept so import-graph mirrors Node)
from app.repositories import positions as positions_data
from app.repositories import corpus as corpus_data
from .user_context import require_uid

# Generators whose positions manage their own exits: never adopted by
# monitor.auto_register_positions, never flattened by square_off_all (the
# 15:10 MIS cutoff and the 15:25 sweep). Defined here, not in monitor.py,
# because monitor imports this module. See expiry_rocket.py and
# cas_settlement.py.
SELF_MANAGED_GENERATORS = frozenset({"expiry-rocket", "cas-settle"})
from config.config_context import config

log = structlog.get_logger("paper-broker")

SLIPPAGE_PCT = config.trading.paper_slippage_pct / 100
SELL_MARGIN_MULT = config.trading.sell_margin_mult


ALLOWED_EXIT_REASONS = {
    "PROVE_IT_EXIT", # (2026-09-21) bounce-news trade had 30+ min, never cleared
                     # +3%, and went red — closed before the full stop. See
                     # exit_experiment.prove_it_due. Kept distinct from TIME_STOP,
                     # whose rows are the failed 10-Aug rule.
    "SL_HIT",        # hard SL hit before trail armed
    "BREAKEVEN_HIT", # breakeven-ratcheted stop hit (SL had been raised to
                     # ~entry after a +TRIGGER run) — a PROTECTED flat exit,
                     # not a stop-out. Kept distinct from SL_HIT because the
                     # SL_HIT label gates re-entry, pauses a side after 3, and
                     # feeds the analyst's dominant-loss-bucket lesson.
    "TRAIL_HIT",     # trailing SL hit after trail armed (locks profit)
    "TARGET_HIT",    # initial target hit
    "EXPIRY_SETTLED",  # expiry-rocket index option held to settlement (2026-10-06)
    "ROCKET_LOCK",     # expiry-rocket ratchet (two-thirds of peak) hit — kept apart from TRAIL_HIT stats
    "PROP_LOCK",       # proportional lock (keep a fraction of the peak gain) bound — MCX paper A/B, 2026-11-17
    "KILL_ALL",      # manual / kill-switch
    "EOD_SQUAREOFF", # 15:10 IST cron
    "GHOST_FLUSH",   # monitor cleanup of orphan trades
    "CLOSED_BY_BROKER",
    "DAY_PEAK_LOCK", # day-peak P&L lock tripped — squares off profitable
                     # legs to preserve the bleed-off; losers keep running
                     # on their own SL. See app/services/day_peak_lock.py.
    "DAY_PROFIT_LOCK",   # daily profit target banked (day_profit_lock.py) —
                         # was missing from this list, so the lock's closes
                         # would have raised at trip time (caught 2026-07-03).
    "DAY_LOSS_LOCK",     # daily max loss hit — book flattened (day_loss_lock.py)
    "MCX_EOD_SQUAREOFF", # 23:25 IST MCX-only sweep before commodity close
    "TIME_STOP",         # Rule removed 2026-08-10 (see monitor.py). The label
                         # stays accepted because six closed trades already carry
                         # it — refusing a reason present in the data would break
                         # replay and reporting over that day.
    "STALE_SQUAREOFF",   # startup/pre-open recovery of positions carried over
                         # from a prior IST day (eod.squareoff_stale_positions)
    "MIS_CUTOFF_1515",   # 15:15 IST MIS-only cutoff (eod.squareoff_mis_cutoff
                         # passes this; also missing here until 2026-07-03)
    "MIS_CUTOFF_1510",   # 15:10 IST — the SAME cutoff after the 2026-08-05 move.
                         # The cron time was renamed into the label (1515 → 1510)
                         # in eod.py and NOT here, so from 05-Aug every MIS
                         # cutoff raised instead of closing and NFO positions
                         # carried to the next morning's stale sweep. See
                         # _EXIT_REASON_PREFIXES below — the reason a TIME is
                         # baked into an exit label at all is the actual defect.
    "LADDER_LOCK",   # the ratchet ladder's locked stop was hit — a PROFITABLE
                     # exit at a rung (+10% and up), not a stop-out. Kept
                     # distinct from BREAKEVEN_HIT and TRAIL_HIT for the same
                     # reason those are distinct from SL_HIT: the label gates
                     # re-entry and feeds the loss-bucket analysis, and filing
                     # a locked-in win under a loss label poisons both.
                     #
                     # MISSING HERE UNTIL 2026-08-19, and it was not cosmetic.
                     # close_position() rejected it, so a full ladder exit
                     # raised instead of closing and the position stayed open —
                     # and the exit loop simply retried it on the next tick.
                     # 347 stop_exit / 347 exit_failed pairs in a two-minute
                     # window, ~20 distinct positions in the loop, one of them
                     # (NAUKRIAUG261360PE) with the market at 12.55 against a
                     # locked stop of 21.35.
                     #
                     # OPEN QUESTION: paper_trades still holds LADDER_LOCK rows
                     # dated 17- and 18-Aug (22 and 11 of them), which this
                     # list should have made impossible. The partial-book path
                     # was the obvious suspect and is not it — monitor's call
                     # site passes the literal "PARTIAL_TARGET". Their origin
                     # is unconfirmed; treat that bucket's history as suspect
                     # until it is. No position was stranded across a day: on
                     # 19-Aug every open paper position had entered that day.
                     # DAY_PROFIT_LOCK and MIS_CUTOFF_1515 were both added
                     # after the identical failure; test_exit_reasons_allowed
                     # now fails the build instead of the exit.
    "INDEX_REVERSAL", # NIFTY moved strongly against this position's
                      # direction since open — bail before per-trade SL
                      # fires. See monitor._tick_for_uid index-reversal
                      # detector. Per-position decision, not portfolio.
}


def _new_order_id() -> str:
    rnd = "".join(random.choices(string.ascii_uppercase + string.digits, k=5))
    return f"PAPER_{int(time.time() * 1000)}_{rnd}"


# ── Placeorder + open + close ───────────────────────────────────────────

async def place_order(*, symbol: str, exchange: str = "NFO", side: str, qty: int,
                      price: float | None = None, order_type: str = "LIMIT",
                      product: str = "MIS", opening: bool = False,
                      settle_price: float | None = None) -> dict[str, Any]:
    uid = require_uid()
    if not symbol or not side or not qty:
        raise ValueError("symbol, side, qty required")

    ltp = 0.0
    q_high = q_low = 0.0
    resolved: str | None = None
    if settle_price is not None and not opening:
        # Settlement at a KNOWN historical price (e.g. the scheduled square-off
        # minute a downtime missed) — never re-quote "now" for it.
        fill_price = round(float(settle_price), 2)
        order_number = _new_order_id()
        await positions_data.append_order(uid, {
            "orderNumber": order_number, "symbol": symbol, "exchange": exchange,
            "side": side, "qty": qty, "requestedPrice": float(settle_price), "refLtp": 0.0,
            "resolvedSymbol": None, "fillPrice": fill_price, "orderType": "SETTLE",
            "product": product, "statusMessage": "PAPER_SETTLED"})
        log.info("paper_fill", side=side, qty=qty, symbol=symbol, fill=fill_price,
                 ltp=0.0, price_src="settle", resolved=None)
        return {"orderNumber": order_number, "statusMessage": "PAPER_SETTLED", "paper": True,
                "fillPrice": fill_price, "refLtp": 0.0, "resolvedSymbol": None}
    try:
        # Legacy option-symbol → Samco 3.0 token (cached after first hit
        # since contract tokens are stable). Then one cheap quote call.
        # MCX options are stored as tokens already ("586228_MFO");
        # resolve_option_token returns None for them, so every MCX fill used
        # to price from the caller's limit (ltp=0, price_src=limit).
        tok = (symbol if "_" in symbol
               else await samco3.resolve_option_token(symbol))
        if tok:
            q = await samco3.get_quote(tok)
            ltp = float(q.get("ltp") or 0)
            q_high = float(q.get("high") or 0)
            q_low = float(q.get("low") or 0)
            resolved = tok
    except Exception as e:
        log.warning("quote_fetch_failed", symbol=symbol, err=str(e))

    # Resolve the reference price the fill uses. Live quote is always
    # preferred. For option symbols Samco refuses to quote (deep-OTM /
    # post-expiry / illiquid contracts) fall back to intrinsic value
    # from the underlying spot — this matches what refresh_ltps does, so
    # the entry can't disagree with the displayed LTP by orders of
    # magnitude. Only LIMIT orders honour the caller's price hint;
    # MARKET orders must never fill at a stale caller-supplied price
    # (signals pass `s.entry` which can be minutes old).
    src = "live" if ltp > 0 else None
    ref_price = ltp
    if ref_price <= 0:
        try:
            est = await _intrinsic_value_for(symbol)
            if est > 0:
                ref_price = est
                src = "intrinsic"
        except Exception:
            pass
    if ref_price <= 0 and order_type.upper() == "LIMIT" and price:
        ref_price = float(price)
        src = "limit"
    if ref_price <= 0:
        raise ValueError(f"no quotable price for {symbol} (live + intrinsic both unavailable)")

    # OPENING FILLS NEED A REAL PRICE (2026-11-19). The fallbacks above exist so
    # an EXIT can always complete — a stranded position is worse than an
    # approximate exit price. An ENTRY has no such excuse: on 19-Nov AB10003's
    # dead login 401'd every quote, the fill fell through to the caller's limit
    # (a frozen-chain premium) and booked FINNIFTY 27900PE at 140 while it traded
    # 208-220 — +₹30k of profit that never existed. Entries now fill on a live
    # quote only, and that quote must sit inside its own day range.
    if opening:
        refuse = None
        if src != "live":
            refuse = f"no live quote for {symbol} (price source {src}) — entry not filled"
        elif q_high > 0 and q_low > 0 and not (q_low * 0.98 <= ltp <= q_high * 1.02):
            refuse = (f"quote {ltp} outside {symbol} day range {q_low}-{q_high} — "
                      f"entry not filled")
        if refuse:
            log.warning("paper_entry_fill_refused", symbol=symbol, side=side,
                        ltp=ltp, price_src=src, day_low=q_low, day_high=q_high,
                        requested=price)
            return {"statusMessage": refuse, "paper": True}

    slip =(1 + SLIPPAGE_PCT) if side == "BUY" else (1 - SLIPPAGE_PCT)
    fill_price = round(ref_price * slip, 2)
    order_number = _new_order_id()

    await positions_data.append_order(uid, {
        "orderNumber": order_number,
        "symbol": symbol, "exchange": exchange, "side": side, "qty": qty,
        "requestedPrice": float(price) if price is not None else None,
        "refLtp": ltp, "resolvedSymbol": resolved,
        "fillPrice": fill_price,
        "orderType": order_type, "product": product,
        "statusMessage": "PAPER_FILLED",
    })
    log.info("paper_fill", side=side, qty=qty, symbol=symbol,
             fill=fill_price, ltp=ltp, price_src=src, resolved=resolved)
    return {
        "orderNumber": order_number, "statusMessage": "PAPER_FILLED",
        "paper": True, "fillPrice": fill_price,
        "refLtp": ltp, "resolvedSymbol": resolved,
    }


async def is_contract_open(symbol: str) -> bool:
    """True if the user already holds an OPEN paper position in this EXACT
    contract. Basis of the strict no-re-entry rule (2026-07-24): one open
    position per contract — the same contract is never re-entered, scaled, or
    averaged, in paper or live. Match is on the full contract symbol, so
    CRUDEOIL vs CRUDEOILM (mini) and different strikes/expiries are distinct."""
    uid = require_uid()
    open_list = await positions_data.list_open(uid)
    return any(p["symbol"] == symbol for p in open_list)


async def open_position(*, symbol: str, exchange: str = "NFO", product: str = "MIS",
                        side: str, qty: int, entry_price: float, order_id: str,
                        thesis: str = "", meta: dict[str, Any] | None = None,
                        strategy_id: int | None = None,
                        lot_size: int | None = None,
                        conviction_pct: float | None = None,
                        generator: str | None = None) -> dict[str, Any]:
    """Insert (or average into) a paper position. Returns the position dict.

    ``strategy_id`` attributes the new position to a strategy row (BRD
    section 4.2). When omitted, the position is unattributed — left to
    accommodate any future manual-trade path that doesn't yet plug into
    the strategies framework.

    ``lot_size`` is the per-contract lot size from the signal (e.g.
    NIFTY=65, RELIANCE option=500). Stored so the UI can render
    "N lots × lotSize contracts" and analytics can talk in lots.
    """
    uid = require_uid()

    # Snapshot NIFTY changePct at the moment this position is opened.
    # The monitor's index-reversal detector compares this against the
    # live NIFTY each tick to bail when the underlying has moved
    # strongly against the position's direction (built 2026-06-01 after
    # the 2026-05-27 incident where -₹108k bled out gradually because
    # day_peak_lock never armed). Best-effort: NIFTY quote unavailable
    # → store None and the detector skips the position.
    nifty_at_entry: float | None = None
    try:
        nifty_q = await samco3.get_quote("-21")  # NIFTY 50 spot token
        nifty_at_entry = float(nifty_q.get("changePct") or 0)
    except Exception as _e:
        log.debug("nifty_snapshot_failed", symbol=symbol, err=str(_e))

    open_list = await positions_data.list_open(uid)
    existing = next((p for p in open_list if p["symbol"] == symbol), None)
    if existing:
        # STRICT no-re-entry (2026-07-24): ONE open position per contract.
        # Previously this AVERAGED IN (weighted-avg + SCALE_REPLACE), which
        # silently rebuilt duplicate exposure in the same contract (this is how
        # many overlapping CRUDEOIL/CRUDEOILM PE rows accumulated). The rule now
        # forbids re-entering a contract that is already open — in paper AND live.
        # This is the un-bypassable backstop; entry callers also reject early (see
        # entry.place_entry / _place_future_entry / orchestration.executor). We do
        # NOT insert or scale here, so no duplicate/averaged row can ever be
        # created — the existing position is returned unchanged.
        log.warning("duplicate_contract_blocked", symbol=symbol, side=side, qty=qty,
                    existing_id=existing["id"], existing_qty=existing["qty"], path="open_position")
        return existing

    pos = {
        "id": order_id, "symbol": symbol, "exchange": exchange, "product": product,
        "side": side, "qty": qty, "entry": entry_price,
        "ltp": entry_price, "unrealised": 0.0,
        "thesis": thesis, "meta": meta or {},
        "status": "OPEN",
        "strategy_id": strategy_id,
        "lot_size": lot_size,
        "nifty_chg_pct_at_entry": nifty_at_entry,
        # Per-generator attribution (2026-08-03). Everything pools into a single
        # strategy_id, so a losing generator hides inside a winning strategy —
        # index-trend lost ₹49,510 unnoticed inside "Agentic Bounce + News".
        # Storing conviction alongside also makes the calibration check possible:
        # if conviction 90 doesn't win more often than 60, the number is noise.
        # That check was what would have caught the index-trend bug months ago,
        # and it was impossible because conviction was never persisted on a trade.
        "conviction_pct": conviction_pct,
        "generator": generator,
    }
    await positions_data.insert_position(uid, pos)
    log.info("paper_open", symbol=symbol, side=side, qty=qty,
             lots=(qty // lot_size if lot_size else None),
             lot_size=lot_size, entry=entry_price, strategy_id=strategy_id,
             nifty_at_entry=nifty_at_entry)
    return pos


# A LABEL MUST NEVER STRAND A POSITION (2026-09-01).
#
# This whitelist has now blocked a real square-off FOUR times — DAY_PROFIT_LOCK
# (03-Jul), MIS_CUTOFF_1515 (03-Jul), LADDER_LOCK (19-Aug), MIS_CUTOFF_1510
# (05-Aug → found 01-Sep, by which point every MIS cutoff had silently failed
# for four weeks and NFO positions were carrying overnight to the stale sweep).
#
# The pattern is always identical: an exit label is a free-form string written
# in one module and validated in another, so any rename breaks the close. The
# gate is worth keeping — it stops junk labels polluting the exit-reason stats
# that gate re-entry and feed the analyst — but it must not be able to LEAVE A
# POSITION OPEN. Flattening beats labelling.
#
# Two structural defences, so the next rename is harmless:
#   1. FAMILY PREFIXES — a label that is clearly a member of a known family
#      (MIS_CUTOFF_*, EOD_*, MCX_EOD_*) is accepted on sight. Baking a clock
#      time into a label guarantees it changes when the cron moves.
#   2. FAIL SAFE, NOT CLOSED — an unrecognised reason no longer raises. It is
#      mapped to EOD_SQUAREOFF, logged at ERROR with the original, and the
#      position CLOSES. A wrong label costs one mislabelled row in the stats;
#      a raise costs an unmanaged overnight position, which on 31-Aug was
#      -Rs 298,153 in a single night.
_EXIT_REASON_PREFIXES = ("MIS_CUTOFF_", "EOD_", "MCX_EOD_")


def _normalise_exit_reason(symbol: str, reason: str) -> str:
    """Return an ACCEPTED exit reason, never raising. See the note above."""
    if reason in ALLOWED_EXIT_REASONS:
        return reason
    if any(reason.startswith(p) for p in _EXIT_REASON_PREFIXES):
        log.warning("exit_reason_accepted_by_family", symbol=symbol, reason=reason,
                    detail="not in ALLOWED_EXIT_REASONS but matches a known "
                           "family prefix — add it to the set")
        return reason
    log.error("exit_reason_unknown_forcing_close", symbol=symbol, reason=reason,
              substituted="EOD_SQUAREOFF",
              detail="unrecognised exit label — closing anyway under "
                     "EOD_SQUAREOFF. A label must never leave a position open. "
                     "Add the real label to ALLOWED_EXIT_REASONS.")
    return "EOD_SQUAREOFF"


async def close_position(symbol: str, reason: str,
                         settle_price: float | None = None) -> dict[str, Any]:
    """Square a paper position. Only system-driven reasons are allowed.
    `settle_price` books the exit at a known price instead of quoting now."""
    reason = _normalise_exit_reason(symbol, reason)
    uid = require_uid()
    open_list = await positions_data.list_open(uid)
    pos = next((p for p in open_list if p["symbol"] == symbol), None)
    if not pos:
        raise ValueError(f"no open paper position for {symbol}")

    exit_side = "SELL" if pos["side"] == "BUY" else "BUY"
    order = await place_order(
        symbol=pos["symbol"], exchange=pos["exchange"], product=pos["product"],
        side=exit_side, qty=pos["qty"],
        price=pos.get("ltp") or pos["entry"], order_type="LIMIT",
        settle_price=settle_price,
    )
    closed = await positions_data.close_position(
        uid, pos["id"], order["fillPrice"], reason,
    )
    if closed:
        try:
            await corpus_data.apply_realised_pnl(uid, float(closed["pnl"]))
        except Exception as e:
            log.error("corpus_update_failed", err=str(e))
        log.info("paper_close", symbol=symbol, reason=reason,
                 exit=order["fillPrice"], pnl=closed["pnl"])
    return closed or {}


async def partial_close_position(symbol: str, close_qty: int,
                                 reason: str = "PARTIAL_TARGET",
                                 price: float | None = None) -> dict[str, Any]:
    """Book ``close_qty`` of an open paper position (partial profit-take) and
    leave the remainder open. Applies the booked realised P&L to corpus."""
    uid = require_uid()
    open_list = await positions_data.list_open(uid)
    pos = next((p for p in open_list if p["symbol"] == symbol), None)
    if not pos:
        return {}
    exit_side = "SELL" if pos["side"] == "BUY" else "BUY"
    px = float(price or pos.get("ltp") or pos["entry"])
    order = await place_order(
        symbol=pos["symbol"], exchange=pos["exchange"], product=pos["product"],
        side=exit_side, qty=int(close_qty), price=px, order_type="LIMIT",
    )
    booked = await positions_data.partial_close(
        uid, pos["id"], int(close_qty), order["fillPrice"], reason,
    )
    if booked:
        try:
            await corpus_data.apply_realised_pnl(uid, float(booked["pnl"]))
        except Exception as e:
            log.error("corpus_update_failed", err=str(e))
        log.info("paper_partial_close", symbol=symbol, qty=close_qty,
                 exit=order["fillPrice"], pnl=booked["pnl"],
                 remaining=booked["remaining"], reason=reason)
    return booked or {}


# ── Buying-power gate ───────────────────────────────────────────────────

async def get_available_cash() -> dict[str, Any]:
    """Replicates Node `paper-broker.getAvailableCash()`."""
    uid = require_uid()
    return await positions_data.get_available_cash(uid)


def trade_cost_for(*, side: str = "BUY", qty: int, price: float) -> float:
    q = float(qty or 0); p = float(price or 0)
    return q * p * SELL_MARGIN_MULT if side == "SELL" else q * p


# ── Trading charges — net-of-cost P&L (2026-07-03, user directive) ──────
# Approximation of the real cost stack: flat brokerage per executed order
# (Samco-style ₹20) + statutory charges (STT, exchange txn, GST, stamp,
# SEBI) as a % of round-trip turnover. Deliberately conservative-simple:
# option STT is sell-side-only in reality, but a flat turnover % keeps the
# model explainable and errs slightly pessimistic — the 90% record should
# under-promise. Zero both envs to disable.
COST_PER_ORDER_INR = float(os.getenv("ITB_COST_PER_ORDER_INR", "20"))
STAT_CHARGES_PCT = float(os.getenv("ITB_STAT_CHARGES_PCT", "0.06"))


def trade_charges(*, qty: int, entry: float, exit_price: float,
                  orders: int = 2) -> float:
    """Total costs for one round trip: ``orders`` flat brokerages plus
    statutory % on (entry + exit) turnover."""
    turnover = (float(entry) + float(exit_price)) * float(qty or 0)
    return round(orders * COST_PER_ORDER_INR + turnover * STAT_CHARGES_PCT / 100, 2)


# ── LTP refresh + read-only ─────────────────────────────────────────────

import re as _re

# NIFTY14MAY2623550CE → ('NIFTY', '23550', 'CE')
# RELIANCEMAY26500PE → ('RELIANCE', '500', 'PE')
_OPTION_SYMBOL_RE = _re.compile(
    r"^([A-Z]+?)\d{0,2}[A-Z]{3}\d{2}(\d+)(CE|PE)$",
)


def _parse_option_symbol(symbol: str) -> tuple[str, float, str] | None:
    """Pull (underlying, strike, side) out of Samco's flat option symbol.
    Returns None for non-option symbols (equity / unknown formats)."""
    m = _OPTION_SYMBOL_RE.match(symbol or "")
    if not m:
        return None
    try:
        return m.group(1), float(m.group(2)), m.group(3)
    except (TypeError, ValueError):
        return None


async def _intrinsic_value_for(symbol: str) -> float:
    """Fallback LTP for an option Samco won't quote — usually a 0-DTE
    contract that's been retired from the quote feed but still appears
    on the user's paper position. Returns intrinsic value (no time
    premium) using the live underlying spot. Phase-1 simplification:
    near-expiry options trade close to intrinsic anyway, so this is a
    realistic floor estimate. Returns 0.0 if we can't determine."""
    parsed = _parse_option_symbol(symbol)
    if not parsed:
        return 0.0
    underlying, strike, side = parsed
    try:
        spot_q = await samco3.get_quote(underlying)
        spot = float(spot_q.get("ltp") or 0)
    except Exception:
        return 0.0
    if spot <= 0:
        return 0.0
    if side == "CE":
        return max(0.0, spot - strike)
    return max(0.0, strike - spot)


async def refresh_ltps() -> list[dict[str, Any]]:
    """Refresh LTP + unrealised on every open position via Samco 3.0.

    Three-tier LTP resolution per position:
      1. Resolve the legacy option symbol to a Samco 3.0 token, fetch
         a live quote.
      2. If Samco doesn't quote (often the case for 0-DTE / deep-OTM
         contracts), estimate intrinsic value from the underlying spot.
      3. If both fail, leave the cached value alone but mark the row
         with ``ltp_source='stale'`` so the UI can flag it.
    """
    uid = require_uid()
    open_list = await positions_data.list_open(uid)
    if not open_list:
        return []

    # Pre-resolve every position's token (process-cached), then fetch ALL
    # LTPs with one multi_quote call. Replaces the prior fan-out of N
    # parallel get_quote requests (2026-06-01 escalation — one HTTP
    # round-trip beats N+cache for any user with multiple positions).
    pos_tokens: list[tuple[dict, str | None]] = []
    for p in open_list:
        # MCX commodity futures aren't legacy option symbols — don't run them
        # through option-token resolution (it fails + spams warnings). They're
        # quoted by name in _ltp_for via the regular search path.
        if (p.get("exchange") or "").upper() == "MCX":
            pos_tokens.append((p, None))
            continue
        _sym = p["symbol"] or ""
        # Already a resolved token (e.g. index option "44620_NFO") — use it
        # directly; option-symbol parsing would fail on it and leave it stale.
        if _re.match(r"^-?\d+_[A-Z]{2,4}$", _sym):
            pos_tokens.append((p, _sym))
            continue
        try:
            tok = await samco3.resolve_option_token(_sym)
        except Exception:
            tok = None
        pos_tokens.append((p, tok))
    valid_tokens = [tok for (_, tok) in pos_tokens if tok]
    quote_by_tok: dict[str, dict] = {}
    if valid_tokens:
        try:
            rows = await samco3.multi_quote(valid_tokens)
            quote_by_tok = {(r.get("token") or ""): r for r in rows}
        except Exception:
            pass

    async def _ltp_for(p: dict[str, Any], tok: str | None) -> tuple[float, str]:
        # Returns (ltp, source) where source ∈ {'live','intrinsic','stale'}.
        # MCX futures: quote by name (CRUDEOIL → 520702_MFO) — no option parsing,
        # no intrinsic-from-spot (a future has no strike).
        if (p.get("exchange") or "").upper() == "MCX":
            try:
                # Quote the ACTIVE (non-expiring) contract — the bare-name resolve
                # grabs the front-month which may be expiring/settled (frozen LTP).
                from . import commodity_signals as _cs
                tok2 = await _cs._active_future_token(p["symbol"])
                q = await samco3.get_quote(tok2 or p["symbol"])
                live = float((q or {}).get("ltp") or 0)
                if live > 0:
                    return live, "live"
            except Exception:
                pass
            return float(p.get("ltp") or 0), "stale"
        if tok:
            q = quote_by_tok.get(tok)
            if not q:
                # Per-token miss inside the multi response — fall back to
                # a single quote so this one symbol doesn't degrade the
                # whole refresh into "intrinsic-only".
                try:
                    q = await samco3.get_quote(tok)
                except Exception:
                    q = None
            if q:
                live = float(q.get("ltp") or 0)
                if live > 0:
                    return live, "live"
        # Fall through to intrinsic-from-spot for option contracts.
        try:
            est = await _intrinsic_value_for(p["symbol"])
            if est >= 0 and _parse_option_symbol(p["symbol"]):
                return est, "intrinsic"
        except Exception:
            pass
        return 0.0, "stale"

    results = [await _ltp_for(p, tok) for (p, tok) in pos_tokens]
    refreshed: list[dict[str, Any]] = []
    for p, (ltp, source) in zip(open_list, results):
        if source == "stale":
            p["ltp_source"] = "stale"
            refreshed.append(p)
            continue
        u = ((ltp - p["entry"]) * p["qty"]) if p["side"] == "BUY" \
            else ((p["entry"] - ltp) * p["qty"])
        await positions_data.update_ltp(uid, p["id"], ltp, round(u, 2))
        p["ltp"] = round(ltp, 4)
        p["unrealised"] = round(u, 2)
        p["ltp_source"] = source
        refreshed.append(p)
    return refreshed


async def get_positions(refresh: bool = True) -> list[dict[str, Any]]:
    """Return open positions. By default refreshes LTPs from Samco so
    the response is always live — Phase-1 has no per-second monitor
    cron writing back to ``paper_positions``, so without this the
    dashboard would render whatever the DB cached when the order was
    placed. When refresh succeeds we return its result directly so the
    ``ltp_source`` annotation (live / intrinsic / stale) flows through
    to the frontend."""
    if refresh:
        try:
            refreshed = await refresh_ltps()
            if refreshed:
                # Merge cache from list_open (carries fields refresh_ltps
                # doesn't touch — sl, target, monitor flags, etc.).
                cached = await positions_data.list_open(require_uid())
                cached_by_id = {p["id"]: p for p in cached}
                merged: list[dict[str, Any]] = []
                for p in refreshed:
                    base = cached_by_id.get(p["id"], {})
                    merged.append({**base, **p})
                return merged
        except Exception:  # noqa: BLE001 — fall back to cached values
            pass
    return await positions_data.list_open(require_uid())


async def get_history(limit: int = 100) -> list[dict[str, Any]]:
    return await positions_data.get_history(require_uid(), limit=limit)


# ── Square-off-all (paper kill switch) ──────────────────────────────────

async def square_off_all(product: str | None = None,
                         reason: str = "KILL_ALL",
                         exchange: str | None = None,
                         exchanges: set[str] | None = None,
                         stale_only: bool = False,
                         settle_price_for: Any = None) -> list[dict[str, Any]]:
    """Close every open paper position. ``product`` (``MIS``/``NRML``)
    and ``exchange`` (a single exchange) filter to a subset. ``exchanges``
    (a set) restricts to positions on ANY of those exchanges — used by
    the session-aware EOD sweep so only exchanges whose session has ended
    get closed (2026-07-03: MCX was being flattened at the 15:25 equity
    close, 8h before its own 23:30 close)."""
    open_list = await get_positions()
    # SELF-MANAGED STRATEGIES ARE EXEMPT (2026-10-06). The 15:10 MIS cutoff and
    # the 15:25 sweep both arrive here; an expiry-rocket ticket is meant to run
    # to 15:30 (stock) or settlement (index) and books its own exits. The
    # position dicts do not carry the generator, so read it from the table.
    # Unreadable ⇒ exempt nothing (a sweep that cannot tell must still sweep).
    try:
        _gens = ",".join(f"'{g}'" for g in sorted(SELF_MANAGED_GENERATORS))
        _rows = await positions_data.db.query(
            f"SELECT symbol FROM paper_positions WHERE user_id=:u AND status='OPEN' "
            f"AND generator IN ({_gens})",
            {"u": await positions_data.users_data.ensure_user(require_uid())})
        _skip = {r["symbol"] for r in _rows}
    except Exception as e:  # noqa: BLE001
        log.error("square_off_self_managed_lookup_failed", reason=reason, err=str(e)[:160])
        _skip = set()
    if _skip:
        open_list = [p for p in open_list if p.get("symbol") not in _skip]
    if product:
        open_list = [p for p in open_list if p.get("product") == product]
    if exchange:
        open_list = [p for p in open_list
                     if (p.get("exchange") or "").upper() == exchange.upper()]
    if exchanges:
        want = {e.upper() for e in exchanges}
        open_list = [p for p in open_list
                     if (p.get("exchange") or "").upper() in want]
    if stale_only:
        # position dicts expose entry time as camelCase "entryTime"
        # (positions._row_to_position); "entry_time" is dropped by the LTP merge.
        open_list = [p for p in open_list
                     if _opened_prior_ist_day(p.get("entryTime") or p.get("entry_time"))]
    out = []
    for p in open_list:
        try:
            px, src = (await settle_price_for(p)) if settle_price_for else (None, "live")
            closed = await close_position(p["symbol"], reason, settle_price=px)
            out.append({"symbol": p["symbol"], "success": True, "pnl": closed.get("pnl"),
                        "settle_source": src, "settle_price": px})
        except Exception as e:
            out.append({"symbol": p["symbol"], "success": False, "error": str(e)})
    return out
