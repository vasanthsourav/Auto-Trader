"""
Readiness diagnostic — 12 health checks the dashboard surfaces under the
"system status" pill. Python port of `src/core/readiness.js`.

Phase-1: returns a thin diagnostic ({ checks: [...] }) covering DB, Samco
auth state, monitor heartbeat, signal freshness, F&O universe freshness.
Full set of 12 lands incrementally as the rest of the modules fill in.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import samco_auth
from . import monitor
from app.database import client as db
from config.config_context import config


async def _check_db() -> dict[str, Any]:
    try:
        await db.query_one("SELECT 1 AS ok")
        return {"id": "db", "name": "Database reachable", "ok": True}
    except Exception as e:
        return {"id": "db", "name": "Database reachable", "ok": False, "reason": str(e)[:120]}


async def _check_samco(uid: str) -> dict[str, Any]:
    token = await samco_auth.get_token_for(uid)
    return {"id": "samco", "name": "Samco session token",
            "ok": bool(token), "reason": "" if token else "no session — OTP/login required"}


async def _check_signals(uid: str) -> dict[str, Any]:
    row = await db.query_one(
        """SELECT generated_at FROM signals_cache c
           JOIN users u ON u.id = c.user_id
           WHERE u.samco_uid = :u""",
        {"u": uid},
    )
    if not row or not row.get("generated_at"):
        return {"id": "signals", "name": "Signals freshness", "ok": False, "reason": "no signals generated yet"}
    g = row["generated_at"]
    if g.tzinfo is None:
        g = g.replace(tzinfo=timezone.utc)
    age_s = (datetime.now(timezone.utc) - g).total_seconds()
    return {"id": "signals", "name": "Signals freshness",
            "ok": age_s < 600, "reason": f"{int(age_s)}s old"}


async def _check_universe() -> dict[str, Any]:
    row = await db.query_one("SELECT MAX(generated_at) AS g FROM fno_universe")
    g = row.get("g") if row else None
    if not g:
        return {"id": "universe", "name": "F&O universe loaded", "ok": False, "reason": "empty"}
    return {"id": "universe", "name": "F&O universe loaded", "ok": True}


async def _check_monitor() -> dict[str, Any]:
    return {"id": "monitor", "name": "SL/Target monitor running",
            "ok": monitor.is_running()}


async def _check_secrets() -> dict[str, Any]:
    missing = []
    if not config.auth.session_secret:
        missing.append("SESSION_SECRET")
    if not config.auth.db_encryption_key:
        missing.append("DB_ENCRYPTION_KEY")
    return {"id": "secrets", "name": "Required secrets configured",
            "ok": not missing,
            "reason": f"missing: {','.join(missing)}" if missing else ""}


async def get_readiness(uid: str) -> dict[str, Any]:
    checks = [
        await _check_db(),
        await _check_samco(uid),
        await _check_signals(uid),
        await _check_universe(),
        await _check_monitor(),
        await _check_secrets(),
    ]
    failed = [c for c in checks if not c["ok"]]
    return {
        "ready": not failed,
        "checks": checks,
        "failed": [c["id"] for c in failed],
    }
