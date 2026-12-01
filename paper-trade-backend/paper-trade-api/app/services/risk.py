"""
Risk math — daily P&L cap, position-cost cap, lot-sizing helpers.
Python port of `src/core/risk.js`.
"""

from __future__ import annotations

from typing import Any

from app.repositories import corpus as corpus_data
from config.config_context import config

DAILY_LOSS_PCT = config.trading.daily_loss_pct / 100
RISK_PER_TRADE_PCT = config.trading.risk_per_trade_pct / 100


async def daily_floor(uid: str) -> float:
    """How far in the red the day is allowed to go before the circuit trips."""
    c = await corpus_data.get_corpus(uid) or {}
    return -float(c.get("current_corpus") or 0) * DAILY_LOSS_PCT


async def cost_cap(uid: str) -> float:
    """Max ₹ the next single trade may cost (3× the per-trade pct cap)."""
    c = await corpus_data.get_corpus(uid) or {}
    return float(c.get("current_corpus") or 0) * RISK_PER_TRADE_PCT * 3


async def evaluate(uid: str, *, premium: float, lot_size: int) -> dict[str, Any]:
    cost = float(premium) * int(lot_size)
    cap = await cost_cap(uid)
    return {
        "tradeCost": round(cost, 2),
        "costCap": round(cap, 2),
        "withinCap": cost <= cap,
    }


# ── Drawdown-adaptive throttle (Theme 6, 2026-06-29) ─────────────────────
# The day-peak lock is binary (full size → HALT). This de-risks SMOOTHLY:
# once the day's profit peak is armed, each new trade is sized down in
# proportion to how far the day has given back toward the lock floor — so the
# book shrinks risk into a fading day instead of slamming the brakes at the end.
import structlog as _structlog
_log = _structlog.get_logger("risk")
THROTTLE_FLOOR = 0.3   # never throttle new entries below 30% (the lock does the rest)


async def drawdown_throttle(uid: str) -> dict[str, Any]:
    """Size multiplier in [0.3, 1.0] that shrinks as the day gives back its peak."""
    c = await corpus_data.get_corpus(uid) or {}
    peak = float(c.get("peak_total_pnl_today") or 0)
    realised = float(c.get("realised_pnl_today") or 0)
    t = config.trading
    arm = float(getattr(t, "day_peak_arm_inr", 10000) or 10000)
    if peak < arm:
        return {"mult": 1.0, "reason": f"peak ₹{peak:,.0f} < arm ₹{arm:,.0f}"}
    drop_abs = float(getattr(t, "day_peak_drop_abs_inr", 15000) or 15000)
    drop_pct = float(getattr(t, "day_peak_drop_pct", 40) or 40)
    floor = min(drop_abs, peak * drop_pct / 100)
    giveback = peak - realised
    if giveback <= 0 or floor <= 0:
        return {"mult": 1.0, "reason": "at/above peak", "giveback": round(giveback)}
    frac = min(1.0, giveback / floor)
    mult = round(max(THROTTLE_FLOOR, 1.0 - frac * 0.7), 2)
    if mult < 1.0:
        _log.info("drawdown_throttle", mult=mult, giveback=round(giveback), floor=round(floor))
    return {"mult": mult, "giveback": round(giveback), "floor": round(floor),
            "frac": round(frac, 2), "reason": f"gave back ₹{giveback:,.0f} of ₹{floor:,.0f} floor"}
