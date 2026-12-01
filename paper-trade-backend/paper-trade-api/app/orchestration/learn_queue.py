"""Learn queue — feeds CLOSED trades to the Learner→Adapter loop exactly once.

A small tracking table (`orch_learned`) records which trades we've already
diagnosed, so the scheduled learn job pulls only NEW closes, learns from them
(ledger + recommendations), and marks them done. Bounded per run to cap LLM cost.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("orch_learn_queue")

_DDL = """
CREATE TABLE IF NOT EXISTS orch_learned (
  user_id BIGINT UNSIGNED NOT NULL,
  -- collation pinned to match paper_trades.trade_key, else the JOIN throws
  -- "illegal mix of collations".
  trade_key VARCHAR(96) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  learned_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, trade_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _hold_min(entry_t: Any, exit_t: Any) -> int | None:
    try:
        return int((exit_t - entry_t).total_seconds() // 60)
    except Exception:  # noqa: BLE001
        return None


async def unlearned_closed(uid: str, limit: int = 5) -> list[dict[str, Any]]:
    """Newest closed trades this user hasn't been learned from yet — from BOTH
    books — normalised into the shape the Learner diagnoses.

    LIVE WAS NEVER LEARNED FROM (fixed 2026-08-10). This query used to read
    `paper_trades` alone, so of 263 closed REAL trades, zero had ever reached
    the Learner: the trades that cost actual money were the only ones the desk
    never studied. `live_positions` also has no `trade_key`, so `orch_learned`
    could not have tracked them even if they had been queued — the key is
    synthesised from the row id here (`LIVE_<id>`), which is stable and unique.

    Every row carries `book` for ATTRIBUTION. Note the ledger itself has no
    book column yet, so a lesson learned from a real loss can still veto a paper
    trade and vice versa. That is arguably correct — the same instruments trade
    on both — but it is not a deliberate scoping decision, so do not rely on it.
    """
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT * FROM (
             SELECT pt.trade_key COLLATE utf8mb4_unicode_ci AS trade_key,
                    pt.symbol COLLATE utf8mb4_unicode_ci AS symbol, pt.exchange COLLATE utf8mb4_unicode_ci AS exchange,
                    pt.side COLLATE utf8mb4_unicode_ci AS side, pt.entry_price,
                    pt.exit_price, pt.entry_time, pt.exit_time,
                    pt.exit_reason COLLATE utf8mb4_unicode_ci AS exit_reason,
                    pt.pnl, pt.thesis COLLATE utf8mb4_unicode_ci AS thesis, pt.sl, pt.target,
                    pt.nifty_chg_pct_at_entry, 'paper' COLLATE utf8mb4_unicode_ci AS book
               FROM paper_trades pt
               LEFT JOIN orch_learned ol
                 ON ol.user_id = pt.user_id AND ol.trade_key = pt.trade_key
              WHERE pt.user_id = :u AND pt.trade_key IS NOT NULL
                AND ol.trade_key IS NULL AND pt.exit_time IS NOT NULL
             UNION ALL
             -- The live book keeps open and closed rows in ONE table and names
             -- its columns differently (opened_at/closed_at, sym/display, why).
             SELECT CONCAT('LIVE_', lp.id) COLLATE utf8mb4_unicode_ci AS trade_key,
                    COALESCE(lp.display, lp.sym) COLLATE utf8mb4_unicode_ci AS symbol,
                    lp.exchange COLLATE utf8mb4_unicode_ci AS exchange, lp.side COLLATE utf8mb4_unicode_ci AS side,
                    lp.entry_price, lp.exit_price, lp.opened_at AS entry_time,
                    lp.closed_at AS exit_time,
                    lp.exit_reason COLLATE utf8mb4_unicode_ci AS exit_reason, lp.pnl,
                    lp.why COLLATE utf8mb4_unicode_ci AS thesis, lp.sl, lp.target,
                    NULL AS nifty_chg_pct_at_entry, 'live' COLLATE utf8mb4_unicode_ci AS book
               FROM live_positions lp
               LEFT JOIN orch_learned ol2
                 ON ol2.user_id = lp.user_id
                AND ol2.trade_key = CONCAT('LIVE_', lp.id) COLLATE utf8mb4_unicode_ci
              WHERE lp.user_id = :u AND lp.status = 'CLOSED'
                AND lp.closed_at IS NOT NULL AND lp.pnl IS NOT NULL
                AND ol2.trade_key IS NULL
           ) q
           ORDER BY q.exit_time DESC LIMIT :n""",
        {"u": user_id, "n": int(limit)})
    out = []
    for r in rows:
        pnl = float(r["pnl"]) if r.get("pnl") is not None else None
        out.append({
            "tradeKey": r["trade_key"],
            "book": r.get("book") or "paper",
            "symbol": r["symbol"],
            "exchange": r.get("exchange"),
            "side": r["side"],
            "entry": float(r["entry_price"]) if r.get("entry_price") is not None else None,
            "exit": float(r["exit_price"]) if r.get("exit_price") is not None else None,
            "pnl": pnl,
            "outcome": "win" if (pnl or 0) > 0 else ("loss" if (pnl or 0) < 0 else "scratch"),
            "exitReason": r.get("exit_reason"),
            "thesis": r.get("thesis"),
            "sl": float(r["sl"]) if r.get("sl") is not None else None,
            "target": float(r["target"]) if r.get("target") is not None else None,
            "holdMin": _hold_min(r.get("entry_time"), r.get("exit_time")),
            "niftyChgAtEntry": (float(r["nifty_chg_pct_at_entry"])
                                if r.get("nifty_chg_pct_at_entry") is not None else None),
        })
    return out


async def mark_learned(uid: str, trade_key: str) -> None:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    await db.execute(
        "INSERT IGNORE INTO orch_learned (user_id, trade_key) VALUES (:u, :k)",
        {"u": user_id, "k": trade_key})
