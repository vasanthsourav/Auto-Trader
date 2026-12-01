"""
Product accounts — email + password identity. (2026-07-03)

The product's identity layer, decoupled from any broker: a subscriber
signs in with email/password and gets a product uid ("U1042"-style); the
broker they trade through is a CONNECTION made afterwards in Account &
connections (see services/broker). "Sign in with Samco" remains the
one-step door where identity and broker connect together.

Passwords: scrypt (stdlib, no new deps), per-account random salt,
constant-time compare. Sessions ride the SAME signed cookie the Samco
flow uses — require_uid() needs no changes for email users.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("product-auth")

_DDL = """
CREATE TABLE IF NOT EXISTS product_accounts (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  email VARCHAR(255) NOT NULL,
  password_salt VARCHAR(64) NOT NULL,
  password_hash VARCHAR(128) NOT NULL,
  uid VARCHAR(32) NOT NULL,
  display_name VARCHAR(128) NULL,
  created_at DATETIME NOT NULL,
  last_login_at DATETIME NULL,
  PRIMARY KEY (id), UNIQUE KEY uq_email (email), UNIQUE KEY uq_uid (uid))"""

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


async def _ensure() -> None:
    await db.execute(_DDL, {})


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt,
                          n=2 ** 14, r=8, p=1, dklen=64).hex()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def register(email: str, password: str,
                   display_name: str | None = None) -> dict[str, Any]:
    """Create a product account + a ready-to-trade default profile so the
    user lands in the dashboard, not in a dead onboarding end."""
    await _ensure()
    email = email.strip().lower()
    if not _EMAIL_RE.match(email):
        return {"ok": False, "reason": "that doesn't look like an email address"}
    if len(password) < 8:
        return {"ok": False, "reason": "password needs at least 8 characters"}
    if await db.query_one("SELECT 1 x FROM product_accounts WHERE email=:e",
                          {"e": email}):
        return {"ok": False, "reason": "an account with this email already exists — sign in instead"}
    salt = os.urandom(16)
    acct_id = await db.insert(
        """INSERT INTO product_accounts
             (email, password_salt, password_hash, uid, display_name, created_at)
           VALUES (:e, :s, :h, :u, :n, :t)""",
        {"e": email, "s": salt.hex(), "h": _hash(password, salt),
         "u": "pending", "n": (display_name or "").strip() or None, "t": _now()})
    uid = f"U{acct_id + 1000}"
    await db.execute("UPDATE product_accounts SET uid=:u WHERE id=:i",
                     {"u": uid, "i": acct_id})
    # Default profile → is_onboarded true → dashboard works immediately.
    # Everything is user-adjustable in Goal & risk settings.
    from app.repositories import users as users_data
    await users_data.save_profile(uid, {})
    # Grant the signup free trial (no-op if ITB_TRIAL_DAYS=0) so a new
    # user gets a hands-on window before the paywall (2026-07-03).
    try:
        from app.services import entitlements
        await entitlements.grant_trial(uid)
    except Exception:  # noqa: BLE001
        pass
    log.info("product_account_created", uid=uid)  # email not logged
    return {"ok": True, "uid": uid}


async def verify(email: str, password: str) -> dict[str, Any]:
    """{ok, uid} or {ok: False, reason}. Deliberate product choice
    (2026-07-03, user hit this): 'no account with this email' and 'wrong
    password' are DIFFERENT messages. The classic generic error protects
    against email enumeration, but for this product a confused new user
    who thinks they have an account is the bigger loss — and signup
    itself reveals existence anyway. Hashing still runs on the miss path
    so timing stays flat."""
    await _ensure()
    row = await db.query_one(
        "SELECT uid, password_salt, password_hash FROM product_accounts WHERE email=:e",
        {"e": email.strip().lower()})
    salt = bytes.fromhex(row["password_salt"]) if row else os.urandom(16)
    expected = row["password_hash"] if row else "0" * 128
    got = _hash(password, salt)
    if not row:
        return {"ok": False, "reason": ("no account found with this email — "
                                        "click 'Create an account' below to get started")}
    if not hmac.compare_digest(got, expected):
        return {"ok": False, "reason": "password is incorrect"}
    await db.execute(
        "UPDATE product_accounts SET last_login_at=:t WHERE uid=:u",
        {"t": _now(), "u": row["uid"]})
    return {"ok": True, "uid": row["uid"]}
