"""Auth surface: the signed dashboard cookie, and Samco Trade API session tokens.

Signing in to the dashboard uses a local email + password account
(product_auth). The broker connection is separate: the user stores their Trade
API key + secret once (Account → Connect broker, encrypted at rest), and
get_token_for(uid) turns that into a session token on demand — refreshed
automatically before it expires at 08:00 IST.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime
from typing import Any

import structlog

from app.database import client as db
from app.services.tradeapi import client as _api

log = structlog.get_logger("samco_auth")

COOKIE_NAME = "itb-uid"


def _cookie_secret() -> str:
    return db.get_cached_session_secret()


def sign_cookie(uid: str) -> str:
    sig = hmac.new(_cookie_secret().encode(), uid.encode(), hashlib.sha256).hexdigest()[:16]
    return f"{uid}.{sig}"


def verify_cookie(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return None
    parts = value.split(".")
    if len(parts) != 2:
        return None
    uid, sig = parts
    expected = hmac.new(_cookie_secret().encode(), uid.encode(), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(sig, expected):
        return None
    return uid.upper()


# ── broker session tokens ───────────────────────────────────────────────────
async def get_token_for(uid: str) -> str | None:
    """A live Trade API session token for `uid`, or None if no keys are connected."""
    if not uid:
        return None
    return await _api.session_token(uid)


async def get_order_token_for(uid: str) -> str | None:
    """The Trade API uses the same session token for orders."""
    return await get_token_for(uid)


async def session_is_fresh(uid: str, now: datetime | None = None) -> bool:
    return bool(await get_token_for(uid))


async def quote_session_for(uid: str) -> tuple[str, str] | None:
    """(session owner, token) for reading quotes on `uid`'s behalf: its own, else
    the service account's (ITB_SERVICE_QUOTE_UID) — quotes are account-agnostic."""
    own = await get_token_for(uid)
    if own:
        return uid, own
    svc = os.getenv("ITB_SERVICE_QUOTE_UID", "").strip()
    if svc and svc != uid:
        tok = await get_token_for(svc)
        if tok:
            return svc, tok
    return None


async def auth_status_for(uid: str) -> dict[str, Any]:
    tok = await get_token_for(uid)
    return {"uid": uid, "authenticated": bool(tok), "brokerConnected": bool(tok),
            "hasSecretKey": bool(tok), "broker": _api.session_info(uid)}


async def logout_user(uid: str, forget_secret: bool = False) -> dict[str, Any]:
    _api.invalidate(uid)
    if forget_secret:
        from app.services.broker import registry
        await registry.remove_broker_config(uid)
    return {"success": True}


# ── retired (the private app login/OTP flows are not part of this build) ────
async def login_with_password(uid: str, password: str) -> dict[str, Any]:
    raise NotImplementedError("Sign in with your email and password; connect the "
                              "broker with your Trade API key in Account settings.")


async def bind_frontend_session(uid: str, sess_id: str, *_a: Any, **_k: Any) -> dict[str, Any]:
    return {"ok": False, "reason": "browser broker sessions are not used in this build"}


def get_headers() -> dict[str, str]:
    return {}
