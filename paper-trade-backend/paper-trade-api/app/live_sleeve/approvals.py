"""Live-trade approvals — approve/skip a real order from your phone.

When a user turns on `requireApproval`, a live entry does NOT auto-fire: it
creates a pending approval and pushes a Telegram message with two magic links
(Approve / Skip). Tapping Approve hits a token-authenticated endpoint that places
the real order; Skip cancels it. Tokens are single-use and expire, so a stale tap
can't fire a trade minutes later.
"""
from __future__ import annotations

import json
import secrets
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("live_approvals")

_TTL_MIN = 10       # a pending approval expires after this many minutes

_DDL = """
CREATE TABLE IF NOT EXISTS live_approvals (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  token CHAR(40) NOT NULL UNIQUE,
  symbol VARCHAR(96) NULL,
  candidate_json TEXT NOT NULL,
  strategy VARCHAR(64) NULL,
  status VARCHAR(12) NOT NULL DEFAULT 'pending',   -- pending|approved|skipped|expired
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at DATETIME NOT NULL,
  INDEX idx_user (user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


async def create(uid: str, candidate: dict[str, Any], strategy: str | None = None) -> dict[str, Any]:
    """Create a pending approval, return its token + display."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    token = secrets.token_hex(20)
    sym = candidate.get("optionSymbol") or candidate.get("symbol")
    await db.execute(
        f"""INSERT INTO live_approvals (user_id, token, symbol, candidate_json, strategy,
              expires_at)
            VALUES (:u,:t,:s,:c,:st, NOW() + INTERVAL {_TTL_MIN} MINUTE)""",
        {"u": user_id, "t": token, "s": sym,
         "c": json.dumps(candidate, default=str), "st": strategy})
    log.warning("live_approval_created", uid=uid, sym=sym, token=token[:8])
    return {"token": token, "symbol": sym}


async def resolve(token: str, action: str) -> dict[str, Any]:
    """Mark a pending approval approved/skipped. Returns the record (with the
    candidate) if it was validly pending, else a reason. Idempotent-safe: a
    non-pending or expired token does nothing."""
    await _ensure()
    row = await db.query_one(
        "SELECT * FROM live_approvals WHERE token=:t", {"t": token})
    if not row:
        return {"ok": False, "reason": "unknown token"}
    if row["status"] != "pending":
        return {"ok": False, "reason": f"already {row['status']}"}
    # expiry check via DB clock
    exp = await db.query_one(
        "SELECT (expires_at < NOW()) expired FROM live_approvals WHERE token=:t", {"t": token})
    if exp and int(exp["expired"] or 0):
        await db.execute("UPDATE live_approvals SET status='expired' WHERE token=:t", {"t": token})
        return {"ok": False, "reason": "expired"}
    new_status = "approved" if action == "approve" else "skipped"
    await db.execute("UPDATE live_approvals SET status=:s WHERE token=:t",
                     {"s": new_status, "t": token})
    log.warning("live_approval_resolved", token=token[:8], action=new_status)
    uid_row = await db.query_one("SELECT samco_uid FROM users WHERE id=:i", {"i": row["user_id"]})
    return {"ok": True, "status": new_status,
            "uid": (uid_row["samco_uid"] if uid_row else None),
            "candidate": json.loads(row["candidate_json"]),
            "strategy": row["strategy"]}


async def pending(uid: str) -> list[dict[str, Any]]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT token, symbol, strategy, created_at, expires_at FROM live_approvals "
        "WHERE user_id=:u AND status='pending' AND expires_at > NOW() "
        "ORDER BY id DESC", {"u": user_id})
    return [dict(r) for r in rows]
