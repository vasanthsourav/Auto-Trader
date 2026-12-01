"""Credit-spread sleeve — Phase 1: signal generation + construction.

Option SELLING is the structural path to a high win rate (sellers win small,
often, and cap the tail with a long wing). This module builds DEFINED-RISK
credit spreads on the liquid indices, chosen by the live regime:

  RANGE          -> iron condor (sell OTM call spread + OTM put spread)
  TRENDING_UP    -> bull put spread (sell OTM put spread; wins if it holds up)
  TRENDING_DOWN  -> bear call spread (sell OTM call spread)

Each spread computes net credit, max loss (defined by the wing width), the
break-even(s), and return-on-risk; only spreads whose RoR and OTM cushion clear
the bar are surfaced. Short strikes are chosen by % OTM (a delta proxy, since
the chain doesn't expose IV here).

PHASING — this is the brain only, NO money handling:
  Phase 1 (this file) — construct & rank credit-spread candidates.
  Phase 2 — multi-leg position model + paper margin (max-loss blocked).
  Phase 3 — spread exits (buy back at ~50% credit captured / stop at short strike).
  Phase 4 — corpus / P&L wiring + a 'credit_spread' strategy row.
The long-option engine is never touched; this is an isolated sleeve.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from typing import Any

import structlog

from . import samco3, regime as regime_svc, iv as iv_svc

log = structlog.get_logger("spread-signals")

IV_RANK_FLOOR = float(os.getenv("ITB_IV_RANK_FLOOR", "50"))  # only sell when IV in upper half of its range


def _parse_exp(s: str) -> date | None:
    for fmt in ("%d%b%Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None

# Index lot sizes — corrected 2026-07-08 from Samco's live ScripMaster after a
# real order was rejected ("16328: Quantity is not a multiple of regular lot"):
# NIFTY was 75→65, FINNIFTY 65→60. These DO drift when SEBI revises lots; the
# live sleeve additionally rounds the real order qty to the leg's actual lot
# (see execute._round_to_lot) so a stale value here can never place a bad qty.
INDEX_LOTS = {"NIFTY": 65, "BANKNIFTY": 30, "FINNIFTY": 60, "MIDCPNIFTY": 120, "SENSEX": 20}
INDEX_TOKENS = {"NIFTY": "-21", "BANKNIFTY": "-22", "FINNIFTY": "-29", "SENSEX": "-101"}

SHORT_OTM_PCT = 1.5     # short strike ~1.5% OTM (≈0.2-0.3 delta)
WIDTH_STRIKES = 2       # long wing this many strikes beyond the short
MIN_ROR = 0.20          # require credit >= 20% of max-loss (skip cheap spreads)
MIN_CREDIT = 3.0        # absolute minimum net credit (points) to bother


def _rows_sorted(chain: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [r for r in (chain.get("strPr") or []) if r.get("prc")]
    return sorted(rows, key=lambda r: float(r["prc"]))


def _step(rows: list[dict[str, Any]]) -> float:
    if len(rows) < 2:
        return 50.0
    diffs = sorted(round(float(rows[i + 1]["prc"]) - float(rows[i]["prc"]), 2)
                   for i in range(min(20, len(rows) - 1)))
    return diffs[len(diffs) // 2] or 50.0


def _ltp(row: dict[str, Any], side: str) -> float:
    leg = row.get("ce" if side == "CE" else "pe") or {}
    try:
        return float(leg.get("ltp") or 0)
    except (TypeError, ValueError):
        return 0.0


def _find(rows: list[dict[str, Any]], strike: float) -> dict[str, Any] | None:
    for r in rows:
        if abs(float(r["prc"]) - strike) < 0.01:
            return r
    return None


def _vertical(rows: list[dict[str, Any]], short_strike: float, long_strike: float,
              side: str, lot: int) -> dict[str, Any] | None:
    """A short vertical: SELL short_strike, BUY long_strike (further OTM).
    side=PE -> bull put spread; side=CE -> bear call spread."""
    s = _find(rows, short_strike); lg = _find(rows, long_strike)
    if not s or not lg:
        return None
    credit = round(_ltp(s, side) - _ltp(lg, side), 2)
    width = abs(short_strike - long_strike)
    if credit < MIN_CREDIT or credit >= width:
        return None
    max_loss = round((width - credit) * lot, 0)
    max_profit = round(credit * lot, 0)
    ror = round(max_profit / max_loss, 3) if max_loss > 0 else 0.0
    be = (short_strike - credit) if side == "PE" else (short_strike + credit)
    return {
        "type": "bull_put" if side == "PE" else "bear_call",
        "side": side, "short_strike": short_strike, "long_strike": long_strike,
        "credit": credit, "width": width, "max_loss": max_loss,
        "max_profit": max_profit, "ror": ror, "breakeven": round(be, 1),
        "short_sym": (s.get("ce" if side == "CE" else "pe") or {}).get("sym"),
        "long_sym": (lg.get("ce" if side == "CE" else "pe") or {}).get("sym"),
    }


def construct(chain: dict[str, Any], spot: float, regime: str,
              lot: int) -> list[dict[str, Any]]:
    """Build the regime-appropriate credit spread(s) from a chain + spot."""
    rows = _rows_sorted(chain)
    if not rows or spot <= 0:
        return []
    step = _step(rows)
    out: list[dict[str, Any]] = []

    # Bull put spread (sell OTM put below spot)
    sp_short = round((spot * (1 - SHORT_OTM_PCT / 100)) / step) * step
    bull = _vertical(rows, sp_short, sp_short - WIDTH_STRIKES * step, "PE", lot)
    # Bear call spread (sell OTM call above spot)
    sc_short = round((spot * (1 + SHORT_OTM_PCT / 100)) / step) * step
    bear = _vertical(rows, sc_short, sc_short + WIDTH_STRIKES * step, "CE", lot)

    if regime == "TRENDING_UP" and bull:
        out.append(bull)
    elif regime == "TRENDING_DOWN" and bear:
        out.append(bear)
    elif regime in ("RANGE", "MIXED") and bull and bear:
        credit = round(bull["credit"] + bear["credit"], 2)
        max_loss = round(max(bull["max_loss"], bear["max_loss"]), 0)  # only one side can lose
        out.append({
            "type": "iron_condor", "legs": [bull, bear], "credit": credit,
            "max_loss": max_loss, "max_profit": round(credit * lot, 0),
            "ror": round(credit * lot / max_loss, 3) if max_loss > 0 else 0.0,
            "lower_be": bull["breakeven"], "upper_be": bear["breakeven"]})
    # filter by return-on-risk
    return [s for s in out if s.get("ror", 0) >= MIN_ROR]


async def spread_for_direction(underlying: str, side: str) -> dict[str, Any] | None:
    """Direction-matched short vertical for a momentum signal (2026-07-02).

    The momentum brain's directional read gets expressed as premium SELLING
    instead of option buying: a bullish (CE) signal sells a bull-put spread
    below spot — profits if the index rises, stalls, or dips slightly — and
    a bearish (PE) signal sells a bear-call above. Same strike construction
    and quality bars (MIN_ROR / MIN_CREDIT) as the regime scanner; returns
    None when the underlying isn't a spread-able index or the chain won't
    yield a qualifying vertical.
    """
    underlying = (underlying or "").upper()
    tok = INDEX_TOKENS.get(underlying)
    if not tok or side not in ("CE", "PE"):
        return None
    try:
        spot = float((await samco3.get_quote(tok)).get("ltp") or 0)
        if spot <= 0:
            return None
        exch = "BFO" if underlying == "SENSEX" else "NFO"
        exp = await samco3.expiry_list(underlying, exch, "Index Option")
        exp_str = ((exp or {}).get("expL") or [None])[0]
        if not exp_str:
            return None
        chain = await samco3.get_option_chain(underlying, exp_str, exch)
    except Exception as e:  # noqa: BLE001
        log.info("spread_for_direction_skipped", underlying=underlying, err=str(e))
        return None
    rows = _rows_sorted(chain or {})
    if not rows:
        return None
    step = _step(rows)
    lot = INDEX_LOTS.get(underlying, 50)
    if side == "CE":   # bullish read → sell puts below
        short = round((spot * (1 - SHORT_OTM_PCT / 100)) / step) * step
        v = _vertical(rows, short, short - WIDTH_STRIKES * step, "PE", lot)
    else:              # bearish read → sell calls above
        short = round((spot * (1 + SHORT_OTM_PCT / 100)) / step) * step
        v = _vertical(rows, short, short + WIDTH_STRIKES * step, "CE", lot)
    if not v or v.get("ror", 0) < MIN_ROR:
        return None
    v.update(underlying=underlying, spot=spot, expiry=exp_str,
             regime="MOMENTUM", lot=lot)
    return v


async def scan_credit_spreads(uid: str | None = None) -> list[dict[str, Any]]:
    """For each liquid index, classify regime and build a credit-spread
    candidate. Returns ranked spread signals (Phase 1 output — not yet placed)."""
    reg = (await regime_svc.classify()).get("regime", "UNKNOWN")
    out: list[dict[str, Any]] = []
    for name, tok in INDEX_TOKENS.items():
        try:
            spot_q = await samco3.get_quote(tok)
            spot = float(spot_q.get("ltp") or 0)
            if spot <= 0:
                continue
            exp = await samco3.expiry_list(name, "BFO" if name == "SENSEX" else "NFO", "Index Option")
            exp_str = ((exp or {}).get("expL") or [None])[0]
            if not exp_str:
                continue
            chain = await samco3.get_option_chain(name, exp_str,
                                                  "BFO" if name == "SENSEX" else "NFO")
            rows = (chain or {}).get("strPr") or []
            # IV intelligence: compute ATM IV, record it (rank builds over time),
            # and only SELL premium when IV is rich (iv_rank >= floor). Until the
            # rank has history it's None → fall back to the RoR proxy in construct().
            exp_date = _parse_exp(exp_str)
            dte_years = (max(1, (exp_date - date.today()).days) / 365.0) if exp_date else (7 / 365.0)
            atm = iv_svc.atm_iv(rows, spot, dte_years)
            await iv_svc.record_iv(name, atm)
            rank = await iv_svc.iv_rank(name, atm) if atm else None
            if rank is not None and rank < IV_RANK_FLOOR:
                log.info("spread_skip_low_iv", index=name, atm_iv=atm, iv_rank=rank)
                continue
            for sp in construct(chain or {}, spot, reg, INDEX_LOTS.get(name, 50)):
                # lot MUST travel with the signal: without it open_spread fell
                # back to 75, sizing BANKNIFTY (lot 30) 2.5x (2026-11-19).
                sp.update(underlying=name, spot=spot, expiry=exp_str, regime=reg,
                          atm_iv=atm, iv_rank=rank, lot=INDEX_LOTS.get(name, 50))
                out.append(sp)
        except Exception as e:  # noqa: BLE001
            log.info("spread_scan_skipped", index=name, err=str(e))
    out.sort(key=lambda s: -s.get("ror", 0))
    if out:
        log.info("credit_spreads_found", regime=reg, n=len(out),
                 top=out[0].get("type"))
    return out


async def scan_mcx_credit_spreads(uid: str | None = None) -> list[dict[str, Any]]:
    """MCX commodity credit spreads (2026-07-13) — option SELLING on commodities,
    the defined-risk / higher-win-rate shape that suits the 90% goal far better
    than the ~28-38%-win long BUYS the MCX data exposed. Reuses construct() and
    the IV-rank gate; the only differences from the index scanner are the MCX
    exchange, the "Commodity Option" instrument label, a chain-derived spot
    (commodities have no index tick), and per-commodity lots from ScripMaster.
    Phase-1 output (candidates) — the sleeve decides shadow/paper/live."""
    from app.services import commodity_universe as cu
    from app.live_sleeve.execute import contract_meta
    reg = (await regime_svc.classify()).get("regime", "UNKNOWN")
    out: list[dict[str, Any]] = []
    for name in cu.primary_symbols():
        try:
            exp = await samco3.expiry_list(name, "MCX", "Commodity Option")
            exp_str = ((exp or {}).get("expL") or [None])[0]
            if not exp_str:
                continue
            chain = await samco3.get_option_chain(name, exp_str, "MCX")
            rows = ((chain or {}).get("strPr")
                    or ((chain or {}).get("res") or {}).get("strPr") or [])
            if not rows:
                continue
            # No spot tick for a commodity — use the chain's ATM strike as the spot
            # proxy (the strike nearest the money is where the future is trading).
            atm_row = next((r for r in rows if r.get("atm")), None) or rows[len(rows) // 2]
            spot = float(atm_row.get("prc") or 0)
            if spot <= 0:
                continue
            exp_date = _parse_exp(exp_str)
            dte_years = ((max(1, (exp_date - date.today()).days) / 365.0)
                         if exp_date else (14 / 365.0))
            atm_iv = iv_svc.atm_iv(rows, spot, dte_years)
            await iv_svc.record_iv(f"MCX:{name}", atm_iv)
            rank = await iv_svc.iv_rank(f"MCX:{name}", atm_iv) if atm_iv else None
            if rank is not None and rank < IV_RANK_FLOOR:
                log.info("mcx_spread_skip_low_iv", sym=name, iv_rank=rank)
                continue
            lot = (int((contract_meta((atm_row.get("ce") or {}).get("sym") or "") or {}).get("lotSiz") or 0)
                   or int((contract_meta((atm_row.get("pe") or {}).get("sym") or "") or {}).get("lotSiz") or 1))
            for sp in construct(chain or {}, spot, reg, lot):
                sp.update(underlying=name, segment="MCX", exchange="MCX", spot=spot,
                          expiry=exp_str, regime=reg, atm_iv=atm_iv, iv_rank=rank,
                          lot=lot)
                out.append(sp)
        except Exception as e:  # noqa: BLE001
            log.info("mcx_spread_scan_skipped", sym=name, err=str(e)[:80])
    out.sort(key=lambda s: -s.get("ror", 0))
    if out:
        log.info("mcx_credit_spreads_found", regime=reg, n=len(out),
                 top=out[0].get("underlying"))
    return out


async def scan_all_credit_spreads(uid: str | None = None) -> list[dict[str, Any]]:
    """Index + MCX credit-spread candidates, ranked together by return-on-risk.
    The single entry point for the option-selling sleeve."""
    idx = await scan_credit_spreads(uid)
    mcx = await scan_mcx_credit_spreads(uid)
    both = (idx or []) + (mcx or [])
    both.sort(key=lambda s: -s.get("ror", 0))
    return both
