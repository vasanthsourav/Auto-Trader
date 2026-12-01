"""Drawdown circuit-breaker — BRD 4.5.3.

Periodically (driven by the scheduler) every active strategy's
peak-to-trough equity-curve drawdown is checked against
``MAX_STRATEGY_DRAWDOWN_PCT``. When breached, the strategy is
auto-paused and a push alert fires.

Note: this is a soft circuit — the user can ``/api/strategies/{id}/resume``
once they've reviewed. The hard variant (kill + square-off) is the
user-triggered kill switch (BRD 4.5.5).

De-duplication: paused strategies are skipped silently. So once
auto-paused, the watchdog stays quiet until the user resumes.
"""

from __future__ import annotations

import os

from typing import Any

import structlog

from . import push
from . import strategies as strat_svc
from . import strategy_stats
from .user_context import using_uid
from app.repositories import audit as audit_repo
from app.repositories import strategies as strategies_repo
from app.repositories import users as users_data
from app.services import samco_auth
from config.config_context import config

log = structlog.get_logger("drawdown-monitor")


MAX_STRATEGY_DRAWDOWN_PCT = config.trading.max_strategy_drawdown_pct
# AUTO-PAUSE OFF BY DEFAULT (2026-08-13, same directive as the day-loss lock).
#
# `strategies` rows drive the PAPER book — auto_trader iterates them, and a
# paused row emits no signals and no refusals. So this circuit is a paper
# limiter, and pausing paper destroys the training data it exists to produce.
# It did exactly that today: AB10001's main FNO strategy auto-paused at 09:50
# on "drawdown 32.11% vs limit 30%" and stopped generating for the rest of the
# session — on the account that trades most.
#
# The circuit still MEASURES and still alerts loudly; it just no longer takes
# the book offline by itself. Set ITB_STRATEGY_DD_AUTOPAUSE=1 to restore the
# old behaviour. Real money is unaffected: it is gated in live_sleeve, which
# never consults these rows.
AUTOPAUSE = os.getenv("ITB_STRATEGY_DD_AUTOPAUSE", "0") == "1"


async def _check_one(uid: str, strategy: dict[str, Any]) -> dict[str, Any] | None:
    """Check one strategy; return an alert dict if a pause was issued."""
    if strategy["status"] != "active":
        return None
    sid = strategy["id"]
    stats = await strategy_stats.compute(sid)
    dd_pct = float(stats.get("max_drawdown_pct") or 0)
    if dd_pct < MAX_STRATEGY_DRAWDOWN_PCT:
        return None
    # NEVER PAUSE ON AN UNRESOLVABLE CAPITAL BASE (2026-08-12). The drawdown
    # percentage is only meaningful if the denominator is real money. When the
    # envelope cannot be resolved, strategy_stats reports a peak-relative
    # fallback that can read in the hundreds or thousands of percent — and
    # acting on it is precisely the failure this circuit has already caused
    # once: AB10003's entire FNO book sat auto-paused for three weeks on a
    # "1299.85%" reading, invisible because a paused strategy emits nothing.
    # A breaker that cannot measure must not fire; log loudly instead so the
    # bad envelope gets fixed rather than silently killing a book.
    if float(stats.get("capital_envelope") or 0) <= 0:
        log.warning("drawdown_circuit_skipped_no_capital_base",
                    strategy_id=sid, name=strategy.get("name"), dd_pct=dd_pct,
                    detail="envelope unresolved — refusing to pause on an "
                           "unmeasurable drawdown; fix the strategy's allocation")
        return None

    reason = (f"drawdown {dd_pct:.2f}% breached "
              f"limit {MAX_STRATEGY_DRAWDOWN_PCT:.0f}%")
    if not AUTOPAUSE:
        log.warning("STRATEGY_DRAWDOWN_BREACHED", strategy_id=sid,
                    name=strategy.get("name"), dd_pct=round(dd_pct, 2),
                    limit_pct=MAX_STRATEGY_DRAWDOWN_PCT,
                    detail="reported only — auto-pause is off so the paper book "
                           "keeps generating training data")
        return {"strategy_id": sid, "name": strategy["name"], "dd_pct": dd_pct,
                "paused": False}
    try:
        await strat_svc.pause(sid, reason="auto-paused — " + reason)
    except Exception as e:
        log.warning("drawdown_auto_pause_failed", sid=sid, err=str(e))
        return None
    title = f"⚠️ Drawdown circuit — {strategy['name']}"
    msg = (f"Strategy '{strategy['name']}' auto-paused: "
           f"drawdown {dd_pct:.2f}% exceeded {MAX_STRATEGY_DRAWDOWN_PCT:.0f}% "
           f"limit. Review the trade log and Resume from the strategy page.")
    try:
        with using_uid(uid):
            await push.notify({
                "event": "drawdown_circuit",
                "title": title, "message": msg, "priority": 1,
            })
    except Exception as e:
        log.warning("drawdown_push_failed", sid=sid, err=str(e))
    try:
        user_id = await users_data.ensure_user(uid)
        await audit_repo.write(
            action="strategy.drawdown_circuit", user_id=user_id,
            target_type="strategy", target_id=sid,
            details={
                "strategy_name": strategy["name"],
                "drawdown_pct": round(dd_pct, 2),
                "limit_pct": MAX_STRATEGY_DRAWDOWN_PCT,
            },
        )
    except Exception as e:
        log.warning("drawdown_audit_failed", sid=sid, err=str(e))
    log.info("drawdown_circuit_triggered",
             uid=uid, strategy_id=sid, dd_pct=dd_pct)
    return {"strategy_id": sid, "name": strategy["name"], "dd_pct": dd_pct}


async def sweep_all_users() -> dict[str, Any]:
    """Scheduler entry-point. Returns a summary keyed by uid → list of
    paused strategies for the cron log."""
    out: dict[str, list[dict[str, Any]]] = {}
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await samco_auth.get_token_for(uid):
            continue
        try:
            user_id = await users_data.ensure_user(uid)
            strategies = await strategies_repo.list_for_user(user_id)
            triggered: list[dict[str, Any]] = []
            for s in strategies:
                hit = await _check_one(uid, s)
                if hit:
                    triggered.append(hit)
            if triggered:
                out[uid] = triggered
        except Exception as e:
            log.warning("drawdown_user_failed", uid=uid, err=str(e))
    return out
