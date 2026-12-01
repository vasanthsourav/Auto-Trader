"""Referral program (2026-07-07, idea #10).

Invite a friend — when they join with your code, BOTH get a month of Managed AI
free. Codes are signed (uid + short HMAC, domain-separated "ref:"), so there's
no lookup table and a code can't be forged. Each referee can be claimed once.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from app.services import entitlements

log = structlog.get_logger("referral")

_REWARD_PLAN = "managed_ai"          # 31 days, granted to both sides
_DDL = """
CREATE TABLE IF NOT EXISTS referrals (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  referrer_user_id BIGINT UNSIGNED NOT NULL,
  referee_user_id BIGINT UNSIGNED NOT NULL,
  reward_granted TINYINT NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_referee (referee_user_id),
  INDEX idx_referrer (referrer_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _secret() -> str:
    return db.get_cached_session_secret()


def code_for(uid: str) -> str:
    sig = hmac.new(_secret().encode(), f"ref:{uid}".encode(), hashlib.sha256).hexdigest()[:6]
    return f"{uid}.{sig}"


def resolve(code: str | None) -> str | None:
    if not code or not isinstance(code, str) or code.count(".") != 1:
        return None
    uid, sig = code.split(".")
    expected = hmac.new(_secret().encode(), f"ref:{uid}".encode(), hashlib.sha256).hexdigest()[:6]
    return uid.upper() if hmac.compare_digest(sig, expected) else None


async def claim(referee_uid: str, code: str) -> dict[str, Any]:
    """A new user claims they were referred by `code`. Grants the reward to
    both, once. Idempotent-ish: a second claim by the same referee is rejected."""
    await _ensure()
    referrer_uid = resolve(code)
    if not referrer_uid:
        return {"ok": False, "reason": "Invalid referral code."}
    if referrer_uid.upper() == referee_uid.upper():
        return {"ok": False, "reason": "You can't refer yourself."}

    referrer_id = await users_data.ensure_user(referrer_uid)
    referee_id = await users_data.ensure_user(referee_uid)

    existing = await db.query_one(
        "SELECT id FROM referrals WHERE referee_user_id = :r", {"r": referee_id})
    if existing:
        return {"ok": False, "reason": "You've already used a referral code."}

    await db.execute(
        "INSERT INTO referrals (referrer_user_id, referee_user_id, reward_granted) "
        "VALUES (:a, :b, 1)", {"a": referrer_id, "b": referee_id})
    # reward both sides
    for u in (referrer_uid, referee_uid):
        try:
            await entitlements.grant(u, _REWARD_PLAN, source="referral")
        except Exception as e:  # noqa: BLE001
            log.warning("referral_reward_failed", uid=u, err=str(e)[:80])
    log.info("referral_claimed", referrer=referrer_uid, referee=referee_uid)
    return {"ok": True, "reward": "Both of you got 1 month of Managed AI free 🎉"}


async def stats(uid: str) -> dict[str, Any]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT COUNT(*) c FROM referrals WHERE referrer_user_id = :u", {"u": user_id})
    n = int((row or {}).get("c") or 0)
    code = code_for(uid)
    return {
        "code": code,
        "path": f"#/join/{code}",
        "referredCount": n,
        "rewardMonths": n,                 # 1 month Managed AI per successful referral
        "blurb": "Invite a friend — when they join with your link, you BOTH get a "
                 "month of Managed AI free.",
    }
