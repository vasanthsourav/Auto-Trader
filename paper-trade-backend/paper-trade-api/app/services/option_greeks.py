"""Black-Scholes pricing and delta — for stops anchored to the UNDERLYING.

WHY THIS EXISTS
---------------
The stop is currently a fixed percentage of the option premium (30%). That is
not one rule; it is a different rule on every contract. Measured across 1,418
closed trades, a 30% stop on a Rs 15 option fires on a fraction of a percent of
underlying movement — inside the spread, pure noise — while the same 30% on a
Rs 600 contract needs a major directional move. It is a hair-trigger at one end
and a barn door at the other, and SL_HIT is the book's dominant loss at an
average of -Rs 9,062 since 03-Aug.

The bounce strategy already knows where it is wrong: the trade is invalidated
when the underlying breaks the extreme it bounced off (`refLevel` in
bounce_detector / mcx_bounce). This module converts that UNDERLYING level into a
premium level, so the stop sits where the thesis fails rather than at an
arbitrary percentage.

WHY REPRICE RATHER THAN STEP BY DELTA
-------------------------------------
The obvious approach — premium_stop = entry - delta * (spot - invalidation) — is
a linear approximation, and options are convex. Over a move large enough to
invalidate a setup, gamma matters: a linear step materially overstates how much
premium survives, which would place the stop too tight. So the option is simply
REPRICED at the invalidation spot. Delta is still exposed because it is useful
for sizing and for reasoning, but it is not what the stop is built on.

The broker chain supplies `iv` but no greeks, so everything here is computed
locally. No new upstream dependency.

NOT WIRED IN. Built 2026-08-10 and deliberately left unused: exit-path changes
must not be deployed mid-session (see monitor._time_stop_hit for what that costs).
"""

from __future__ import annotations

import math
import os
from typing import Any

import structlog

log = structlog.get_logger("option-greeks")

# Indian risk-free proxy. The number barely matters for intraday expiries — at
# 7 days it moves a price by well under a rupee — but it is exposed rather than
# hidden so nobody has to guess what was assumed.
RISK_FREE = float(os.getenv("ITB_RISK_FREE_RATE", "0.065"))
MIN_DTE_YEARS = 1.0 / (365.0 * 24.0 * 6.0)     # ~10 minutes; avoids div-by-zero at expiry


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _d1_d2(spot: float, strike: float, t_years: float, iv: float
           ) -> tuple[float, float] | None:
    if spot <= 0 or strike <= 0 or iv <= 0 or t_years <= 0:
        return None
    vt = iv * math.sqrt(t_years)
    if vt <= 0:
        return None
    d1 = (math.log(spot / strike) + (RISK_FREE + 0.5 * iv * iv) * t_years) / vt
    return d1, d1 - vt


def price(spot: float, strike: float, dte_days: float, iv_pct: float,
          is_call: bool) -> float | None:
    """Black-Scholes premium. `iv_pct` is a percentage (17.1 means 17.1%)."""
    t = max(float(dte_days) / 365.0, MIN_DTE_YEARS)
    iv = float(iv_pct) / 100.0
    dd = _d1_d2(float(spot), float(strike), t, iv)
    if dd is None:
        return None
    d1, d2 = dd
    disc = math.exp(-RISK_FREE * t)
    if is_call:
        return float(spot) * _norm_cdf(d1) - float(strike) * disc * _norm_cdf(d2)
    return float(strike) * disc * _norm_cdf(-d2) - float(spot) * _norm_cdf(-d1)


def delta(spot: float, strike: float, dte_days: float, iv_pct: float,
          is_call: bool) -> float | None:
    """Option delta. CE in (0,1), PE in (-1,0)."""
    t = max(float(dte_days) / 365.0, MIN_DTE_YEARS)
    dd = _d1_d2(float(spot), float(strike), t, float(iv_pct) / 100.0)
    if dd is None:
        return None
    d1, _ = dd
    return _norm_cdf(d1) if is_call else _norm_cdf(d1) - 1.0


def stop_from_invalidation(*, entry_premium: float, spot: float,
                           invalidation_spot: float, strike: float,
                           dte_days: float, iv_pct: float, is_call: bool,
                           max_loss_pct: float = 60.0) -> dict[str, Any] | None:
    """Premium level at which the SETUP is invalidated.

    Reprices the option at `invalidation_spot` (the level whose breach means the
    bounce failed) and scales that theoretical price onto the ACTUAL entry
    premium — so model error in the absolute price cancels, and only the modelled
    RATIO is used. `max_loss_pct` is a hard floor: a structural stop must never
    imply a worse loss than the book already tolerates.
    """
    try:
        p_now = price(spot, strike, dte_days, iv_pct, is_call)
        p_inv = price(invalidation_spot, strike, dte_days, iv_pct, is_call)
        if not p_now or p_now <= 0 or p_inv is None:
            return None
        ratio = max(0.0, p_inv / p_now)
        stop = float(entry_premium) * ratio
        floor = float(entry_premium) * (1.0 - max_loss_pct / 100.0)
        capped = stop < floor
        return {
            "stopPremium": round(max(stop, floor), 2),
            "impliedLossPct": round((1.0 - max(ratio, 1.0 - max_loss_pct / 100.0)) * 100.0, 2),
            "modelRatio": round(ratio, 4),
            "cappedByMaxLoss": capped,
            "delta": (lambda d: round(d, 4) if d is not None else None)(
                delta(spot, strike, dte_days, iv_pct, is_call)),
        }
    except Exception as e:  # noqa: BLE001 — a pricing miss must never break an exit
        log.debug("stop_from_invalidation_failed", err=str(e)[:110])
        return None
