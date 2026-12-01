"""Live session keep-alive + expiry detection.

The Samco trading session expires mid-day (idle timeout / daily rollover), and
when it does, orders/funds/positions start 401-ing — live trading silently
stops. This module (a) PINGS the session periodically to keep it warm and (b)
DETECTS expiry and ALERTS the operator (Telegram/push) the moment it flips from
healthy → expired, so a dead session never goes unnoticed. Runs only for users
whose live sleeve is enabled.
"""
from __future__ import annotations

import time
from typing import Any

import structlog

from app.services import samco3, samco_auth, push
from app.services.user_context import using_uid

log = structlog.get_logger("live_session_health")

# uid → {"valid": bool|None, "reason": str, "checkedAt": epoch}
_state: dict[str, dict[str, Any]] = {}


def state(uid: str) -> dict[str, Any]:
    return _state.get(uid) or {"valid": None, "reason": "not checked yet", "checkedAt": None}


async def _alert(uid: str, valid: bool, reason: str) -> None:
    """Fire a priority alert on a health transition (Telegram if configured)."""
    with using_uid(uid):
        if valid:
            await push.notify({
                "event": "live_session_recovered", "priority": 1,
                "title": "✅ Live session restored",
                "message": f"{uid}: Samco trading session is healthy again — live "
                           f"trading can resume."})
        else:
            await push.notify({
                "event": "live_session_expired", "priority": 2,
                "title": "⚠️ Live session expired",
                "message": f"{uid}: Samco trading session {reason}. Re-login (Samco "
                           f"code/password) to keep live trading running — the "
                           f"sleeve is paused until then."})


async def check(uid: str) -> dict[str, Any]:
    """Validate + keep-alive the user's own trading session with one cheap read.
    On a healthy read the session stays warm; on a 401 we flag it expired. A
    circuit-open or transient error leaves the last known state untouched (don't
    false-alarm on backoff / a blip)."""
    own = await samco_auth.get_token_for(uid)
    valid: bool | None
    reason: str
    if not own:
        valid, reason = False, "has no stored session — log in"
    else:
        prev_sess = samco3.current_session()
        samco3.set_session(uid, own)
        try:
            await samco3.account_summary("EQUITY")   # exercises + warms the session
            valid, reason = True, "healthy"
        except samco3.Samco3CircuitOpen:
            samco3.set_session(*prev_sess)
            return state(uid)                        # backing off — don't change state
        except Exception as e:  # noqa: BLE001
            samco3.set_session(*prev_sess)
            if "401" in str(e):
                valid, reason = False, "expired (401)"
            else:
                return state(uid)                    # transient — keep last state
        else:
            samco3.set_session(*prev_sess)

    prev = _state.get(uid)
    st = {"valid": valid, "reason": reason, "checkedAt": time.time()}
    _state[uid] = st
    if prev is not None and prev.get("valid") != valid:
        log.warning("live_session_transition", uid=uid, valid=valid, reason=reason)
        try:
            await _alert(uid, bool(valid), reason)
        except Exception as e:  # noqa: BLE001
            log.warning("live_session_alert_failed", uid=uid, err=str(e)[:120])
    return st
