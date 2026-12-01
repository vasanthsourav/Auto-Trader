"""MCX commodity-futures signal generator.

Distinct from the equity bounce + news pipeline because the mechanics
are different:
  * Commodities trade futures, not options on equities — no strike, no
    premium, no chain shopping. The "signal" picks BUY or SELL on the
    near-month futures contract directly.
  * Bounce detection (intraday candle reversals) is unreliable on
    commodities — they react to overnight macro events (OPEC tweets,
    Fed minutes, USD index moves) more than intraday TA.
  * MCX session runs 9:00 — 23:30, so signals are valid across a much
    longer window than NSE's 9:15 — 15:30.

The scorer here is intentionally simple and conservative:
  conviction = clamp(|today_change_pct| * range_factor * trend_align)
where:
  today_change_pct → BUY if positive, SELL if negative
  range_factor     → boosts when day's range is wider than average
  trend_align      → reduces score when ATR-noise looks like chop

This is Phase 1. A future iteration can layer in:
  * Overnight gap detection (US oil close vs IST open).
  * OPEC / Fed / DXY event-aware boost.
  * Volume-confirmed breakouts.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import samco3
from . import commodity_universe as cu
from . import mcx_bounce

log = logging.getLogger("commodity_signals")
_IST = timezone(timedelta(hours=5, minutes=30))
_EXP_RE = re.compile(r"(\d{2})([A-Z]{3})(\d{2})FUT$")
_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def _mcx_futures() -> list[dict]:
    """MCX commodity futures from the ScripMaster directory, in the shape the
    pickers below were written against ({sym, sn, tsym, exc, lotSiz})."""
    from app.services.tradeapi.instruments import directory
    d = directory()
    d._fresh()
    return [{"sym": v.token, "sn": v.name, "tsym": v.trading_symbol, "exc": "MCX",
             "lotSiz": v.lot}
            for v in d.by_token.values() if v.instrument == "FUTCOM"]


_active_tok_cache: dict[str, tuple[float, str | None]] = {}  # name -> (mono_ts, token)


async def _active_future_token(name: str, min_days: int = 2) -> str | None:
    """Pick the nearest NON-expiring MCX future for a commodity, skipping any
    contract expiring within `min_days`. Without this the resolver grabs the
    first match — which is often the front-month expiring TODAY (e.g.
    ZINC30JUN26FUT), whose LTP freezes at settlement and looks like a dead feed.
    Cached 1h (the active contract is stable intraday) so the per-tick monitor
    doesn't issue a search every call."""
    import time as _t
    hit = _active_tok_cache.get(name)
    if hit and _t.monotonic() - hit[0] < 3600:
        return hit[1]
    futs = _mcx_futures()
    today = datetime.now(_IST).date()
    best: str | None = None
    best_exp: date | None = None
    for f in futs:
        if (f.get("exc") or "").upper() != "MCX":
            continue
        if (f.get("sn") or "").upper() != name.upper():   # base contract only, not mini/micro
            continue
        m = _EXP_RE.search((f.get("tsym") or "").upper())
        if not m:
            continue
        mon = _MONTHS.get(m.group(2))
        if not mon:
            continue
        try:
            exp = date(2000 + int(m.group(3)), mon, int(m.group(1)))
        except ValueError:
            continue
        if (exp - today).days < min_days:    # skip expiring / expired
            continue
        if best_exp is None or exp < best_exp:
            best_exp, best = exp, f.get("sym")
    if best:
        log.info("commodity_active_contract", name=name, token=best, expiry=str(best_exp))
    _active_tok_cache[name] = (_t.monotonic(), best)
    return best


import os as _os
_MAX_MCX_COST = float(_os.getenv("ITB_MCX_MAX_TRADE_COST", "200000"))  # matches entry.py ₹2L cap
_afford_cache: dict[str, tuple[float, dict | None]] = {}


