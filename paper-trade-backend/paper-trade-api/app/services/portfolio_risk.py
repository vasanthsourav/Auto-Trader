"""Portfolio risk analytics (2026-07-13).

Sizing by lots / mandates ignores portfolio-level risk. This surfaces it: net
Greeks (delta/vega/theta), concentration (is the book 80% in one underlying?),
directional tilt (silently all-bullish?), premium-at-risk, and live drawdown
from the day's peak. Every field is best-effort and degrades gracefully — a
missing spot/IV drops that position's Greeks but never breaks the read.

Greeks reuse the Black-Scholes core in app/services/iv.py. For a LONG option the
book is long delta on calls / short delta on puts, and long vega + short theta.
"""

from __future__ import annotations

import math
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from app.services import iv as iv_svc

log = structlog.get_logger("portfolio_risk")

R = getattr(iv_svc, "R", 0.065)


def greeks(spot: float, strike: float, t_years: float, vol: float,
           is_call: bool) -> dict[str, float]:
    """Per-contract Black-Scholes delta / vega (per 1% IV) / theta (per day)."""
    if spot <= 0 or strike <= 0 or t_years <= 0 or vol <= 0:
        return {"delta": 0.0, "vega": 0.0, "theta": 0.0}
    sq = vol * math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (R + 0.5 * vol * vol) * t_years) / sq
    d2 = d1 - sq
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    delta = iv_svc._ncdf(d1) if is_call else iv_svc._ncdf(d1) - 1.0
    vega = spot * pdf * math.sqrt(t_years) / 100.0
    theta = (-(spot * pdf * vol) / (2 * math.sqrt(t_years))
             - (R * strike * math.exp(-R * t_years)
                * iv_svc._ncdf(d2 if is_call else -d2))) / 365.0
    return {"delta": delta, "vega": vega, "theta": theta}


async def _spot_for(underlying: str) -> float:
    """Best-effort live spot/futures price for an underlying (cached by samco3)."""
    try:
        from app.services import samco3
        q = await samco3.get_quote(underlying)
        return float((q or {}).get("ltp") or 0)
    except Exception:  # noqa: BLE001
        return 0.0


async def compute(uid: str) -> dict[str, Any]:
    from app.live_sleeve.execute import contract_meta
    from datetime import datetime, date
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT symbol, side, qty, entry_price, unrealised FROM paper_positions "
        "WHERE user_id = :u AND status = 'OPEN'", {"u": user_id})

    net = {"delta": 0.0, "vega": 0.0, "theta": 0.0}
    by_underlying: dict[str, float] = {}
    ce_notional = pe_notional = 0.0
    premium_at_risk = 0.0          # long options: max loss = premium paid
    spot_cache: dict[str, float] = {}
    greeked = 0

    for r in rows:
        sym = str(r["symbol"]); qty = float(r["qty"] or 0)
        entry = float(r["entry_price"] or 0); unreal = float(r["unrealised"] or 0)
        m = contract_meta(sym) or {}
        und = (m.get("sn") or sym.split(" ")[0]).upper()
        opt = (m.get("optType") or ("CE" if sym.upper().endswith("CE")
                                    else "PE" if sym.upper().endswith("PE") else "")).upper()
        notional = abs(entry * qty)
        by_underlying[und] = by_underlying.get(und, 0.0) + notional
        premium_at_risk += notional     # long book: worst case is total premium
        if opt == "CE":
            ce_notional += notional
        elif opt == "PE":
            pe_notional += notional
        # Greeks — best-effort (needs spot + strike + expiry + a workable IV).
        try:
            strike = float(m.get("strPrc") or 0)
            exp_raw = m.get("exp") or ""
            exp_d = None
            for fmt in ("%d/%m/%y", "%d%b%Y", "%Y-%m-%d"):
                try:
                    exp_d = datetime.strptime(exp_raw, fmt).date(); break
                except ValueError:
                    continue
            t = (max(1, (exp_d - date.today()).days) / 365.0) if exp_d else None
            if und not in spot_cache:
                spot_cache[und] = await _spot_for(und)
            spot = spot_cache[und]
            ltp = entry + (unreal / qty if qty else 0)      # current option mark
            if strike > 0 and t and spot > 0 and ltp > 0:
                vol = iv_svc.implied_vol(ltp, spot, strike, t, opt == "CE") or 0.0
                if vol > 0:
                    g = greeks(spot, strike, t, vol, opt == "CE")
                    net["delta"] += g["delta"] * qty
                    net["vega"] += g["vega"] * qty
                    net["theta"] += g["theta"] * qty
                    greeked += 1
        except Exception:  # noqa: BLE001 — Greeks are a bonus, never fatal
            pass

    total_notional = sum(by_underlying.values()) or 1.0
    conc = sorted(({"underlying": u, "pct": round(100 * n / total_notional, 1),
                    "notional": round(n)} for u, n in by_underlying.items()),
                  key=lambda x: -x["pct"])
    hhi = round(sum((n / total_notional) ** 2 for n in by_underlying.values()), 3)

    # Live drawdown from the day's peak (corpus_accounts high-water mark).
    dd = await db.query_one(
        "SELECT current_corpus, peak_total_pnl_today, realised_pnl_today "
        "FROM corpus_accounts WHERE user_id = :u", {"u": user_id})
    peak = float((dd or {}).get("peak_total_pnl_today") or 0)
    from app.services import pnl as pnl_svc
    day = await pnl_svc.day_total(uid)
    drawdown = round(peak - day, 2) if peak > 0 else 0.0

    tilt = ("bullish" if ce_notional > pe_notional * 1.2
            else "bearish" if pe_notional > ce_notional * 1.2 else "balanced")

    return {
        "positions": len(rows),
        "netGreeks": {k: round(v, 2) for k, v in net.items()},
        "greekedPositions": greeked,
        "premiumAtRisk": round(premium_at_risk),
        "concentration": {"top": conc[:5], "hhi": hhi,
                          "maxSingle": conc[0]["pct"] if conc else 0.0},
        "directional": {"tilt": tilt, "ceNotional": round(ce_notional),
                        "peNotional": round(pe_notional)},
        "drawdown": {"fromPeak": drawdown, "dayTotal": round(day, 2),
                     "peakToday": round(peak, 2)},
    }


async def concentration_ok(uid: str, underlying: str, *, cap_pct: float = 40.0) -> dict[str, Any]:
    """Would adding to `underlying` push it past `cap_pct` of the open book?
    A soft guard the entry path can consult to avoid a lopsided book."""
    try:
        rep = await compute(uid)
        cur = next((c["pct"] for c in rep["concentration"]["top"]
                    if c["underlying"] == (underlying or "").upper()), 0.0)
        return {"ok": cur < cap_pct, "current": cur, "cap": cap_pct}
    except Exception:  # noqa: BLE001
        return {"ok": True, "current": 0.0, "cap": cap_pct}
