"""Built-in error monitor (2026-07-06 hardening).

Captures unhandled server exceptions to a bounded `error_log` table so
production failures are visible without an external service (Sentry etc.).
Recording is best-effort and NEVER raises — a fault in the error logger
must not mask the original error or break the response to the user.

Read them back via GET /api/errors/recent (auth-gated).
"""
from __future__ import annotations

import traceback
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("errors")

_MAX_ROWS = 2000  # keep the table bounded — retain the most recent N

_DDL = """
CREATE TABLE IF NOT EXISTS error_log (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  method VARCHAR(8) NULL,
  path VARCHAR(255) NULL,
  status INT NULL,
  error_type VARCHAR(128) NULL,
  message TEXT NULL,
  traceback MEDIUMTEXT NULL,
  correlation_id VARCHAR(64) NULL,
  uid VARCHAR(64) NULL,
  INDEX idx_error_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    try:
        await db.execute(_DDL)
        _ready = True
    except Exception as e:  # noqa: BLE001
        log.warning("error_log_ddl_failed", err=str(e)[:120])


async def record(*, method: str | None = None, path: str | None = None,
                 status: int = 500, exc: BaseException | None = None,
                 correlation_id: str | None = None, uid: str | None = None) -> None:
    """Persist one unhandled error. Best-effort; never raises."""
    try:
        await _ensure()
        etype = type(exc).__name__ if exc else "Error"
        msg = str(exc)[:2000] if exc else ""
        tb = ("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:16000]
              if exc else "")
        await db.execute(
            "INSERT INTO error_log "
            "(method, path, status, error_type, message, traceback, correlation_id, uid) "
            "VALUES (:m, :p, :s, :t, :msg, :tb, :cid, :uid)",
            {"m": method, "p": (path or "")[:255], "s": status, "t": etype,
             "msg": msg, "tb": tb, "cid": correlation_id, "uid": uid})
        # trim to the most recent _MAX_ROWS (nested subquery — MySQL can't
        # reference the delete target directly in the WHERE subquery). CAST to
        # SIGNED + GREATEST(...,0) so a near-empty table doesn't underflow the
        # BIGINT UNSIGNED id (MAX(id) - keep would wrap negative otherwise).
        await db.execute(
            "DELETE FROM error_log WHERE id < "
            "(SELECT m FROM (SELECT GREATEST(CAST(MAX(id) AS SIGNED) - :keep, 0) AS m "
            "FROM error_log) x)",
            {"keep": _MAX_ROWS})
    except Exception as e:  # noqa: BLE001 — logging must never mask the real error
        log.warning("error_record_failed", err=str(e)[:120])


async def recent(limit: int = 50) -> list[dict[str, Any]]:
    """Most recent errors, newest first (no traceback — summary view)."""
    try:
        await _ensure()
        rows = await db.query(
            "SELECT id, ts, method, path, status, error_type, message, correlation_id, uid "
            "FROM error_log ORDER BY id DESC LIMIT :n", {"n": max(1, min(int(limit), 500))})
        return [{**r, "ts": str(r.get("ts"))} for r in rows]
    except Exception as e:  # noqa: BLE001
        log.warning("error_recent_failed", err=str(e)[:120])
        return []