async def _affordable_active_contract(name: str, max_cost: float | None = None,
                                      min_days: int = 2) -> dict[str, Any] | None:
    """Among a commodity's NON-expiring MCX variants (full / mini / micro), pick
    the LARGEST whose 1-lot cost (lotSize × price) fits within `max_cost` (₹2L) —
    so a single commodity trade never exceeds the cap. Returns
    {sym, sn, lotSize, ltp, cost} or None (nothing affordable). Cached 30m."""
    import time as _t
    max_cost = max_cost if max_cost is not None else _MAX_MCX_COST
    hit = _afford_cache.get(name)
    if hit and _t.monotonic() - hit[0] < 1800:
        return hit[1]
    futs = _mcx_futures()
    today = datetime.now(_IST).date()
    best: dict[str, Any] | None = None
    for f in futs:
        if (f.get("exc") or "").upper() != "MCX":
            continue
        if name.upper() not in (f.get("sn") or "").upper():   # variant of this commodity family
            continue
        m = _EXP_RE.search((f.get("tsym") or "").upper())
        if not m:
            continue
        mon = _MONTHS.get(m.group(2))
        if not mon:
            continue
        try:
            exp = date(2000 + int(m.group(3)), mon, int(m.group(1)))
        except ValueError:
            continue
        if (exp - today).days < min_days:
            continue
        lot = int(f.get("lotSiz") or 0)
        if lot <= 0:
            continue
        try:
            q = await samco3.get_quote(f["sym"])
            ltp = float((q or {}).get("ltp") or 0)
        except Exception:
            continue
        if ltp <= 0:
            continue
        cost = lot * ltp
        if cost <= max_cost and (best is None or cost > best["cost"]):
            best = {"sym": f["sym"], "sn": f.get("sn"), "lotSize": lot, "ltp": ltp, "cost": cost}
    if best:
        log.info("commodity_affordable_contract", name=name, pick=best["sn"],
                 token=best["sym"], lot=best["lotSize"], cost=round(best["cost"]))
    else:
        log.info("commodity_no_affordable_contract", name=name, max_cost=round(max_cost))
    _afford_cache[name] = (_t.monotonic(), best)
    return best

# Per-commodity SL/Target as % of price — wider than equity options
# because commodity futures move less in % terms but with leverage.
SL_PCT = 0.012   # 1.2% adverse → exit
TARGET_PCT = 0.025  # 2.5% favorable → exit


def _current_month_future_symbol(commodity: str, now: datetime | None = None) -> str:
    """Build the near-month MCX futures ticker. Samco's symbol convention
    for futures is `<COMMODITY><DDMMMYY>FUT` or simpler `<COMMODITY><MMM><YY>`
    — we emit the common abbreviated form and let token resolution
    handle the lookup. Falls back to bare symbol if month construction
    fails; the resolver will then return None and the signal is skipped.
    """
    now = now or datetime.now(timezone.utc)
    mon = now.strftime("%b").upper()
    yy = now.strftime("%y")
    return f"{commodity.upper()}{mon}{yy}FUT"


