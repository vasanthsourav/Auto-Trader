"""Implied-volatility brain for the option-selling sleeve.

The chain doesn't expose IV, so we compute it from price via Black-Scholes
inversion, then track the daily ATM IV per index to build an IV-RANK
(percentile vs its own recent history). Credit selling only pays when IV is
RICH — so the sleeve sells when iv_rank is high and stands aside when it's
cheap. The rank needs ~2 weeks of history to mean something; until then the
sleeve leans on the credit/risk (RoR) proxy, and this quietly accumulates IV.

Public:
  implied_vol(price, spot, strike, t_years, is_call) -> annualized vol or None
  atm_iv(chain_rows, spot, dte_years) -> ATM implied vol
  record_iv(underlying, iv) / iv_rank(underlying, iv) -> 0..100 percentile
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("iv")
IST = timezone(timedelta(hours=5, minutes=30))
R = 0.065  # India risk-free ~6.5%

_DDL = """
CREATE TABLE IF NOT EXISTS iv_history (
  underlying VARCHAR(32) NOT NULL, day DATE NOT NULL, atm_iv DECIMAL(8,4),
  created_at DATETIME, PRIMARY KEY (underlying, day))"""


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(spot: float, strike: float, t: float, vol: float, is_call: bool, r: float = R) -> float:
    if t <= 0 or vol <= 0 or spot <= 0 or strike <= 0:
        return max(0.0, (spot - strike) if is_call else (strike - spot))
    d1 = (math.log(spot / strike) + (r + vol * vol / 2) * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    if is_call:
        return spot * _ncdf(d1) - strike * math.exp(-r * t) * _ncdf(d2)
    return strike * math.exp(-r * t) * _ncdf(-d2) - spot * _ncdf(-d1)


def implied_vol(price: float, spot: float, strike: float, t_years: float,
                is_call: bool, r: float = R) -> float | None:
    """Annualized implied vol via bisection. None if no extractable time value."""
    if price <= 0 or t_years <= 0:
        return None
    intrinsic = max(0.0, (spot - strike) if is_call else (strike - spot))
    if price <= intrinsic + 1e-4:
        return None
    lo, hi = 1e-3, 5.0
    for _ in range(64):
        mid = (lo + hi) / 2
        p = bs_price(spot, strike, t_years, mid, is_call, r)
        if abs(p - price) < 0.01:
            return round(mid, 4)
        if p > price:
            hi = mid
        else:
            lo = mid
    return round((lo + hi) / 2, 4)


def atm_iv(chain_rows: list[dict[str, Any]], spot: float, dte_years: float) -> float | None:
    """ATM implied vol = avg of the nearest-strike CE & PE IVs."""
    if not chain_rows or spot <= 0 or dte_years <= 0:
        return None
    row = min(chain_rows, key=lambda r: abs(float(r.get("prc", 0)) - spot))
    k = float(row.get("prc", 0))
    ce = float((row.get("ce") or {}).get("ltp") or 0)
    pe = float((row.get("pe") or {}).get("ltp") or 0)
    ivs = []
    cv = implied_vol(ce, spot, k, dte_years, True)
    pv = implied_vol(pe, spot, k, dte_years, False)
    if cv:
        ivs.append(cv)
    if pv:
        ivs.append(pv)
    return round(sum(ivs) / len(ivs), 4) if ivs else None


async def _ensure() -> None:
    await db.execute(_DDL, {})


async def record_iv(underlying: str, iv: float | None) -> None:
    if iv is None or iv <= 0:
        return
    await _ensure()
    day = datetime.now(IST).date().isoformat()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        "INSERT INTO iv_history (underlying,day,atm_iv,created_at) VALUES (:u,:d,:v,:t) "
        "ON DUPLICATE KEY UPDATE atm_iv=:v, created_at=:t",
        {"u": underlying, "d": day, "v": round(iv, 4), "t": now})


async def iv_rank(underlying: str, current_iv: float, lookback: int = 60) -> float | None:
    """Percentile (0-100) of current_iv vs the underlying's IV history. None
    until there are >= 8 history points (rank isn't meaningful before that)."""
    await _ensure()
    cutoff = (datetime.now(IST).date() - timedelta(days=lookback)).isoformat()
    rows = await db.query(
        "SELECT atm_iv FROM iv_history WHERE underlying=:u AND day>=:c", {"u": underlying, "c": cutoff})
    vals = [float(r["atm_iv"]) for r in rows if r["atm_iv"]]
    if len(vals) < 8:
        return None
    below = sum(1 for v in vals if v <= current_iv)
    return round(below / len(vals) * 100, 1)
