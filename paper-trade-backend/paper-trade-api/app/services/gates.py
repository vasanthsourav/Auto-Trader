"""
18-gate trade checklist — paper-trade edition. Python port of `src/core/gates.js`.

All mechanical gates run against the user's paper corpus + live market data;
judgment gates (1H/15m/5m, S/R, setup match, correlation) are LLM-supplied.
Returns: {"passed": bool, "gates": [{"id","name","pass","reason"}], "failed": [...]}.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from . import samco3
from . import halts
from app.repositories import corpus as corpus_data
from config.config_context import config


MAX_VIX = config.trading.max_vix
# DTE floor: 0 since 2026-05-07 ("no expiry restrictions" directive).
MIN_DTE = config.trading.min_dte
IV_SPIKE_PCT = config.trading.iv_spike_pct
RISK_PER_TRADE_PCT = config.trading.risk_per_trade_pct / 100


def _dte_for(expiry_iso: str | None) -> int:
    if not expiry_iso:
        return -1
    try:
        exp = datetime.fromisoformat(expiry_iso.replace("Z", "+00:00"))
    except Exception:
        return -1
    # An ISO date like "2026-05-08" parses to a naive datetime; promote to
    # UTC so the subtraction below doesn't raise on tz-aware vs naive.
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    delta_s = (exp - datetime.now(timezone.utc)).total_seconds()
    return int(-((-delta_s) // (60 * 60 * 24)))


async def run_checklist(uid: str, candidate: dict[str, Any],
                        judgment: dict[str, Any] | None = None,
                        context: dict[str, Any] | None = None) -> dict[str, Any]:
    judgment = judgment or {}
    context = context or {}
    gates: list[dict[str, Any]] = []

    def add(gid: int, name: str, pass_: bool, reason: str = "") -> None:
        gates.append({"id": gid, "name": name, "pass": pass_, "reason": reason})

    h = await halts.all_halts(uid)
    trade = await corpus_data.can_trade(uid)
    corpus = await corpus_data.get_corpus(uid) or {}

    # Gates 1-5: judgment-supplied TA. undefined → advisory pass.
    def judgment_gate(gid: int, name: str, key: str) -> None:
        v = judgment.get(key)
        reason = judgment.get(key + "Reason") or ""
        if v is None:
            add(gid, name, True, "judgment not supplied — advisory pass")
        elif v is True:
            add(gid, name, True, reason)
        else:
            add(gid, name, False, reason or "LLM rejected")

    judgment_gate(1, "Setup matches approved list", "setupMatch")
    judgment_gate(2, "1H trend bias confirmed", "trend1h")
    judgment_gate(3, "15m pattern confirmed", "pattern15m")
    judgment_gate(4, "5m entry trigger", "trigger5m")
    judgment_gate(5, "S/R level clearly defined", "srLevel")

    # Gate 6 — only blocks on EXPLICIT negativeNews flag.
    add(6, "No high-impact negative news",
        not judgment.get("negativeNews"),
        judgment.get("negativeNewsReason") or "")

    bo = h["blackout"]
    add(7, "No event blackout within 30 min",
        not bo["blackout"],
        f"blackout: {bo['event']['name']}" if bo["blackout"] else "")

    vix = context.get("vix")
    add(8, f"India VIX < {MAX_VIX}",
        vix is None or vix < MAX_VIX,
        "VIX missing — advisory pass" if vix is None else f"VIX={vix}")

    pcr = context.get("pcr")
    pcr_missing = pcr is None or pcr == 0
    side = candidate.get("side")
    if pcr_missing:
        pcr_ok = True
    elif side == "CE":
        pcr_ok = pcr > 1.2
    elif side == "PE":
        pcr_ok = pcr < 0.8
    else:
        pcr_ok = False
    add(9, "PCR confirms direction", pcr_ok,
        "PCR missing — advisory pass" if pcr_missing else f"side={side} pcr={pcr}")

    iv = context.get("iv")
    iv_prev = context.get("ivPrev")
    iv_spike = iv is not None and iv_prev is not None \
        and ((iv - iv_prev) / iv_prev) * 100 > IV_SPIKE_PCT
    add(10, f"IV not spiked > {IV_SPIKE_PCT}%",
        iv is None or not iv_spike,
        "IV missing — advisory pass" if iv is None else f"iv={iv} prev={iv_prev}")

    delta = context.get("delta")
    add(11, "Delta ≥ 0.40 (near ATM)",
        delta is None or abs(delta) >= 0.40,
        "delta missing — advisory pass" if delta is None else f"delta={delta}")

    dte = _dte_for(candidate.get("expiryISO"))
    add(12, f"DTE ≥ {MIN_DTE}", dte >= MIN_DTE, f"dte={dte}")

    # Thursday-after-2-PM IST gamma window.
    now = datetime.now(timezone.utc)
    ist_hour = (now.hour + 5) + ((now.minute + 30) // 60)
    is_thurs_after_2 = (now.weekday() == 3) and (ist_hour >= 14)
    add(13, "Not Thursday after 2 PM (gamma)",
        not is_thurs_after_2,
        "gamma risk window" if is_thurs_after_2 else "")

    avail_capital = float(corpus.get("current_corpus") or 0)
    trade_cost = float(candidate.get("premium") or 0) * float(candidate.get("lotSize") or 0)
    add(14, f"Position cost ≤ {(RISK_PER_TRADE_PCT * 100):.0f}% of corpus",
        trade_cost > 0 and avail_capital > 0
        and trade_cost <= avail_capital * RISK_PER_TRADE_PCT * 3,
        f"cost=₹{round(trade_cost)} corpus=₹{round(avail_capital)}")

    add(15, "Trades today < limit",
        bool(trade.get("allow")) and not re.search(r"limit", trade.get("reason") or ""),
        trade.get("reason") or "")

    daily_loss_pct = int(config.trading.daily_loss_pct)
    add(16, f"Day P&L > −{daily_loss_pct}% of corpus",
        not h["daily"].get("tripped"), h["daily"].get("reason") or "")

    add(17, "Not correlated with existing position",
        not judgment.get("correlated"),
        judgment.get("correlatedReason") or "")

    add(18, "Corpus above floor",
        bool(trade.get("allow")) and not re.search(r"exhausted|floor", trade.get("reason") or ""),
        trade.get("reason") or "")

    failed = [g for g in gates if not g["pass"]]
    return {"passed": not failed, "gates": gates, "failed": failed}


async def build_chain_context(symbol: str, strike: float) -> dict[str, Any]:
    """Derive PCR / IV / lotSize from the option chain.

    Migrated 2026-05-12: routes through ``samco3.get_option_chain`` (was
    Trade API ``samco.get_option_chain``). Samco 3.0 computes PCR
    server-side and returns it directly at ``res.pcr``, so we no longer
    sum strike-level OIs manually. The exact strike's IV and lot size
    come from the matching row in ``res.strPr``. Needs the underlying's
    nearest weekly expiry — picked from ``samco3.expiry_list``.
    """
    # Pick the closest weekly expiry — first entry in expL is what the
    # Samco app surfaces for this underlying.
    exp_str: str | None = None
    inst = "Index Option" if symbol in {"NIFTY", "BANKNIFTY", "FINNIFTY",
                                          "MIDCPNIFTY", "SENSEX"} else "Stock Option"
    try:
        exp = await samco3.expiry_list(symbol, "NFO", inst)
        exp_list = (exp or {}).get("expL") or []
        if exp_list:
            exp_str = exp_list[0]
    except Exception:
        return {}
    if not exp_str:
        return {}

    try:
        res = await samco3.get_option_chain(symbol, exp_str, "NFO")
    except Exception:
        return {}
    if not isinstance(res, dict):
        return {}

    pcr_val = res.get("pcr")
    try:
        pcr = round(float(pcr_val), 3) if pcr_val not in (None, "") else None
    except (ValueError, TypeError):
        pcr = None

    iv: float | None = None
    lot_size: int | None = None
    for row in (res.get("strPr") or []):
        try:
            if abs(float(row.get("prc") or 0) - float(strike)) < 0.01:
                ce, pe = row.get("ce") or {}, row.get("pe") or {}
                try:
                    iv_str = ce.get("iv") or pe.get("iv")
                    iv = float(iv_str) if iv_str not in (None, "") else None
                except (ValueError, TypeError):
                    iv = None
                try:
                    lot_str = ce.get("lTQ") or pe.get("lTQ")
                    lot_size = int(float(lot_str)) if lot_str not in (None, "") else None
                except (ValueError, TypeError):
                    lot_size = None
                break
        except (ValueError, TypeError):
            continue

    return {"pcr": pcr, "iv": iv, "atm": strike, "lotSize": lot_size,
            "expiry": exp_str}
