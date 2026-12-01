"""Shadow decision log + shadow-vs-real comparison.

The scheduled shadow job records every would-place decision here. `compare()`
then diffs the orchestrator's would-place set against what the REAL engine
actually entered (paper_trades / paper_positions) for a day — so we can SEE where
the new multi-agent stack agreed with the proven engine and where it diverged,
BEFORE trusting it with money. Matching is on the underlying (NATURALGAS, NIFTY…)
since both sides normalise there.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

import json
import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("orch_shadow_log")

_IST = ZoneInfo("Asia/Kolkata")

_DDL = """
CREATE TABLE IF NOT EXISTS orch_shadow (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  symbol VARCHAR(96) NULL,
  underlying VARCHAR(48) NULL,
  side VARCHAR(8) NULL,
  segment VARCHAR(16) NULL,
  would_place TINYINT NOT NULL DEFAULT 0,
  size_mult DECIMAL(6,3) NULL,
  conviction DECIMAL(6,2) NULL,
  reason VARCHAR(255) NULL,
  evaluated_json TEXT NULL,
  INDEX idx_user_day (user_id, at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _underlying(sym: str | None) -> str:
    return (sym or "").strip().split(" ")[0].upper()


async def record(uid: str, res: dict[str, Any], *, at: datetime | None = None) -> None:
    """Persist one shadow decision. We only store would-place ticks (the
    actionable signal) — that is the set the comparison needs."""
    if not res.get("wouldPlace"):
        return
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    sym = res.get("symbol")
    ev = res.get("evaluated") or []
    top = next((e for e in ev if e.get("wouldPlace")), {})
    when = (at or datetime.now(_IST)).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO orch_shadow
             (user_id, at, symbol, underlying, side, segment, would_place,
              size_mult, conviction, reason, evaluated_json)
           VALUES (:u,:at,:sym,:und,:sd,:seg,1,:sm,:cv,:rsn,:ev)""",
        {"u": user_id, "at": when, "sym": sym, "und": _underlying(sym),
         "sd": top.get("side"), "seg": top.get("segment"),
         "sm": res.get("sizeMult"), "cv": top.get("conviction"),
         "rsn": (top.get("reason") or "")[:255],
         "ev": json.dumps(ev, default=str)[:4000]})


async def for_day(uid: str, day: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    d = day or datetime.now(_IST).strftime("%Y-%m-%d")
    rows = await db.query(
        """SELECT at, symbol, underlying, side, segment, size_mult, conviction, reason
           FROM orch_shadow WHERE user_id=:u AND DATE(at)=:d
           ORDER BY at DESC LIMIT :n""",
        {"u": user_id, "d": d, "n": limit})
    return [dict(r) for r in rows]


async def compare(uid: str, day: str | None = None) -> dict[str, Any]:
    """Diff the orchestrator's would-place underlyings vs the real engine's
    actual paper entries for the day. Returns agreement + the two divergence
    sets, so a human can judge whether the shadow is trustworthy yet."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    d = day or datetime.now(_IST).strftime("%Y-%m-%d")

    srows = await db.query(
        "SELECT DISTINCT underlying FROM orch_shadow "
        "WHERE user_id=:u AND would_place=1 AND DATE(at)=:d", {"u": user_id, "d": d})
    shadow = {r["underlying"] for r in srows if r["underlying"]}

    # Real engine's actual entries that day: closed trades + still-open positions.
    trows = await db.query(
        "SELECT DISTINCT symbol FROM paper_trades "
        "WHERE user_id=:u AND DATE(entry_time)=:d", {"u": user_id, "d": d})
    orows = await db.query(
        "SELECT DISTINCT symbol FROM paper_positions "
        "WHERE user_id=:u AND DATE(entry_time)=:d", {"u": user_id, "d": d})
    real = {_underlying(r["symbol"]) for r in (trows + orows) if r["symbol"]}

    agreed = sorted(shadow & real)
    shadow_only = sorted(shadow - real)   # orchestrator would enter; engine didn't
    real_only = sorted(real - shadow)     # engine entered; orchestrator didn't
    union = shadow | real
    rate = round(len(agreed) / len(union) * 100, 1) if union else None
    return {
        "day": d,
        "agreementPct": rate,
        "agreed": agreed,
        "shadowOnly": shadow_only,
        "realOnly": real_only,
        "counts": {"shadow": len(shadow), "real": len(real), "agreed": len(agreed)},
    }


async def scoreboard(uid: str, day: str | None = None) -> dict[str, Any]:
    """Orchestrator-vs-engine P&L attribution for the day. For every REAL closed
    trade, ask: did the orchestrator also want this underlying (it would-placed)?
      • wouldTake → orchestrator would have taken it   → its real P&L
      • wouldSkip → orchestrator would NOT have taken it → its real P&L
    `selectivityEdge` = −wouldSkipPnl: POSITIVE means the trades the orchestrator
    would have skipped LOST money (its selectivity adds edge); negative means it
    would have skipped winners.

    Caveat: the shadow records the TOP would-place per tick, so the 'wouldTake'
    set is narrow — read this as a DIRECTIONAL signal, not a backtest, until
    shadow breadth is widened."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    d = day or datetime.now(_IST).strftime("%Y-%m-%d")

    srows = await db.query(
        "SELECT DISTINCT underlying FROM orch_shadow "
        "WHERE user_id=:u AND would_place=1 AND DATE(at)=:d", {"u": user_id, "d": d})
    shadow = {r["underlying"] for r in srows if r["underlying"]}

    trows = await db.query(
        "SELECT symbol, pnl FROM paper_trades "
        "WHERE user_id=:u AND DATE(exit_time)=:d", {"u": user_id, "d": d})

    take_pnl = skip_pnl = 0.0
    take_n = skip_n = 0
    for r in trows:
        pnl = float(r["pnl"]) if r["pnl"] is not None else 0.0
        if _underlying(r["symbol"]) in shadow:
            take_pnl += pnl; take_n += 1
        else:
            skip_pnl += pnl; skip_n += 1

    return {
        "day": d,
        "realEnginePnl": round(take_pnl + skip_pnl, 2),
        "orchestratorWouldTakePnl": round(take_pnl, 2),
        "orchestratorWouldSkipPnl": round(skip_pnl, 2),
        "selectivityEdge": round(-skip_pnl, 2),   # +ve ⇒ its skips avoided losses
        "counts": {"wouldTake": take_n, "wouldSkip": skip_n,
                   "shadowUnderlyings": len(shadow)},
        "note": "selectivityEdge > 0 ⇒ trades the orchestrator would have skipped "
                "lost money (selectivity adds edge). Narrow shadow set = directional only.",
    }
