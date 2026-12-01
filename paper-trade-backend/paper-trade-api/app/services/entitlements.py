"""
Entitlements — who may trade. (2026-07-03, productization Phase 1)

The ₹199/month product gate. A user with an ACTIVE subscription gets the
full engine (signals, auto-trader, spreads, locks, analyst); everyone else
gets a read-only dashboard. Deliberately simple:

  subscriptions(user_id, plan, status, started_at, expires_at, source)

  plan:    monthly | yearly | lifetime | founder | trial
  status:  active | expired | cancelled
  expires_at NULL = never (lifetime/founder)

Payment-gateway automation (Razorpay webhooks) lands later and only ever
calls grant()/expire() — nothing else in the codebase knows how money
moved. Expiry is evaluated lazily on read: no cron needed, a lapsed row
answers inactive the moment now > expires_at.

Trading gates call ``can_trade(uid)`` (cached 60s — it runs inside the
30s auto-tick). LIVE-money mode additionally requires ``live_enabled``
which stays False product-wide until SEBI registration (RA + exchange
empanelment) is in place — see PRODUCTION.md.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("entitlements")

# Kill switch for the whole gate — dev environments and the founder box
# run with enforcement off until the product actually onboards strangers.
ENFORCE = os.getenv("ITB_ENFORCE_SUBSCRIPTIONS", "0") == "1"

# Product-wide live-money switch. Stays 0 until RA registration +
# empanelment are done. Per-user live flags can never override this.
LIVE_TRADING_ENABLED = os.getenv("ITB_LIVE_TRADING_ENABLED", "0") == "1"

# Free-trial length granted on signup (2026-07-03). A short hands-on
# trial then a hard paywall is the professional standard — a paywall with
# zero product experience kills conversion. Set 0 for immediate paywall
# (the landing page is then the only pre-pay experience).
TRIAL_DAYS = int(os.getenv("ITB_TRIAL_DAYS", "7"))

PLAN_DAYS = {"monthly": 31, "yearly": 366, "trial": TRIAL_DAYS or 1,
             "lifetime": None, "founder": None,
             # Add-ons ride the same table/webhooks as base plans; they
             # just answer a different question (has_addon, not can_trade).
             "managed_ai": 31}
ADDON_PLANS = {"managed_ai"}


async def grant_trial(uid: str) -> None:
    """Grant the signup free trial, if enabled. No-op when TRIAL_DAYS=0
    (immediate paywall) or the user already has any active plan."""
    if TRIAL_DAYS <= 0:
        return
    st = await status(uid)
    if st.get("plan"):   # already on a plan (or trial) — don't stack
        return
    await grant(uid, "trial", source="signup")


async def has_addon(uid: str, addon: str) -> bool:
    """Active add-on check (e.g. 'managed_ai'). Lazy expiry like status()."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        """SELECT expires_at FROM subscriptions
           WHERE user_id = :u AND plan = :p AND status = 'active'
           ORDER BY (expires_at IS NULL) DESC, expires_at DESC LIMIT 1""",
        {"u": user_id, "p": addon})
    if not row:
        return False
    exp = row.get("expires_at")
    return exp is None or exp > _now().replace(tzinfo=None)

_DDL = """
CREATE TABLE IF NOT EXISTS subscriptions (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id BIGINT UNSIGNED NOT NULL,
  plan VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'active',
  started_at DATETIME NOT NULL,
  expires_at DATETIME NULL,
  source VARCHAR(32) NOT NULL DEFAULT 'manual',
  created_at DATETIME NOT NULL,
  PRIMARY KEY (id), KEY ix_user (user_id, status))"""

_cache: dict[str, tuple[float, bool]] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_str() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


async def _ensure() -> None:
    await db.execute(_DDL, {})


async def status(uid: str) -> dict[str, Any]:
    """Full subscription state for the dashboard/API."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        """SELECT plan, status, started_at, expires_at, source
           FROM subscriptions WHERE user_id = :u AND status = 'active'
             AND plan NOT IN ('managed_ai')
           ORDER BY (expires_at IS NULL) DESC, expires_at DESC LIMIT 1""",
        {"u": user_id})
    active = False
    if row:
        exp = row.get("expires_at")
        active = exp is None or exp > _now().replace(tzinfo=None)
    return {
        "active": bool(active) or not ENFORCE,
        "enforced": ENFORCE,
        "plan": (row or {}).get("plan"),
        "expiresAt": (row["expires_at"].isoformat()
                      if row and row.get("expires_at") else None),
        "liveTradingEnabled": LIVE_TRADING_ENABLED,
    }


async def can_trade(uid: str) -> bool:
    """Fast entitlement check for the trading path. 60s cache."""
    if not ENFORCE:
        return True
    now = time.monotonic()
    hit = _cache.get(uid)
    if hit and now - hit[0] < 60:
        return hit[1]
    ok = (await status(uid))["active"]
    _cache[uid] = (now, ok)
    return ok


async def grant(uid: str, plan: str, source: str = "manual") -> dict[str, Any]:
    """Activate (or extend) a plan. Monthly on top of an active monthly
    extends from the current expiry, not from today — no paid days lost."""
    await _ensure()
    if plan not in PLAN_DAYS:
        return {"ok": False, "reason": f"unknown plan '{plan}'"}
    user_id = await users_data.ensure_user(uid)
    days = PLAN_DAYS[plan]
    expires = None
    if days is not None:
        cur = await db.query_one(
            """SELECT expires_at FROM subscriptions
               WHERE user_id=:u AND status='active' AND expires_at > :t
               ORDER BY expires_at DESC LIMIT 1""",
            {"u": user_id, "t": _now_str()})
        base = (cur["expires_at"] if cur and cur.get("expires_at")
                else _now().replace(tzinfo=None))
        expires = base + timedelta(days=days)
    await db.execute(
        """INSERT INTO subscriptions
             (user_id, plan, status, started_at, expires_at, source, created_at)
           VALUES (:u, :p, 'active', :t, :e, :s, :t)""",
        {"u": user_id, "p": plan, "t": _now_str(),
         "e": expires.strftime("%Y-%m-%d %H:%M:%S") if expires else None,
         "s": source})
    _cache.pop(uid, None)
    log.info("subscription_granted", uid=uid, plan=plan,
             expires=str(expires), source=source)
    return {"ok": True, "plan": plan,
            "expiresAt": expires.isoformat() if expires else None}


async def remind_expiring() -> int:
    """Daily sweep (09:05 IST cron): push a renewal reminder to every user
    whose plan expires within 3 days, and a lapsed notice on the first day
    after expiry. Grant() extending the plan naturally silences these.
    Returns the number of reminders sent."""
    await _ensure()
    if not ENFORCE:
        return 0
    from app.services import push
    from app.services.user_context import using_uid
    rows = await db.query(
        """SELECT s.user_id, u.samco_uid uid, s.plan, s.expires_at
           FROM subscriptions s JOIN users u ON u.id = s.user_id
           WHERE s.status = 'active' AND s.expires_at IS NOT NULL
             AND s.expires_at BETWEEN :t - INTERVAL 1 DAY AND :t + INTERVAL 3 DAY
             AND NOT EXISTS (SELECT 1 FROM subscriptions s2
                             WHERE s2.user_id = s.user_id AND s2.status='active'
                               AND (s2.expires_at IS NULL OR s2.expires_at > :t + INTERVAL 3 DAY))""",
        {"t": _now_str()})
    sent = 0
    now = _now().replace(tzinfo=None)
    for r in rows:
        exp = r["expires_at"]
        days = (exp - now).days
        lapsed = exp <= now
        try:
            with using_uid(r["uid"]):
                await push.notify({
                    "event": "subscription_reminder",
                    "title": ("⚠️ Membership expired — trading paused" if lapsed
                              else f"⏳ Membership renews in {max(days, 0) + 1} day(s)"),
                    "message": (
                        "Your plan has lapsed: open positions are still managed "
                        "and your dashboard stays visible, but no new trades "
                        "will be placed until you renew." if lapsed else
                        f"Your {r['plan']} plan ends "
                        f"{exp.date().isoformat()}. Renew to keep the engine "
                        f"trading without a gap."),
                    "priority": 1,
                })
            sent += 1
        except Exception as e:  # noqa: BLE001
            log.warning("subscription_reminder_failed", uid=r["uid"], err=str(e))
    if sent:
        log.info("subscription_reminders_sent", n=sent)
    return sent


async def cancel(uid: str) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    await db.execute(
        "UPDATE subscriptions SET status='cancelled' WHERE user_id=:u AND status='active'",
        {"u": user_id})
    _cache.pop(uid, None)
    return {"ok": True}
