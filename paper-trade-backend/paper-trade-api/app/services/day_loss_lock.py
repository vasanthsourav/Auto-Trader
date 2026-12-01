"""
Day-Loss Lock — cap the red days. (2026-07-03, user directive)

The 90%-green-days goal has two halves. day_profit_lock banks the green
days; this caps the red ones — one uncapped loser can erase three banked
winners, so the ~10% of days that go wrong must stay SMALL.

On every monitor tick (after the profit lock, same freshness):

1. total = realised_pnl_today + Σ open unrealised (positions + spreads).
2. If not locked today and total ≤ −max_loss (user profile
   ``dayMaxLossInr`` → analyst-tunable DAY_MAX_LOSS_INR, default ₹15,000;
   ≤0 disables):
     • close EVERY open paper position — unlike the profit lock, losers
       are NOT left running: the day is already lost, the job now is to
       stop it getting worse (reason ``DAY_LOSS_LOCK``),
     • close every open credit spread (same reason),
     • persist the lock row — entry gates refuse new entries all day,
     • push a "day stopped" alert.

State lives in ``day_loss_locks`` keyed (user_id, day) — a new day is a
new key, no reset job needed.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from . import paper_broker
from . import push
from .user_context import using_uid
from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("day-loss-lock")

IST = timezone(timedelta(hours=5, minutes=30))
DAY_MAX_LOSS_INR = float(os.getenv("ITB_DAY_MAX_LOSS_INR", "15000"))

# Master switch for the paper day-loss lock (2026-07-13, user directive: "we
# already have day-loss in check, we don't need this option"). It was also
# tripping on PHANTOM iron-condor marks — a −₹58,641 trigger vs −₹1,432 of real
# loss. When 0: max_loss()→0 (tick no-ops, get_state shows disabled) and
# is_locked()→False (any leftover lock row can't keep blocking entries). The
# LIVE day-loss cap (live_settings.dayLossCapInr, checked in trader.preflight)
# is a SEPARATE mechanism and is unaffected. Flip to 1 + restart to re-enable.
# DEFAULT OFF FOR PAPER (2026-08-13, user directive: "for paper trade no limit
# as needed as we intend to train with the dataset — eliminate day loss budget
# from paper alone").
#
# This lock is PAPER-ONLY — it is ticked from services/monitor.py and read by
# the summary endpoint; real money is capped separately by
# live_settings.dayLossCapInr, which is untouched.
#
# Paper is the MEASUREMENT book. Halting it after a bad morning stops the
# afternoon's trades from ever being recorded, which biases every study built
# on that data toward good days and silently shrinks the sample exactly when
# the interesting behaviour is happening. Paper measures; live restricts.
DAY_LOSS_LOCK_ENABLED = os.getenv("ITB_DAY_LOSS_LOCK_ENABLED", "0") == "1"

_DDL = """
CREATE TABLE IF NOT EXISTS day_loss_locks (
  user_id BIGINT UNSIGNED NOT NULL, day DATE NOT NULL,
  locked_at DATETIME, total_at_lock DECIMAL(14,2), max_loss_inr DECIMAL(14,2),
  positions_closed INT, spreads_closed INT,
  PRIMARY KEY (user_id, day))"""


def _now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(IST).date().isoformat()


async def _ensure() -> None:
    await db.execute(_DDL, {})


async def max_loss(uid: str) -> float:
    """Profile override wins (Goal settings), then tuning store, then env.
    Returns 0 (→ disabled everywhere) when the master switch is off."""
    if not DAY_LOSS_LOCK_ENABLED:
        return 0.0
    from app.services import analyst
    profile = await users_data.get_profile(uid) or {}
    v = profile.get("dayMaxLossInr")
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    # Opt-in (2026-07-15): when the global env default is 0, do NOT fall back to a
    # non-zero TUNABLES default — only accounts with their OWN cap (profile
    # dayMaxLossInr, e.g. AB10003 ₹75k) enable the lock, so re-enabling it can't
    # silently impose a tight cap on every other paper account.
    if DAY_MAX_LOSS_INR <= 0:
        return 0.0
    return float(await analyst.tuned("DAY_MAX_LOSS_INR", DAY_MAX_LOSS_INR))


async def _combined_total(user_id: int) -> float:
    """Day P&L from the canonical pnl module (2026-07-03) — one
    definition across tiles, locks and scoreboards."""
    from app.services import pnl as pnl_svc
    row = await db.query_one(
        "SELECT samco_uid FROM users WHERE id = :i", {"i": user_id})
    uid = (row or {}).get("samco_uid")
    return await pnl_svc.day_total(uid) if uid else 0.0


async def is_locked(uid: str) -> bool:
    if not DAY_LOSS_LOCK_ENABLED:
        return False
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT 1 x FROM day_loss_locks WHERE user_id=:u AND day=:d",
        {"u": user_id, "d": _today()})
    return bool(row)


async def get_state(uid: str) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT * FROM day_loss_locks WHERE user_id=:u AND day=:d",
        {"u": user_id, "d": _today()})
    limit = await max_loss(uid)
    total = await _combined_total(user_id)
    return {
        "locked": bool(row) and DAY_LOSS_LOCK_ENABLED,
        "lockedAt": (row or {}).get("locked_at"),
        "totalAtLock": float(row["total_at_lock"]) if row else None,
        "maxLoss": limit,
        "enabled": limit > 0,
        "total": total,
        "headroom": round(total + limit, 2) if limit > 0 else None,
    }


async def tick(uid: str) -> dict[str, Any] | None:
    """One pass. Fires at most once per (uid, day)."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    if await is_locked(uid):
        return None
    limit = await max_loss(uid)
    if limit <= 0:
        return None
    total = await _combined_total(user_id)
    if total > -limit:
        return None

    # The day is lost — flatten EVERYTHING and stop.
    closed_positions = 0
    rows = await db.query(
        "SELECT symbol FROM paper_positions WHERE user_id=:u AND status='OPEN'",
        {"u": user_id})
    for r in rows:
        try:
            await paper_broker.close_position(r["symbol"], "DAY_LOSS_LOCK")
            closed_positions += 1
        except Exception as e:  # noqa: BLE001
            log.error("day_loss_close_failed", uid=uid, symbol=r["symbol"], err=str(e))
    closed_spreads = 0
    from . import spread_broker
    for s in await spread_broker.list_open_spreads(uid):
        res = await spread_broker.close_spread(uid, s["spread_key"], "DAY_LOSS_LOCK")
        if res.get("ok"):
            closed_spreads += 1

    await db.execute(
        """INSERT IGNORE INTO day_loss_locks
             (user_id, day, locked_at, total_at_lock, max_loss_inr,
              positions_closed, spreads_closed)
           VALUES (:u,:d,:t,:tot,:ml,:pc,:sc)""",
        {"u": user_id, "d": _today(), "t": _now_str(), "tot": total,
         "ml": limit, "pc": closed_positions, "sc": closed_spreads})
    log.warning("day_loss_locked", uid=uid, total=total, max_loss=limit,
                positions_closed=closed_positions, spreads_closed=closed_spreads)
    try:
        with using_uid(uid):
            await push.notify({
                "event": "day_loss_lock",
                "title": f"🛑 Day stopped — ₹{total:,.0f} ≤ −₹{limit:,.0f}",
                "message": (
                    f"Daily max loss hit. Flattened {closed_positions} position(s) "
                    f"and {closed_spreads} spread(s); no new entries today. A small "
                    f"red day is a rounding error against the 90% goal — an uncapped "
                    f"one erases three banked days."),
                "priority": 2,
            })
    except Exception as e:  # noqa: BLE001
        log.warning("day_loss_push_failed", uid=uid, err=str(e))
    return {"locked": True, "total": total, "max_loss": limit,
            "positions_closed": closed_positions, "spreads_closed": closed_spreads}
