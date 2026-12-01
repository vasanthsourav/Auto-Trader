"""
Day-Profit Target Lock — bank the day once it's green enough. (2026-07-02)

The 90%-green-days goal is a VARIANCE-CAPPING problem, not a
profit-maximizing one: a day that ends +₹3k counts exactly the same as one
that ends +₹55k, and the days that hurt are the ones that were green at
11:00 and red at close (+₹27k → −₹45k realized, 2026-07-02). The day-peak
lock (day_peak_lock.py) protects against giving back a PEAK; this locks a
TARGET: once combined day P&L ≥ the target, we take the win off the table.

On every monitor tick (after day_peak_lock, same freshness guarantees):

1. total = realised_pnl_today + Σ open unrealised (positions + spreads).
2. If not yet locked today and total ≥ target (analyst-tunable
   DAY_PROFIT_TARGET_INR, default ₹6,000; ≤0 disables):
     • square off every OPEN paper position with unrealised > 0
       (reason ``DAY_PROFIT_LOCK``) — losers keep their own SL/target,
     • close every OPEN credit spread with unrealised > 0 (same reason),
     • persist the lock row — ``entry.place_entry`` and the momentum→spread
       path refuse new entries for the rest of the session,
     • push a "day banked" alert.

State lives in its own table keyed (user_id, day) — no daily reset job
needed; a new day is simply a new key.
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

log = structlog.get_logger("day-profit-lock")

IST = timezone(timedelta(hours=5, minutes=30))
# Default raised 6000 → 25000 (user directive 2026-07-03).
DAY_PROFIT_TARGET_INR = float(os.getenv("ITB_DAY_PROFIT_TARGET_INR", "25000"))

_DDL = """
CREATE TABLE IF NOT EXISTS day_profit_locks (
  user_id BIGINT UNSIGNED NOT NULL, day DATE NOT NULL,
  locked_at DATETIME, total_at_lock DECIMAL(14,2), target_inr DECIMAL(14,2),
  positions_closed INT, spreads_closed INT,
  PRIMARY KEY (user_id, day))"""


def _now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(IST).date().isoformat()


async def _ensure() -> None:
    await db.execute(_DDL, {})


async def _target(uid: str) -> float:
    """Profile override wins (per-user Goal settings, 2026-07-03), then the
    analyst tuning store, then env/default."""
    from app.services import analyst
    profile = await users_data.get_profile(uid) or {}
    v = profile.get("dayProfitTargetInr")
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    return float(await analyst.tuned("DAY_PROFIT_TARGET_INR", DAY_PROFIT_TARGET_INR))


async def _combined_total(user_id: int) -> float:
    """Day P&L from the canonical pnl module (2026-07-03) — one
    definition across tiles, locks and scoreboards."""
    from app.services import pnl as pnl_svc
    row = await db.query_one(
        "SELECT samco_uid FROM users WHERE id = :i", {"i": user_id})
    uid = (row or {}).get("samco_uid")
    return await pnl_svc.day_total(uid) if uid else 0.0


async def is_locked(uid: str) -> bool:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT 1 x FROM day_profit_locks WHERE user_id=:u AND day=:d",
        {"u": user_id, "d": _today()})
    return bool(row)


async def get_state(uid: str) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT * FROM day_profit_locks WHERE user_id=:u AND day=:d",
        {"u": user_id, "d": _today()})
    target = await _target(uid)
    total = await _combined_total(user_id)
    return {
        "locked": bool(row),
        "lockedAt": (row or {}).get("locked_at"),
        "totalAtLock": float(row["total_at_lock"]) if row else None,
        "target": target,
        "enabled": target > 0,
        "total": total,
        "headroom": round(target - total, 2) if target > 0 else None,
    }


async def tick(uid: str) -> dict[str, Any] | None:
    """One pass. Fires at most once per (uid, day); returns lock metadata
    on the tick that trips, None otherwise."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    if await is_locked(uid):
        return None
    target = await _target(uid)
    if target <= 0:
        return None
    total = await _combined_total(user_id)
    if total < target:
        return None

    # Bank the day: close everything green; losers keep their own stops.
    closed_positions = 0
    rows = await db.query(
        "SELECT symbol FROM paper_positions WHERE user_id=:u AND status='OPEN' "
        "AND unrealised > 0", {"u": user_id})
    for r in rows:
        try:
            await paper_broker.close_position(r["symbol"], "DAY_PROFIT_LOCK")
            closed_positions += 1
        except Exception as e:  # noqa: BLE001
            log.error("day_profit_close_failed", uid=uid, symbol=r["symbol"], err=str(e))
    closed_spreads = 0
    from . import spread_broker
    for s in await spread_broker.list_open_spreads(uid):
        if float(s.get("unrealised") or 0) > 0:
            res = await spread_broker.close_spread(uid, s["spread_key"], "DAY_PROFIT_LOCK")
            if res.get("ok"):
                closed_spreads += 1

    await db.execute(
        """INSERT IGNORE INTO day_profit_locks
             (user_id, day, locked_at, total_at_lock, target_inr,
              positions_closed, spreads_closed)
           VALUES (:u,:d,:t,:tot,:tg,:pc,:sc)""",
        {"u": user_id, "d": _today(), "t": _now_str(), "tot": total,
         "tg": target, "pc": closed_positions, "sc": closed_spreads})
    log.warning("day_profit_locked", uid=uid, total=total, target=target,
                positions_closed=closed_positions, spreads_closed=closed_spreads)
    try:
        with using_uid(uid):
            await push.notify({
                "event": "day_profit_lock",
                "title": f"✅ Day banked — ₹{total:,.0f} ≥ target ₹{target:,.0f}",
                "message": (
                    f"Daily profit target hit. Closed {closed_positions} winning "
                    f"position(s) and {closed_spreads} spread(s); losers stay on "
                    f"their stops. No new entries today — a green day in the "
                    f"book beats a bigger maybe."),
                "priority": 1,
            })
    except Exception as e:  # noqa: BLE001
        log.warning("day_profit_push_failed", uid=uid, err=str(e))
    return {"locked": True, "total": total, "target": target,
            "positions_closed": closed_positions, "spreads_closed": closed_spreads}