async def _score_one(commodity: dict[str, Any]) -> dict[str, Any] | None:
    """Fetch one commodity quote and turn it into a signal candidate.
    Returns None when the quote is unavailable or the move is too small
    to bother (|change| < 0.4% — pure noise on commodities)."""
    symbol = commodity["symbol"]

    # Try multiple ticker formats — Samco's symbol master may index
    # MCX commodities under the bare name (CRUDEOIL), the front-month
    # future (CRUDEOIL26JUNFUT), or a derivative key we haven't
    # discovered yet. Walk through candidates in order of preference;
    # the first one returning an LTP wins. Each failure logs at INFO
    # so the operator can see which formats Samco does/doesn't accept.
    # Resolve the AFFORDABLE, NON-expiring contract — the largest mini/micro
    # variant whose 1-lot cost fits the ₹2L trade-cost cap. This both (a) avoids
    # expiring contracts that freeze at settlement, and (b) keeps every commodity
    # trade within the cost cap (full SILVER/CRUDE lots are too big). If nothing
    # fits, the commodity is skipped this cycle.
    aff = await _affordable_active_contract(symbol)
    if not aff:
        log.info("commodity_signal_dropped_no_affordable", symbol=symbol)
        return None
    used_ticker = aff["sym"]            # the chosen variant's token
    disp_symbol = aff.get("sn") or symbol   # variant name for display + monitoring
    lot_size = int(aff["lotSize"])
    try:
        q = await samco3.get_quote(used_ticker)
    except Exception as e:
        log.info("commodity_quote_error", symbol=symbol, ticker=used_ticker, err=str(e))
        q = {}
    if not q or not q.get("ltp"):
        log.info("commodity_signal_dropped_no_quote", symbol=symbol, ticker=used_ticker)
        return None

    # Hard guard: Samco's symbol-master is NSE-biased — a search for
    # "GOLD" or "SILVER" resolves to an NSE equity token, NOT the MCX
    # commodity future. Without this check the strategy would fire on
    # the wrong instrument entirely. Until Samco exposes MCX in the
    # search response (see SAMCO_COMMODITY_FUTURES_API_REQUIREMENTS.md
    # §3.1 / 3.2), drop any quote that didn't come back on MCX.
    quoted_exchange = (q.get("exchange") or "").upper()
    if quoted_exchange != "MCX":
        log.warning(
            "commodity_signal_dropped_wrong_exchange",
            symbol=symbol, ticker=used_ticker,
            got_exchange=quoted_exchange or "(none)",
            got_symbol=q.get("symbol"),
            note="Samco resolved this to a non-MCX token. Skipping to avoid firing on wrong instrument.",
        )
        return None

    log.info("commodity_quote_ok", symbol=symbol, ticker=used_ticker,
             ltp=q.get("ltp"), chgp=q.get("changePct"),
             exchange=quoted_exchange)

    ltp = float(q.get("ltp") or 0)
    change_pct = float(q.get("changePct") or 0)
    high = float(q.get("high") or ltp)
    low = float(q.get("low") or ltp)

    abs_chg = abs(change_pct)
    # Filter noise — anything under 0.4% on commodities is just spread.
    if abs_chg < 0.4:
        return None

    side = "BUY" if change_pct > 0 else "SELL"

    # Range factor: today's range as % of LTP, normalized so a 1.5%
    # range scores 1.0. Wider range = more conviction the move is real.
    day_range_pct = ((high - low) / ltp * 100) if ltp > 0 else 0
    range_factor = min(1.5, day_range_pct / 1.5) if day_range_pct > 0 else 0.5

    # Trend align: penalize if price is in the middle of the day's
    # range (chop). Reward if it's near the high (for BUY) or low (SELL).
    if side == "BUY":
        position_in_range = (ltp - low) / (high - low) if high > low else 0.5
    else:
        position_in_range = (high - ltp) / (high - low) if high > low else 0.5
    trend_align = 0.6 + 0.8 * position_in_range  # 0.6 - 1.4

    raw_score = abs_chg * range_factor * trend_align
    # Map raw score to a 0-100 conviction — SOFT saturation (plan step 5,
    # 2026-08-11). The old `min(100, raw*60)` clipped at raw 1.67, and since a
    # tradable commodity day easily clears that, 75 of the last week's trades
    # sat at exactly 100 — conviction carried NO information, so nothing
    # downstream could rank one MCX signal above another or size by confidence.
    # The exponential keeps the mid-scale where it was (raw 1.0 → 60 either
    # way) but never pins: raw 1.4 → 72, 2.5 → 90, 4.0 → 97. A 4% clean mover
    # now visibly outranks a 1.7% one; before, both said "100".
    import math as _math
    conviction = max(0.0, min(100.0, 100.0 * (1 - _math.exp(-raw_score / 1.1))))

    # Compute SL/Target in price terms (MCX futures move in ₹ ticks).
    sl_price = ltp * (1 - SL_PCT) if side == "BUY" else ltp * (1 + SL_PCT)
    tgt_price = ltp * (1 + TARGET_PCT) if side == "BUY" else ltp * (1 - TARGET_PCT)
    # Round to the contract's tick — eyeballed via division.
    tick = float(commodity.get("tick") or 0.05)
    sl_price = round(sl_price / tick) * tick
    tgt_price = round(tgt_price / tick) * tick

    fut_candidate = {
        # Same id shape as equity option signals so the React key set
        # stays compatible: <symbol>_<side>_<strike>_<expiry>. For
        # futures, strike=0 and expiry=today (the front-month).
        "id": f"{disp_symbol}_{side}_FUT",
        "generator": "mcx-momentum",   # per-generator P&L attribution (2026-08-03)
        "symbol": disp_symbol,        # the affordable mini/micro variant (e.g. CRUDEOILM)
        "side": side,
        "sector": "COMMODITY",
        "segment": "MCX",
        "instrumentType": "future",
        "exchange": "MCX",
        # Display the friendly variant name (CRUDEOILM/SILVER100); the monitor +
        # quote path resolve it to the active contract via _active_future_token.
        "optionSymbol": disp_symbol,
        "futureSymbol": used_ticker,
        "strike": None,
        "expiryISO": None,            # resolved at fire time
        "underlyingLtp": ltp,
        "estPremium": ltp,            # futures price IS the premium
        "lotSize": lot_size,          # the variant's lot size (not the full-contract one)
        "entry": ltp,
        "sl": sl_price,
        "target": tgt_price,
        "tradeCost": ltp * lot_size,
        "conviction": round(raw_score, 2),
        "convictionPct": round(conviction, 2),
        "success": round(conviction, 2),
        "stale": False,
        "staleReasons": [],
        "pcr": None,
        "iv": None,
        "ivRank": "—",
        "drivers": [{
            "title": f"{commodity['displayName']} {change_pct:+.2f}% with {day_range_pct:.2f}% intraday range",
            "source": "MCX Momentum",
            "score": 5 if side == "BUY" else -5,
            "published": datetime.now(timezone.utc).isoformat(),
        }],
        "gates": [],
        "gatesPassed": 0,
        "gatesFailed": [],
        "halts": [],
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "dte": 0,
    }

    # MCX options-only (2026-07-07): convert the directional futures signal into
    # an ATM CE (bullish) / PE (bearish) on the commodity's MCX option chain —
    # brokerage-efficient vs a single futures contract. Returns None if the chain
    # isn't available, so we skip rather than fall back to a futures trade.
    if MCX_OPTIONS_ONLY:
        return await _mcx_option_from(commodity, side, ltp, fut_candidate)
    return fut_candidate


