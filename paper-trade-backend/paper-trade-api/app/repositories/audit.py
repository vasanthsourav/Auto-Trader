"""Durable audit-log repository — append-only writes, paginated reads.

BRD section 5 "Auditability": every order, trade, signal, RMS decision,
configuration change, AI-generated strategy approval, kill-switch, etc.
is logged with timestamp and (where relevant) the source prompt + model
version. Queryable + exportable.

This layer is intentionally thin: ``log()`` always succeeds-or-warns
(never raises) so a logging failure can't break the calling action.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("audit")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def write(
    *, action: str,
    user_id: int | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    details: dict[str, Any] | None = None,
    source: str | None = None,
) -> None:
    """Append one audit event. Never raises — failures are warned and
    swallowed so the calling code path is never blocked on audit I/O."""
    try:
        await db.execute(
            """INSERT INTO audit_log
                 (user_id, action, target_type, target_id, details_json,
                  source, ts)
               VALUES (:uid, :a, :tt, :tid, :d, :src, :now)""",
            {
                "uid": user_id, "a": action[:128],
                "tt": (target_type[:64] if target_type else None),
                "tid": target_id,
                "d": json.dumps(details or {}),
                "src": (source[:64] if source else None),
                "now": _now(),
            },
        )
    except Exception as e:
        log.warning("audit_write_failed", action=action, err=str(e))


async def query(
    *, user_id: int | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Filtered query. All filters are optional and AND'd together."""
    sql = "SELECT * FROM audit_log WHERE 1=1"
    params: dict[str, Any] = {}
    if user_id is not None:
        sql += " AND user_id = :uid"; params["uid"] = user_id
    if action:
        sql += " AND action = :a"; params["a"] = action
    if target_type:
        sql += " AND target_type = :tt"; params["tt"] = target_type
    if target_id is not None:
        sql += " AND target_id = :tid"; params["tid"] = target_id
    sql += " ORDER BY ts DESC LIMIT :lim"
    params["lim"] = int(limit)
    rows = await db.query(sql, params)
    out: list[dict[str, Any]] = []
    for r in rows:
        details = {}
        if r.get("details_json"):
            try: details = json.loads(r["details_json"])
            except Exception: details = {"_raw": r["details_json"]}
        out.append({
            "id": r["id"],
            "user_id": r.get("user_id"),
            "action": r["action"],
            "target_type": r.get("target_type"),
            "target_id": r.get("target_id"),
            "details": details,
            "source": r.get("source"),
            "ts": r["ts"],
        })
    return out
