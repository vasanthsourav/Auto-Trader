"""Margin-call watchdog — BRD 4.5.5.

Periodically (every 5 min during market hours, driven by the scheduler)
each authenticated user's free margin is checked. When it drops below
``MARGIN_CALL_THRESHOLD_PCT`` of corpus, an alert is fired through
``push.notify`` and recorded in the audit log.

De-duplication: an in-memory ``_last_alert_at`` map gates re-alerts so a
sustained margin breach doesn't spam every 5 min. The cool-off window
is ``COOLOFF_MIN`` minutes (default 30) — long enough that the user
sees and acts, short enough to re-notify if they've taken no action.

Hard-floor handling (auto square-off at 0% free margin) is deferred to
the 4.5.5 auto-squareoff cron — this module only does the soft alert.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from . import push
from .user_context import using_uid
from app.repositories import audit as audit_repo
from app.repositories import positions as positions_data
from app.repositories import users as users_data
from app.services import samco_auth

log = structlog.get_logger("margin-call")


# BRD default: alert when free margin drops below 20% of corpus.
MARGIN_CALL_THRESHOLD_PCT = 20.0
COOLOFF_MIN = 30


_last_alert_at: dict[str, datetime] = {}


async def check_user(uid: str) -> dict[str, Any]:
    """Run the margin-call check for a single user. Returns a small
    status dict so the caller (cron + tests) can introspect."""
    snap = await positions_data.get_available_cash(uid)
    corpus = float(snap.get("current_corpus") or 0)
    available = float(snap.get("available_cash") or 0)
    if corpus <= 0:
        return {"alerted": False, "reason": "no_corpus_baseline"}
    free_pct = available / corpus * 100.0
    if free_pct >= MARGIN_CALL_THRESHOLD_PCT:
        return {"alerted": False, "free_pct": round(free_pct, 2),
                "available": available, "corpus": corpus}

    # Below threshold. Apply cool-off so we don't fire every 5 min.
    now = datetime.now(timezone.utc)
    last = _last_alert_at.get(uid)
    if last and (now - last) < timedelta(minutes=COOLOFF_MIN):
        return {"alerted": False, "reason": "cooloff_active",
                "free_pct": round(free_pct, 2)}

    _last_alert_at[uid] = now
    title = f"⚠️ Margin call — {free_pct:.1f}% free"
    msg = (f"Free margin ₹{available:,.0f} of ₹{corpus:,.0f} corpus "
           f"({free_pct:.1f}%) — below {MARGIN_CALL_THRESHOLD_PCT:.0f}% "
           f"threshold. New exposure-increasing orders will be rejected "
           f"until margin recovers.")
    try:
        with using_uid(uid):
            await push.notify({
                "event": "margin_call",
                "title": title, "message": msg, "priority": 1,
            })
        user_id = await users_data.ensure_user(uid)
        await audit_repo.write(
            action="rms.margin_call", user_id=user_id,
            target_type="margin_call", target_id=None,
            details={
                "free_pct": round(free_pct, 2),
                "available_cash": available, "corpus": corpus,
                "threshold_pct": MARGIN_CALL_THRESHOLD_PCT,
            },
        )
    except Exception as e:
        log.warning("margin_call_dispatch_failed", uid=uid, err=str(e))
    return {"alerted": True, "free_pct": round(free_pct, 2),
            "available": available, "corpus": corpus}


async def sweep_all_users() -> dict[str, Any]:
    """Scheduler entry-point — iterates authenticated users and triggers
    a check on each. Returns a summary keyed by uid."""
    out: dict[str, Any] = {}
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await samco_auth.get_token_for(uid):
            continue
        try:
            r = await check_user(uid)
            if r.get("alerted"):
                out[uid] = r
        except Exception as e:
            log.warning("margin_call_user_failed", uid=uid, err=str(e))
    return out
