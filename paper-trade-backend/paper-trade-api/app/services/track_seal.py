"""Tamper-evident track record — an append-only hash chain over closed trades.

Each trade's hash = sha256(prev_hash + canonical(trade)); the chain HEAD commits
to the entire history. We periodically persist the head as a SEAL (checkpoint).
Anyone can recompute the chain from the published trades and check it equals a
seal — if a single past trade is edited, deleted, or reordered, the recomputed
head diverges and the tampering is provable. No trade row is mutated; the chain
is derived, so this can't corrupt the book.
"""
from __future__ import annotations

import hashlib
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("track_seal")

_DDL = """
CREATE TABLE IF NOT EXISTS track_seals (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  trade_count INT NOT NULL,
  head_hash CHAR(64) NOT NULL,
  sealed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_user (user_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _canonical(t: dict[str, Any]) -> str:
    """Stable, order-independent-of-columns string for one trade."""
    return "|".join(str(x) for x in (
        t["id"], t.get("symbol"), t.get("side"), t.get("entry_price"),
        t.get("exit_price"), t.get("pnl"), t.get("exit_time")))


async def _closed_trades(uid: str) -> list[dict[str, Any]]:
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT id, symbol, side, entry_price, exit_price, pnl, exit_time "
        "FROM paper_trades WHERE user_id=:u AND exit_time IS NOT NULL "
        "ORDER BY id ASC", {"u": user_id})
    return [dict(r) for r in rows]


def _chain(trades: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Return (head_hash, per_trade_hashes) for the ordered trade list."""
    prev = "0" * 64
    hashes = []
    for t in trades:
        h = hashlib.sha256((prev + _canonical(t)).encode()).hexdigest()
        hashes.append(h)
        prev = h
    return prev, hashes


async def seal(uid: str) -> dict[str, Any]:
    """Checkpoint the current chain head so future recomputes can be verified."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    trades = await _closed_trades(uid)
    head, _ = _chain(trades)
    await db.execute(
        "INSERT INTO track_seals (user_id, trade_count, head_hash) VALUES (:u,:c,:h)",
        {"u": user_id, "c": len(trades), "h": head})
    log.info("track_sealed", uid=uid, count=len(trades), head=head[:12])
    return {"count": len(trades), "head": head}


async def record(uid: str) -> dict[str, Any]:
    """The sealed, verifiable record — chain head + the latest checkpoint."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    trades = await _closed_trades(uid)
    head, hashes = _chain(trades)
    last = await db.query_one(
        "SELECT trade_count, head_hash, sealed_at FROM track_seals "
        "WHERE user_id=:u ORDER BY id DESC LIMIT 1", {"u": user_id})
    return {
        "count": len(trades),
        "head": head,
        "latestSeal": (dict(last) if last else None),
        "tip": hashes[-1] if hashes else None,
    }


async def verify(uid: str) -> dict[str, Any]:
    """Recompute the chain over the trades covered by the latest seal and check
    it still matches — proves those trades haven't been altered since sealing."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    last = await db.query_one(
        "SELECT trade_count, head_hash, sealed_at FROM track_seals "
        "WHERE user_id=:u ORDER BY id DESC LIMIT 1", {"u": user_id})
    if not last:
        return {"valid": None, "reason": "no seal yet — call seal() first"}
    trades = await _closed_trades(uid)
    n = int(last["trade_count"])
    if len(trades) < n:
        return {"valid": False, "reason": f"history shrank: {len(trades)} < sealed {n} "
                "(trades deleted since seal)"}
    head_at_seal, _ = _chain(trades[:n])
    ok = head_at_seal == last["head_hash"]
    return {
        "valid": ok,
        "reason": "record intact — matches seal" if ok else
                  "TAMPERED — sealed trades no longer hash to the seal",
        "sealedCount": n, "currentCount": len(trades),
        "sealedAt": last["sealed_at"],
    }
