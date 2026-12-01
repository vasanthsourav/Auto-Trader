"""Startup self-check — a loud, visible health banner at boot.

Why this exists (2026-07-13): an LLM key sat in the wrong env file (`.env.dev`,
which the app never reads) and the judge silently FAILED OPEN — rubber-stamping
every trade — for an unknown stretch, undiscovered because the dev config
profile validates nothing. A misconfigured trading system must be caught at
startup, not discovered mid-market. This logs a clear per-subsystem banner every
boot and screams on a critical failure. It performs NO network calls beyond a
single `SELECT 1` (cheap, no LLM spend); it reports RESOLVED runtime state so a
"key in the wrong file" or "dry-run vs live" mismatch is obvious at a glance.
"""

from __future__ import annotations

import os
from typing import Any

import structlog

log = structlog.get_logger("boot_check")

# Last result — surfaced via /api/health so the banner is visible without the log.
LAST_CHECK: dict[str, Any] = {"ok": None, "checks": []}


async def run_startup_checks() -> dict[str, Any]:
    checks: list[tuple[str, bool, str, bool]] = []  # (name, ok, detail, critical)

    def add(name: str, ok: bool, detail: str, critical: bool = False) -> None:
        checks.append((name, ok, detail, critical))

    # 1. Database — hard dependency.
    try:
        from app.database import client as db
        await db.query_one("SELECT 1 AS x", {})
        add("database", True, "reachable")
    except Exception as e:  # noqa: BLE001
        add("database", False, f"UNREACHABLE — {str(e)[:60]}", critical=True)

    # 1b. Session secret — CRITICAL, and it was invisible until 2026-09-02.
    #
    # If the cookie HMAC secret is not loaded, every sign/verify raises: nobody
    # can log in and the admin portal will not load. On 02-Sep that was true for
    # a whole session while this very endpoint reported allOk=True, because
    # nothing checked it. A health endpoint that says "ok" while login is dead
    # is worse than no health endpoint.
    try:
        from app.database import client as db
        db.get_cached_session_secret()
        add("session_secret", True, "loaded — cookie auth live")
    except Exception as e:  # noqa: BLE001
        add("session_secret", False,
            f"NOT LOADED — login + admin portal are DEAD ({str(e)[:60]})",
            critical=True)

    # 2. LLM judge/analyst — degrades SILENTLY (fails open) when the key is absent.
    try:
        from config.config_context import config as _cfg
        key = _cfg.llm.gateway_key or ""
        if key:
            add("llm_judge", True,
                f"configured · {_cfg.llm.gateway_url} · {_cfg.llm.default_model}")
        else:
            add("llm_judge", False,
                "NO KEY — judge & analyst will FAIL OPEN (approve every trade). "
                "Set LLM_GATEWAY_KEY in ops/local.env")
    except Exception as e:  # noqa: BLE001
        add("llm_judge", False, f"config error — {str(e)[:50]}")

    # 3. Live real-money execution — coherence between the master switch + dry-run.
    try:
        from app.live_execution import config as lc
        if lc.MASTER_ENABLED:
            add("live_execution", True,
                "⚠ REAL MONEY — orders are SENT to the broker" if not lc.DRY_RUN
                else "enabled · DRY-RUN (orders simulated)")
        else:
            add("live_execution", True, "disabled (paper only)")
    except Exception as e:  # noqa: BLE001
        add("live_execution", False, f"live config error — {str(e)[:50]}")

    # 4. Learning enforcement — is the mistake ledger actually biting?
    _le = os.getenv("ITB_LEDGER_ENFORCE", "1") not in ("0", "off", "")
    add("ledger_enforce", True,
        "ON — proven-loser patterns vetoed on the live path" if _le
        else "off — learn-only (shadow); the real path ignores the ledger")

    # 5. Paper lot mandate (data-collection sizing) — surface it so it's not a surprise.
    _lm = os.getenv("ITB_PAPER_LOT_MANDATE", "")
    if _lm:
        add("paper_lot_mandate", True, _lm)

    # ── Emit the banner ────────────────────────────────────────────────
    crit_fail = [n for n, ok, _d, c in checks if c and not ok]
    warn = [n for n, ok, _d, c in checks if not ok and not c]
    for name, ok, detail, critical in checks:
        mark = "OK" if ok else ("CRIT" if critical else "WARN")
        log.warning("boot_check", check=name, status=mark, detail=detail)
    log.warning(
        "STARTUP_HEALTH",
        allOk=not crit_fail and not warn,
        criticalFailures=crit_fail or None,
        warnings=warn or None,
        line=" | ".join(f"{n}={'OK' if ok else ('CRIT' if c else 'WARN')}"
                         for n, ok, _d, c in checks),
    )
    if crit_fail:
        log.error("STARTUP_CRITICAL_FAILURE",
                  failed=crit_fail, msg="System started with a CRITICAL failure")
        try:
            from app.services import ops_alert
            await ops_alert.alert("startup_critical", "🔴 Green Book startup FAILED",
                                  f"Critical subsystems down: {', '.join(crit_fail)}",
                                  priority="urgent", tags="rotating_light")
        except Exception:  # noqa: BLE001
            pass

    result = {
        "ok": not crit_fail,
        "checks": [{"name": n, "ok": ok, "detail": d, "critical": c}
                   for n, ok, d, c in checks],
    }
    LAST_CHECK.clear()
    LAST_CHECK.update(result)
    return result


