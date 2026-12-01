"""
FastAPI dependencies — equivalents of the Node middlewares
`requireUidMiddleware` and `requireProfileMiddleware`.

Two auth modes are accepted:
  1. Cookie session — set by /api/auth/login, used by the browser frontend.
  2. Service header pair — ``X-Samco-UID`` + ``X-Service-Token``, used by the
     Samco chat application to act on behalf of the same Samco user without
     a browser session. The token must match ``ITB_SERVICE_TOKEN`` env var;
     when the env is unset the header path is disabled (cookie-only).
"""

from __future__ import annotations

import hmac
import os

from fastapi import Request

from app.exceptions import AuthenticationError, AuthorizationError
from app.services import samco_auth
from app.repositories import users as users_data


def _service_uid_from_headers(request: Request) -> str | None:
    """Return the Samco UID asserted by a trusted service caller (e.g. the
    Samco chat app), or ``None`` if no valid service-token header pair is
    present. Constant-time compare so an attacker can't time-leak the token.
    """
    token_env = os.getenv("ITB_SERVICE_TOKEN")
    if not token_env:
        return None
    hdr_token = request.headers.get("x-service-token")
    hdr_uid = (request.headers.get("x-samco-uid") or "").strip()
    if not hdr_token or not hdr_uid:
        return None
    if not hmac.compare_digest(hdr_token, token_env):
        return None
    return hdr_uid


async def require_uid(request: Request) -> str:
    svc_uid = _service_uid_from_headers(request)
    if svc_uid:
        return svc_uid
    raw = request.cookies.get(samco_auth.COOKIE_NAME)
    uid = samco_auth.verify_cookie(raw)
    if not uid:
        raise AuthenticationError()
    return uid


async def require_profile(request: Request) -> str:
    """Like `require_uid` but guarantees a profile exists.

    Auto-provisions a DEFAULT profile on first authenticated request
    (2026-07-03): a colleague signing in through the Samco app-code door
    hit 403 on every endpoint, because only the email-register door
    created a profile. This is the one choke point every auth door
    passes through, so provisioning here fixes the CLASS — any current
    or future login method lands in a working paper dashboard, with
    defaults the user adjusts in Goal & risk settings. The uid is
    already authenticated by this point (signed cookie or trusted
    service assertion), so the profile row is legitimately theirs."""
    uid = await require_uid(request)
    if not await users_data.is_onboarded(uid):
        try:
            await users_data.save_profile(uid, {})
            import structlog
            structlog.get_logger("auth").info("profile_auto_provisioned", uid=uid)
        except Exception:
            raise AuthorizationError()
    return uid
