"""
Execution router — paper vs live-money. (2026-07-03, Phase 4)

Every order the engine wants to place goes through place_order() here.
The decision chain for LIVE (real-money) execution is deliberately a
three-key launch sequence, and ALL THREE must turn:

  1. Product key — entitlements.LIVE_TRADING_ENABLED (env). Stays 0
     until SEBI Research-Analyst registration + exchange empanelment
     are complete. Nobody can trade real money before the company may.
  2. User key — user_broker_configs.live_opt_in, settable only through
     opt_in_live(), which additionally requires...
  3. Proven record — the user's rolling 20-session combined green-day
     rate ≥ LIVE_MIN_GREEN_RATE over ≥ LIVE_MIN_SESSIONS sessions.
     Real money is earned by the paper record, not by enthusiasm.

Anything short of all three routes to the paper broker: real prices,
simulated fills, identical risk machinery.
"""

from __future__ import annotations

import os
from typing import Any

import structlog

from . import entitlements, paper_broker
from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("execution")

LIVE_MIN_GREEN_RATE = float(os.getenv("ITB_LIVE_MIN_GREEN_RATE", "80"))
LIVE_MIN_SESSIONS = int(os.getenv("ITB_LIVE_MIN_SESSIONS", "15"))


async def live_ready(uid: str) -> dict[str, Any]:
    """Where this user stands on the three-key chain (for the UI)."""
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT live_opt_in FROM user_broker_configs WHERE user_id=:u",
        {"u": user_id})
    opted = bool((row or {}).get("live_opt_in"))
    from . import ninety
    board = await ninety.scoreboard(uid, days=20)
    combined = board["sleeves"]["combined"]
    sessions = int(combined.get("days") or 0)
    rate = combined.get("greenRate")
    proven = (sessions >= LIVE_MIN_SESSIONS
              and rate is not None and rate >= LIVE_MIN_GREEN_RATE)
    return {
        "productEnabled": entitlements.LIVE_TRADING_ENABLED,
        "userOptedIn": opted,
        "recordProven": proven,
        "sessions": sessions, "greenRate": rate,
        "needSessions": LIVE_MIN_SESSIONS, "needGreenRate": LIVE_MIN_GREEN_RATE,
        "live": entitlements.LIVE_TRADING_ENABLED and opted and proven,
    }


async def opt_in_live(uid: str, enable: bool) -> dict[str, Any]:
    """User key of the chain. Opting IN requires the product key and the
    proven record; opting OUT is always allowed, instantly."""
    user_id = await users_data.ensure_user(uid)
    if not enable:
        await db.execute(
            "UPDATE user_broker_configs SET live_opt_in=0 WHERE user_id=:u",
            {"u": user_id})
        log.info("live_opt_out", uid=uid)
        return {"ok": True, "live": False}
    state = await live_ready(uid)
    if not state["productEnabled"]:
        return {"ok": False, "reason": (
            "Live trading isn't enabled on the platform yet — it unlocks "
            "once regulatory registration completes. Your paper record "
            "keeps building meanwhile.")}
    if not state["recordProven"]:
        return {"ok": False, "reason": (
            f"Your paper record isn't there yet: {state['greenRate']}% green "
            f"days over {state['sessions']} sessions — live needs "
            f"≥{LIVE_MIN_GREEN_RATE:.0f}% over ≥{LIVE_MIN_SESSIONS}. "
            f"Real money is earned by the record.")}
    await db.execute(
        """INSERT INTO user_broker_configs (user_id, broker, status, live_opt_in, updated_at)
           VALUES (:u, 'samco', 'connected', 1, NOW())
           ON DUPLICATE KEY UPDATE live_opt_in=1, updated_at=NOW()""",
        {"u": user_id})
    log.warning("live_opt_in", uid=uid, green_rate=state["greenRate"],
                sessions=state["sessions"])
    return {"ok": True, "live": True}


async def place_order(uid: str, **order: Any) -> dict[str, Any]:
    """The engine's order gate — now ALWAYS paper (2026-07-08).

    Real-money execution moved to the ISOLATED live sleeve (app/live_sleeve),
    which mirrors the engine's disciplined placements onto the real account via
    the broker order API with its OWN caps/funds/session. Keeping this path paper guarantees
    the engine (the "brain") is always paper — real orders happen only in the
    sleeve — so turning the master switch on can never route a paper placement
    into the dead Trade-API adapter, and paper stays paper for every account.

    The old three-key SamcoLiveAdapter routing (Trade API) is retired here; the
    live_ready()/opt_in_live() chain above is preserved for the product's future
    SEBI-gated rollout but no longer places orders from this function."""
    return await paper_broker.place_order(**order)