# MCX options config (2026-07-07). SL/target are % of the OPTION PREMIUM — wider
# than futures because option premiums swing hard.
MCX_OPTIONS_ONLY = _os.getenv("ITB_MCX_OPTIONS_ONLY", "1") == "1"
_MCX_OPT_INST = "Commodity Option"
_MCX_OPT_SL_PCT = float(_os.getenv("ITB_MCX_OPT_SL_PCT", "0.30"))
_MCX_OPT_TARGET_PCT = float(_os.getenv("ITB_MCX_OPT_TARGET_PCT", "0.50"))


async def _mcx_option_from(commodity: dict[str, Any], side_dir: str, spot: float,
                           base: dict[str, Any]) -> dict[str, Any] | None:
    """Turn a commodity momentum direction into an ATM MCX option candidate.
    BUY (bullish) -> ATM CE, SELL (bearish) -> ATM PE. None if no chain."""
    opt_side = "CE" if side_dir == "BUY" else "PE"
    base_sym = commodity.get("symbol") or base.get("symbol")
    try:
        exps = (await samco3.expiry_list(base_sym, "MCX", _MCX_OPT_INST)).get("expL") or []
        if not exps:
            return None
        expiry = exps[0]
        ch = await samco3.get_option_chain(base_sym, expiry, "MCX")
        rows = (ch.get("strPr") if isinstance(ch, dict) else None) \
            or ((ch.get("res") or {}).get("strPr") if isinstance(ch, dict) else None) or []
        if not rows:
            return None
        atm = next((r for r in rows if r.get("atm")), None) \
            or min(rows, key=lambda r: abs(float(r.get("prc") or 0) - spot))
        leg = atm.get(opt_side.lower()) or {}
        premium = float(leg.get("ltp") or 0)
        opt_sym = leg.get("sym")
        if premium <= 0 or not opt_sym:
            return None
        strike = float(atm.get("prc") or 0)
        # The OPTION's lot from ScripMaster (authoritative) — NOT the futures
        # config, and never a silent fallback to 1. The `or 1` here made
        # tradeCost 100x light (CRUDEOIL lot 100 → est ₹72 vs real ₹7,260),
        # corrupting sizing / affordability / every shadow+backtest stat. If
        # ScripMaster can't resolve the option, we do NOT invent a lot of 1 —
        # skip the candidate (a wrong lot on real money is worse than no signal).
        from app.live_sleeve.execute import real_lot_for_sym
        lot = int(real_lot_for_sym(opt_sym) or 0)
        if lot <= 0:
            lot = int(base.get("lotSize") or commodity.get("lot_size") or 0)
        if lot <= 0:
            log.info("mcx_option_no_lot", symbol=opt_sym, base=base_sym)
            return None
        disp = f"{base_sym} {int(strike)} {opt_side}"
        return {
            **base,   # inherit conviction, drivers, sector, segment, etc.
            "id": f"{base_sym}_{opt_side}_{int(strike)}_{expiry}",
            "symbol": disp,
            "side": opt_side,
            "instrumentType": "option",
            "exchange": "MCX",
            "optionSymbol": opt_sym,
            "futureSymbol": None,
            "strike": strike,
            "expiryISO": expiry,
            "underlyingLtp": spot,
            "estPremium": premium,
            "entry": premium,
            "sl": round(premium * (1 - _MCX_OPT_SL_PCT), 2),
            "target": round(premium * (1 + _MCX_OPT_TARGET_PCT), 2),
            "lotSize": lot,
            "tradeCost": round(premium * lot, 2),
        }
    except Exception as e:  # noqa: BLE001 — one bad chain never nukes the scan
        log.info("mcx_option_build_failed", commodity=base_sym, err=str(e)[:120])
        return None


