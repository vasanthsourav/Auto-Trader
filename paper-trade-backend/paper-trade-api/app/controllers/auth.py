"""
/api/auth/* routes. Python port of the auth section of `src/server.js`.

Cookie strategy: same-host signed cookie `itb-uid=<uid>.<HMAC>` (matches
the Node version exactly so existing browser sessions remain valid).
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, Body, Request, Response

from app.exceptions import ValidationError
from app.services import samco_auth

log = structlog.get_logger("auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days


def _set_cookie(resp: Response, uid: str) -> None:
    resp.set_cookie(
        key=samco_auth.COOKIE_NAME,
        value=samco_auth.sign_cookie(uid),
        path="/",
        max_age=COOKIE_MAX_AGE,
        samesite="lax",
        httponly=True,
    )


def _clear_cookie(resp: Response) -> None:
    resp.delete_cookie(samco_auth.COOKIE_NAME, path="/")


@router.get("/status")
async def status(request: Request, uid: str | None = None) -> dict[str, Any]:
    """Report auth state. Cookie takes priority; if no cookie but a
    ``?uid=`` query is given, report onboarding state for that uid so the
    dashboard can render daily-login (password-only) UI for returning
    users without forcing them through the secret-key onboarding flow
    again. The ``?uid=`` path never returns ``authenticated=true`` — only
    a valid cookie can establish a live session."""
    raw = request.cookies.get(samco_auth.COOKIE_NAME)
    cookie_uid = samco_auth.verify_cookie(raw)
    log.info("auth_status_check",
             cookie_present=bool(raw),
             cookies_seen=list(request.cookies.keys()),
             hint_uid=uid)
    if cookie_uid:
        s = await samco_auth.auth_status_for(cookie_uid)
        return {"success": True, **s}
    if uid:
        # Cookie-less probe — return only the onboarding flag, never the
        # session state. A user discovering the dashboard from a new
        # browser can pass ?uid=AB10003 to see whether they already have
        # a stored secret key (daily login) or need first-time setup.
        s = await samco_auth.auth_status_for(uid.upper().strip())
        return {"success": True, "authenticated": False,
                "uid": s["uid"], "hasSecretKey": s["hasSecretKey"]}
    return {"success": True, "authenticated": False, "uid": None, "hasSecretKey": False}


# The broker app-login/OTP routes are not part of the self-hosted build:
# sign in with email + password (/register, /email-login) and connect the
# broker with a Trade API key under Account settings.


@router.get("/showcase")
async def showcase() -> dict[str, Any]:
    """Public (pre-login) — sanitized live numbers for the landing page's
    hero cards, so the showcase shows what the engine ACTUALLY did today
    instead of a hardcoded snapshot. Gated by ITB_SHOWCASE_UID (unset →
    empty response, landing falls back to its static cards). Exposes only
    aggregates — never positions, symbols beyond closed spreads, or
    account identity."""
    import os as _os
    uid = _os.getenv("ITB_SHOWCASE_UID", "").strip()
    if not uid:
        return {"success": True, "enabled": False}
    try:
        from app.services import pnl as pnl_svc
        from app.database import client as db
        from app.repositories import users as users_data
        snap = await pnl_svc.snapshot(uid)
        user_id = await users_data.ensure_user(uid)
        # Best real GREEN day from the canonical dated record — the landing
        # leads with a genuine positive when today happens to be flat/red, so
        # a marketing page never greets a prospect with a loss (honest: it's a
        # real day, labelled as the best day, not "today").
        daily = await pnl_svc.closed_pnl_by_day(uid)
        best = max((d for d in daily), key=lambda d: d["pnl"], default=None)
        best_day = ({"pnl": round(best["pnl"], 2), "date": best["date"],
                     "trades": best["trades"], "wins": best["wins"]}
                    if best and best["pnl"] > 0 else None)
        spreads = await db.query(
            """SELECT underlying, type, lots, pnl FROM spread_positions
               WHERE user_id = :u AND status = 'CLOSED'
                 AND DATE(exit_time) = CURDATE() AND pnl > 0
               ORDER BY pnl DESC LIMIT 3""", {"u": user_id})
        return {"success": True, "enabled": True,
                "dayTotal": snap["dayTotal"],
                "realisedToday": snap["realisedToday"],
                "bestDay": best_day,
                "spreadsClosedToday": [
                    {"label": f"{s['underlying']} "
                              f"{str(s['type']).replace('_', ' ').title()} · {s['lots']} lots",
                     "pnl": float(s["pnl"] or 0)} for s in spreads]}
    except Exception as e:  # noqa: BLE001
        log.warning("showcase_failed", err=str(e))
        return {"success": True, "enabled": False}


@router.get("/broker-apis")
async def broker_apis() -> dict[str, Any]:
    """Public (pre-login) — broker trade-API pricing for the login page.
    Reads config/broker_apis.json on every request so the ops team can
    update prices any day by editing the file; no deploy, no restart."""
    import json as _json
    from pathlib import Path
    try:
        p = Path(__file__).resolve().parents[2] / "config" / "broker_apis.json"
        data = _json.loads(p.read_text())
        return {"success": True, "updated": data.get("updated"),
                "brokers": data.get("brokers") or []}
    except Exception as e:  # noqa: BLE001
        log.warning("broker_apis_config_failed", err=str(e))
        return {"success": True, "updated": None, "brokers": []}


@router.post("/register")
async def register(response: Response, payload: dict = Body(...)) -> dict[str, Any]:
    """Product account (email + password) — identity WITHOUT a broker.
    The broker gets connected afterwards in Account & connections."""
    from app.services import product_auth
    r = await product_auth.register(str(payload.get("email") or ""),
                                    str(payload.get("password") or ""),
                                    payload.get("name"))
    if not r.get("ok"):
        raise ValidationError(r.get("reason") or "registration failed")
    _set_cookie(response, r["uid"])
    log.info("register_ok_cookie_set", uid=r["uid"])
    return {"success": True, "userId": r["uid"], "provider": "email"}


@router.post("/email-login")
async def email_login(response: Response, payload: dict = Body(...)) -> dict[str, Any]:
    from app.services import product_auth
    r = await product_auth.verify(str(payload.get("email") or ""),
                                  str(payload.get("password") or ""))
    if not r.get("ok"):
        raise ValidationError(r.get("reason") or "sign-in failed")
    uid = r["uid"]
    _set_cookie(response, uid)
    log.info("email_login_ok_cookie_set", uid=uid)
    return {"success": True, "userId": uid, "provider": "email"}


@router.post("/logout")
async def logout(
    request: Request, response: Response, payload: dict = Body(default={})
) -> dict[str, Any]:
    forget_secret = bool(payload.get("forgetSecret"))
    raw = request.cookies.get(samco_auth.COOKIE_NAME)
    uid = samco_auth.verify_cookie(raw)
    if uid:
        await samco_auth.logout_user(uid, forget_secret=forget_secret)
    _clear_cookie(response)
    return {"success": True}


@router.get("/health")
async def auth_health() -> dict[str, Any]:
    """Lightweight check for the auth surface itself."""
    return {"success": True, "module": "auth"}