# ── LIVE RE-PROBE (2026-09-24) ───────────────────────────────────────────────
#
# WHY: `LAST_CHECK` is a BOOT SNAPSHOT and nothing ever re-evaluated it, so a
# transient failure at startup marked the stack unhealthy permanently.
#
# What that cost on 2026-09-24: the box rebooted ~22:16 and MySQL finished
# starting at ~22:17, so the backend's `SELECT 1` ran a few seconds too early
# and recorded `database: UNREACHABLE`. The DB was fine minutes later — the
# backend wrote trades, signals and candles all night — but /api/health kept
# serving `startup.ok = false`, and ops/heartbeat.sh gates on exactly that
# field. It sent 21 identical "Green Book is DOWN" alerts between 07:41 and
# 09:26 while the book was trading normally.
#
# That is the mirror image of the alerts-that-never-fire-twice bug: this alert
# could never STOP. Worse, the operator's notes say of earlier alerts "every one
# of them was correct; not one was acted on" — a channel that cries wolf is
# spent exactly when it is needed. Same failure class as the boot race that
# killed cookie auth: a startup-time truth cached past its usefulness.
#
# The boot banner still records what was true AT BOOT (that is its job, and the
# reason it exists). This re-probes only the checks that can RECOVER on their
# own, so health reports live reality.
_RECOVERABLE = ("database",)


async def refresh_transient_checks() -> dict[str, Any]:
    """Re-probe recoverable subsystems and return a live copy of LAST_CHECK.

    Never raises and never mutates LAST_CHECK: the boot snapshot stays intact as
    an audit record, and any failure here degrades to returning it unchanged.
    """
    snapshot = {"ok": LAST_CHECK.get("ok"),
                "checks": [dict(c) for c in LAST_CHECK.get("checks") or []]}
    if not snapshot["checks"]:
        return snapshot

    live: dict[str, tuple[bool, str]] = {}
    try:
        from app.database import client as db
        await db.query_one("SELECT 1 AS x", {})
        live["database"] = (True, "reachable")
    except Exception as e:  # noqa: BLE001 — health must never 500
        live["database"] = (False, f"UNREACHABLE — {str(e)[:60]}")

    changed: list[str] = []
    for c in snapshot["checks"]:
        name = c.get("name")
        if name in _RECOVERABLE and name in live:
            ok, detail = live[name]
            if bool(c.get("ok")) != ok:
                changed.append(f"{name}: {c.get('ok')} -> {ok}")
            c["ok"], c["detail"] = ok, detail
    # Recompute the verdict from the LIVE checks, or a recovered DB would still
    # read ok=false and the heartbeat would keep paging.
    snapshot["ok"] = not [c for c in snapshot["checks"]
                          if c.get("critical") and not c.get("ok")]
    snapshot["liveProbe"] = sorted(_RECOVERABLE)
    if changed:
        log.info("health_live_probe_differs_from_boot", changed=changed,
                 detail=("boot snapshot superseded by a live probe; the boot "
                         "banner is kept as the audit record"))
    return snapshot