async def generate_commodity_signals() -> list[dict[str, Any]]:
    """Scan the primary commodity universe and return any candidates
    crossing the noise floor. Batched at config scan_batch_size so a
    rapid spike on the gateway doesn't 429 the wave. Failures (quote
    unavailable, parsing) are swallowed per-symbol — never let one bad
    fetch nuke the batch."""
    from app.utils.batching import batched_gather
    symbols = cu.primary_symbols()
    results = await batched_gather(
        symbols, lambda s: _score_one(cu.get(s) or {"symbol": s}),
    )
    signals: list[dict[str, Any]] = []
    for sym, r in zip(symbols, results):
        if isinstance(r, BaseException):
            log.debug("commodity_signal_skipped", symbol=sym, err=str(r))
            continue
        if r:
            signals.append(r)
    # ── House strategy on MCX (2026-08-05) ───────────────────────────────
    # Until today commodities ran on `mcx-momentum` ALONE: of 377 commodity
    # trades ever taken, ZERO came from the bounce+news generator, because
    # `bounce_detector` hardcodes the NSE exchange so no MCX symbol could ever
    # reach it. Momentum is the trend-following orientation the house strategy
    # explicitly rejects, and MCX is where the losses are — the evening book
    # ran 29 trades at a 17.2% win rate for -Rs 27,602.
    #
    # Bounce candidates OVERRIDE momentum on the same commodity: a confirmed
    # reversal and a momentum continuation are contradictory reads of one
    # chart, and the house takes the reversal.
    try:
        bounce_hits = await mcx_bounce.scan(symbols, await _recent_news_items())
    except Exception as e:  # noqa: BLE001 — bounce must never break the momentum scan
        log.warning("mcx_bounce_scan_failed: %s", str(e)[:120])
        bounce_hits = []

    for hit in bounce_hits:
        try:
            name = hit["symbol"]
            meta = cu.get(name) or {"symbol": name, "displayName": name}
            base = {
                "generator": "mcx-bounce",
                "sector": "COMMODITY", "segment": "MCX",
                "conviction": hit["conviction"],
                "convictionPct": hit["conviction"],
                "success": hit["conviction"],
                "stale": False, "staleReasons": [], "gates": [],
                "pcr": None, "iv": None, "ivRank": "\u2014",
                "bounceType": hit["type"],
                "newsBearing": hit.get("newsBearing"),
                "newsNet": hit.get("newsNet"),
                "drivers": [{**d, "published": datetime.now(timezone.utc).isoformat()}
                            for d in hit.get("drivers", [])],
            }
            side_dir = "BUY" if hit["side"] == "CE" else "SELL"
            sig = await _mcx_option_from(meta, side_dir, hit["currentPx"], base)
            if not sig:
                log.info("mcx_bounce_no_chain: %s", name)
                continue
            signals = [x for x in signals
                       if (x.get("symbol") or "").upper() != (sig.get("symbol") or "").upper()]
            signals.append(sig)
            log.info("mcx_bounce_signal: %s %s conv=%s news=%s", name, hit["side"],
                     hit["conviction"], hit.get("newsBearing"))
        except Exception as e:  # noqa: BLE001
            log.warning("mcx_bounce_signal_failed: %s", str(e)[:110])

    # Sort by conviction (desc) before returning — auto-trader walks
    # signals from highest to lowest and stops at the first fire.
    signals.sort(key=lambda s: -(s.get("convictionPct") or 0))
    return signals


