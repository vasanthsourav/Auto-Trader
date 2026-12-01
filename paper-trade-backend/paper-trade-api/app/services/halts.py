"""
Halt conditions blocking new trade entries. Python port of `src/core/halts.js`.

Three layers:
  - Event blackout (global, from `calendar_events` table)
  - Consecutive-loss halt (per-user, from `corpus_accounts.consecutive_losses`)
  - Daily-loss circuit (per-user, from `corpus_accounts.realised_pnl_today`)
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from app.repositories import corpus as corpus_data
from app.database import client as db
from config.config_context import config


MAX_CONSEC_LOSSES = config.trading.max_consec_losses
DAILY_LOSS_PCT = config.trading.daily_loss_pct / 100
WEEKLY_LOSS_PCT = config.trading.weekly_loss_pct / 100
MONTHLY_LOSS_PCT = config.trading.monthly_loss_pct / 100
BLACKOUT_MIN = config.trading.blackout_min

# Rolling-30d loss circuit — REMOVED from the paper book on operator directive
# (2026-09-23, "remove the monthly loss limit"). Set ITB_MONTHLY_LOSS_CIRCUIT=1
# to restore it.
#
# Why it had to go: it measures `paper_trades.pnl` over 30 days against
# -50% x corpus, and STALE_SQUAREOFF rows count toward that sum. Those rows are
# infrastructure artifacts by definition — they only exist when a session-close
# cron was missed — so an outage silently spends the book's risk budget. On
# 2026-09-23 AB10003 sat at -381,900 against a -328,782 floor with -182,108 of
# it STALE_SQUAREOFF; excluding those artifacts the book was at -199,792 and the
# circuit would never have tripped. It was blocking every stock-option entry at
# 50-59% conviction on the MEASUREMENT book, which also contradicts the standing
# "paper has no limits" directive (2026-08-13).
#
# SCOPE: paper only. Nothing in app/live_sleeve or app/live_execution imports
# this module — real money runs its own breakers in live_sleeve/trader.py and
# live_settings.day_loss_cap_inr, none of which read this flag.
MONTHLY_LOSS_CIRCUIT_ENABLED = os.getenv("ITB_MONTHLY_LOSS_CIRCUIT", "1") == "1"

# Consecutive-loss halt and rolling-7d weekly circuit — OFF on paper by default
# (2026-11-17), same reasoning as the monthly circuit above and the standing
# "paper has no limits" directive (2026-08-13). They had survived that cleanup:
# since 19-Sep they refused ~70k paper decisions ("6 consecutive losses —
# halted for the day" 59,640; "weekly loss hit" 8,826), so after a bad morning
# the afternoon was never recorded. They would also break the running A/Bs — a
# loose arm that strings 6 losses stops while its control keeps trading.
# Both are still COMPUTED and reported (losses / pnl_7d), only the verdict is
# suppressed. Paper only: nothing in live_sleeve/live_execution imports this
# module (rms.py, its other user, serves the paper equity broker).
CONSEC_LOSS_HALT_ENABLED = os.getenv("ITB_PAPER_CONSEC_LOSS_HALT", "0") == "1"
WEEKLY_LOSS_CIRCUIT_ENABLED = os.getenv("ITB_WEEKLY_LOSS_CIRCUIT", "0") == "1"


async def _load_events_in_window() -> list[dict[str, Any]]:
    """Load events whose event_time is within ±BLACKOUT_MIN minutes of now."""
    rows = await db.query(
        """SELECT event_key, name, event_time, impact, category
           FROM calendar_events
           WHERE event_time BETWEEN
             DATE_SUB(UTC_TIMESTAMP(), INTERVAL :w MINUTE)
             AND DATE_ADD(UTC_TIMESTAMP(), INTERVAL :w MINUTE)""",
        {"w": BLACKOUT_MIN},
    )
    return list(rows)


async def is_event_blackout(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    events = await _load_events_in_window()
    window_s = BLACKOUT_MIN * 60
    for e in events:
        et = e.get("event_time")
        if hasattr(et, "tzinfo") and et.tzinfo is None:
            et = et.replace(tzinfo=timezone.utc)
        if not isinstance(et, datetime):
            continue
        diff = abs((now - et).total_seconds())
        if diff <= window_s:
            return {
                "blackout": True,
                "event": {"name": e.get("name"), "datetime": et.isoformat()},
                "minutesAway": round((et - now).total_seconds() / 60),
            }
    return {"blackout": False}


async def check_consecutive_loss_halt(uid: str | None) -> dict[str, Any]:
    if not uid:
        return {"halted": False, "losses": 0}
    c = await corpus_data.get_corpus(uid) or {}
    losses = int(c.get("consecutive_losses") or 0)
    if losses >= MAX_CONSEC_LOSSES and CONSEC_LOSS_HALT_ENABLED:
        return {"halted": True, "losses": losses,
                "reason": f"{losses} consecutive losses — halted for the day"}
    return {"halted": False, "losses": losses}


async def check_daily_loss_circuit(uid: str | None) -> dict[str, Any]:
    if not uid:
        return {"tripped": False}
    c = await corpus_data.get_corpus(uid)
    if not c:
        return {"tripped": False}
    floor = -(float(c["current_corpus"]) * DAILY_LOSS_PCT)
    today = float(c.get("realised_pnl_today") or 0)
    if today <= floor:
        return {"tripped": True,
                "reason": f"daily loss hit ₹{today} (floor ₹{floor:.0f})"}
    return {"tripped": False, "floor": floor}


async def _rolling_realised_pnl(uid: str, days: int) -> float:
    """Sum realised P&L from paper_trades whose ``exit_time`` lies inside
    the last ``days`` 24h-windows. Aggregated from the trade log (not the
    corpus_today counter) so weekly/monthly stay correct across midnights
    and through the daily counter reset.
    """
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        """SELECT COALESCE(SUM(pnl), 0) AS p
             FROM paper_trades
            WHERE user_id = :u
              AND exit_time > DATE_SUB(UTC_TIMESTAMP(), INTERVAL :d DAY)""",
        {"u": user_id, "d": int(days)},
    )
    return float(row["p"]) if row and row.get("p") is not None else 0.0


async def check_weekly_loss_circuit(uid: str | None) -> dict[str, Any]:
    """BRD 4.5.3 — rolling-7d loss cap. Trips when cumulative realised
    P&L over the last 7d falls below ``-WEEKLY_LOSS_PCT × corpus``."""
    if not uid:
        return {"tripped": False}
    c = await corpus_data.get_corpus(uid)
    if not c:
        return {"tripped": False}
    floor = -(float(c["current_corpus"]) * WEEKLY_LOSS_PCT)
    week = await _rolling_realised_pnl(uid, 7)
    if week <= floor and WEEKLY_LOSS_CIRCUIT_ENABLED:
        return {"tripped": True, "pnl_7d": week, "floor": floor,
                "reason": f"weekly loss hit ₹{week:.0f} (floor ₹{floor:.0f})"}
    return {"tripped": False, "pnl_7d": week, "floor": floor}


async def check_monthly_loss_circuit(uid: str | None) -> dict[str, Any]:
    """BRD 4.5.3 — rolling-30d loss cap. Same model as weekly, wider
    window.

    DISABLED by default since 2026-09-23 — see MONTHLY_LOSS_CIRCUIT_ENABLED.
    The 30d figure is still computed and returned when a corpus is available,
    so the dashboards and /api/halts keep REPORTING it; only the `tripped`
    verdict is suppressed. Reporting without blocking is deliberate: the number
    is worth watching, it just must not halt the measurement book.
    """
    if not uid:
        return {"tripped": False}
    c = await corpus_data.get_corpus(uid)
    if not c:
        return {"tripped": False}
    if not MONTHLY_LOSS_CIRCUIT_ENABLED:
        floor = -(float(c["current_corpus"]) * MONTHLY_LOSS_PCT)
        month = await _rolling_realised_pnl(uid, 30)
        return {"tripped": False, "pnl_30d": month, "floor": floor,
                "disabled": True,
                "note": ("monthly loss circuit disabled "
                         "(ITB_MONTHLY_LOSS_CIRCUIT=0) — reported, not enforced")}
    floor = -(float(c["current_corpus"]) * MONTHLY_LOSS_PCT)
    month = await _rolling_realised_pnl(uid, 30)
    if month <= floor:
        return {"tripped": True, "pnl_30d": month, "floor": floor,
                "reason": f"monthly loss hit ₹{month:.0f} (floor ₹{floor:.0f})"}
    return {"tripped": False, "pnl_30d": month, "floor": floor}


async def check_day_peak_lock(uid: str | None) -> dict[str, Any]:
    """Day-peak P&L lock state — single source of truth on
    ``corpus_accounts.day_peak_lock_tripped``. ``entry.place_entry``
    consults a finer-grained helper (``preferred_side_after_trip``) to
    allow opposite-side re-entries when NIFTY bias flips; this halt
    just reports the raw tripped flag for callers that want a yes/no."""
    if not uid:
        return {"tripped": False}
    # Local import avoids circular: day_peak_lock imports samco3 + push
    # which pull config that imports halts indirectly via other paths.
    from . import day_peak_lock as dpl
    state = await dpl.get_state(uid)
    if not state.get("tripped"):
        return {"tripped": False, "peak": state.get("peak", 0),
                "total": state.get("total", 0),
                "headroom": state.get("headroom")}
    return {"tripped": True, "reason": state.get("reason")
            or "day-peak P&L lock tripped"}


async def all_halts(uid: str | None) -> dict[str, Any]:
    blackout = await is_event_blackout()
    consec = await check_consecutive_loss_halt(uid)
    daily = await check_daily_loss_circuit(uid)
    weekly = await check_weekly_loss_circuit(uid)
    monthly = await check_monthly_loss_circuit(uid)
    day_peak = await check_day_peak_lock(uid)
    blocked = (blackout["blackout"] or consec["halted"]
               or daily.get("tripped", False)
               or weekly.get("tripped", False)
               or monthly.get("tripped", False)
               or day_peak.get("tripped", False))
    reasons = []
    if blackout["blackout"]:
        reasons.append(f"Event blackout: {blackout['event']['name']}")
    if consec["halted"]:
        reasons.append(consec["reason"])
    if daily.get("tripped"):
        reasons.append(daily["reason"])
    if weekly.get("tripped"):
        reasons.append(weekly["reason"])
    if monthly.get("tripped"):
        reasons.append(monthly["reason"])
    if day_peak.get("tripped"):
        reasons.append(day_peak["reason"])
    return {
        "blocked": blocked, "reasons": reasons,
        "blackout": blackout, "consec": consec, "daily": daily,
        "weekly": weekly, "monthly": monthly, "dayPeak": day_peak,
    }
