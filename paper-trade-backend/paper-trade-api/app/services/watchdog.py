"""
Risk-layer watchdog — dead-man's-switch for the monitor tick.

Why this exists
---------------
On 2026-07-01 a one-word typo (`_re` for `re`) made `monitor._tick_for_uid`
raise on every pass for ~22 hours. Trailing SLs, SL_HIT exits, the
index-reversal detector and the day-peak lock were ALL dead — the book rode
+₹27k to −₹17k on 2026-07-02 with nothing watching it. The only signal was
1,490 `user_tick_failed` log lines that nobody read.

What this does
--------------
Callers report each protected subsystem's outcome per pass:

    await watchdog.record_failure(uid, "monitor_tick", err)   # on exception
    await watchdog.record_ok(uid, "monitor_tick")             # on success

After ``ALERT_AFTER_CONSECUTIVE`` consecutive failures of the same
(uid, kind) the watchdog fires a priority push (``risk_layer_down``) —
"your safety systems are NOT running" — and re-alerts every
``REALERT_COOLDOWN_S`` while the crash-loop persists. The first success
after an alert sends a one-shot recovery push and resets the counter.

State is in-process only: a restart clears it, which is correct — the
crash-loop either survives the restart (and re-alerts within
ALERT_AFTER_CONSECUTIVE × POLL_S) or was fixed by it.
"""

from __future__ import annotations

import os
import time
from typing import Any

import structlog

from . import push
from .user_context import using_uid

log = structlog.get_logger("watchdog")

# 5 consecutive failures at the monitor's 5s poll ≈ 25s of dead risk layer
# before the first alert — fast enough to matter, slow enough to skip
# one-off quote hiccups (those don't repeat back-to-back).
ALERT_AFTER_CONSECUTIVE = int(os.getenv("ITB_WATCHDOG_FAILURES", "5"))
REALERT_COOLDOWN_S = float(os.getenv("ITB_WATCHDOG_COOLDOWN_S", "900"))

# (uid, kind) → {"fails": int, "last_alert": monotonic, "alerting": bool}
_state: dict[tuple[str, str], dict[str, Any]] = {}


def _st(uid: str, kind: str) -> dict[str, Any]:
    return _state.setdefault(
        (uid, kind), {"fails": 0, "last_alert": 0.0, "alerting": False})


async def record_failure(uid: str, kind: str, err: str) -> None:
    """One failed pass of subsystem ``kind`` for ``uid``. Alerts on the
    ALERT_AFTER_CONSECUTIVE-th consecutive failure, then every
    REALERT_COOLDOWN_S until record_ok."""
    st = _st(uid, kind)
    st["fails"] += 1
    if st["fails"] < ALERT_AFTER_CONSECUTIVE:
        return
    now = time.monotonic()
    if st["alerting"] and (now - st["last_alert"]) < REALERT_COOLDOWN_S:
        return
    st["last_alert"] = now
    st["alerting"] = True
    log.error("risk_layer_down", uid=uid, kind=kind,
              consecutive=st["fails"], err=err)
    try:
        with using_uid(uid):
            await push.notify({
                "event": "risk_layer_down",
                "title": f"🚨 RISK LAYER DOWN — {kind} crash-looping",
                "message": (
                    f"{kind} has failed {st['fails']} consecutive times "
                    f"(last error: {err[:200]}). Stop-losses, trailing exits "
                    f"and the day-peak lock are NOT running — open positions "
                    f"are unprotected. Fix and restart the backend."
                ),
                "priority": 2,
            })
    except Exception as e:
        log.warning("watchdog_push_failed", uid=uid, kind=kind, err=str(e))


async def record_ok(uid: str, kind: str) -> None:
    """One clean pass. Resets the counter; sends a one-shot recovery push
    if we were alerting."""
    st = _state.get((uid, kind))
    if not st or st["fails"] == 0:
        return
    was_alerting, fails = st["alerting"], st["fails"]
    st.update(fails=0, alerting=False)
    if not was_alerting:
        return
    log.info("risk_layer_recovered", uid=uid, kind=kind, after_failures=fails)
    try:
        with using_uid(uid):
            await push.notify({
                "event": "risk_layer_recovered",
                "title": f"✅ Risk layer recovered — {kind}",
                "message": (f"{kind} is ticking again after {fails} "
                            f"consecutive failures. Stops and the day-peak "
                            f"lock are live."),
                "priority": 1,
            })
    except Exception as e:
        log.warning("watchdog_push_failed", uid=uid, kind=kind, err=str(e))