async def _recent_news_items() -> list[dict[str, Any]]:
    """Analyst-enriched headlines for the commodity news read. Empty on any
    failure — a news outage degrades the bounce to price-only, never stops it."""
    try:
        from . import news as _news
        return (await _news.get_feed(4)).get("items") or []
    except Exception as e:  # noqa: BLE001
        log.debug("mcx_news_unavailable: %s", str(e)[:100])
        return []


async def refresh_commodity_signals_for(uid: str) -> dict[str, Any]:
    """Regenerate the MCX slice of one user's signals_cache without
    touching the equity (FNO) entries. Called by the dedicated MCX
    cron (Mon-Fri 09:00-23:30 IST) so commodity signals stay fresh
    AFTER NSE closes — the equity cron stops at 15:00 IST so without
    this the commodity strategy would freeze for the back half of the
    MCX session.

    Merge semantics:
      * Strip every existing entry with segment=MCX from the cache.
      * Generate fresh commodity signals.
      * Append the fresh ones.
      * Persist the merged payload, preserving the equity meta block.
    """
    import json
    from datetime import datetime, timezone
    from app.database import client as db
    from app.repositories import users as users_data

    user_id = await users_data.ensure_user(uid)

    # Load current cache (if any).
    row = await db.query_one(
        "SELECT raw_json FROM signals_cache WHERE user_id = :u",
        {"u": user_id},
    )
    payload: dict[str, Any] = {"meta": {}, "signals": []}
    if row and row.get("raw_json"):
        try:
            payload = json.loads(row["raw_json"])
        except Exception:
            payload = {"meta": {}, "signals": []}

    sigs = payload.get("signals") or []
    # Keep only non-MCX signals — these were produced by the equity
    # generator and we don't want to touch them.
    non_mcx = [s for s in sigs if (s.get("segment") or "FNO").upper() != "MCX"]

    # Fetch fresh commodity signals.
    fresh = await generate_commodity_signals()

    merged = non_mcx + fresh
    # Maintain conviction sort so downstream consumers can iterate
    # highest-first without re-sorting.
    merged.sort(key=lambda s: -(s.get("convictionPct") or 0))

    payload["signals"] = merged
    meta = payload.get("meta") or {}
    meta["mcxRefreshedAt"] = datetime.now(timezone.utc).isoformat()
    meta["mcxCount"] = len(fresh)
    payload["meta"] = meta

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO signals_cache (user_id, generated_at, raw_json, created_at)
                VALUES (:u, :t, :r, :t)
            ON DUPLICATE KEY UPDATE
                generated_at = VALUES(generated_at),
                raw_json = VALUES(raw_json)""",
        {"u": user_id, "t": now, "r": json.dumps(payload)},
    )
    log.info(
        "commodity_signals_refreshed",
        uid=uid, mcx_count=len(fresh), total=len(merged),
    )
    return {"mcxCount": len(fresh), "totalCount": len(merged)}
