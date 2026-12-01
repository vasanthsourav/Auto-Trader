"""Alpha Zoo factor engine — daily cross-sectional scoring (shadow-only).

Runs the ported Alpha Zoo (``app.alpha_zoo``) over the daily equity panel and
stores the latest day's per-symbol factor **percentiles** in
``daily_factor_scores`` (one compact JSON row per symbol per day).

Shadow-only: nothing in the live/entry/exit path reads this table. It exists so
the Learner/Analyst can later correlate factor exposure with trade outcomes and
tell us whether any alpha actually adds edge — BEFORE anything touches real
orders. Factors needing sector or fundamental columns are skipped automatically
by the registry (we feed an OHLCV-only panel).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pandas as pd
import structlog

from app.alpha_zoo.registry import RegistryError, SkipAlpha, get_default_registry
from app.database import client as db
from app.services import factor_panel

log = structlog.get_logger("factor_engine")

_DDL = """
CREATE TABLE IF NOT EXISTS daily_factor_scores (
  day DATE NOT NULL,
  symbol VARCHAR(64) NOT NULL,
  n_factors INT NOT NULL DEFAULT 0,
  scores_json LONGTEXT NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
      ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (day, symbol),
  INDEX idx_symbol_day (symbol, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


async def compute_and_store(
    *,
    lookback_days: int = 320,
    universe: str | None = "equity_in",
    persist: bool = True,
    symbols: list[str] | None = None,
    backfill: bool = True,
) -> dict[str, Any]:
    """Build the panel, compute every eligible alpha, persist latest-day scores.

    Returns a summary dict (day, symbols, computed/skipped/errored, rows).
    """
    await _ensure()
    panel = await factor_panel.build_panel(
        lookback_days=lookback_days, symbols=symbols, backfill=backfill
    )
    if not panel:
        return {"ok": False, "reason": "empty_panel", "computed": 0}

    reg = get_default_registry()
    ids = reg.list(universe=universe) if universe else reg.list()
    if not ids:  # universe tag matched nothing → fall back to all
        ids = reg.list()

    close = panel["close"]
    asof = close.index[-1]
    day = asof.date().isoformat()

    # symbol -> {factor_id: percentile}
    per_symbol: dict[str, dict[str, float]] = {s: {} for s in close.columns}
    computed = skipped = errored = 0
    for aid in ids:
        try:
            out = reg.compute(aid, panel)
        except SkipAlpha:
            skipped += 1
            continue
        except (RegistryError, Exception) as exc:  # isolate one bad alpha
            errored += 1
            if errored <= 5:
                log.warning("factor_compute_failed", alpha=aid, err=str(exc)[:160])
            continue
        # cross-sectional percentile of today's row (0..1); NaN-safe
        last = out.iloc[-1]
        pct = last.rank(pct=True)
        for sym, p in pct.items():
            if pd.notna(p):
                per_symbol[sym][aid] = round(float(p), 4)
        computed += 1

    rows = [
        {"day": day, "sym": sym, "n": len(scores), "j": json.dumps(scores)}
        for sym, scores in per_symbol.items()
        if scores
    ]

    if persist and rows:
        for r in rows:
            await db.execute(
                """INSERT INTO daily_factor_scores (day, symbol, n_factors, scores_json)
                   VALUES (:day, :sym, :n, :j)
                   ON DUPLICATE KEY UPDATE
                     n_factors=VALUES(n_factors), scores_json=VALUES(scores_json)""",
                r,
            )

    summary = {
        "ok": True,
        "day": day,
        "symbols": int(close.shape[1]),
        "bars": int(close.shape[0]),
        "computed": computed,
        "skipped": skipped,
        "errored": errored,
        "rows": len(rows),
        "persisted": bool(persist and rows),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    log.info("factor_engine_done", **{k: summary[k] for k in
             ("day", "symbols", "computed", "skipped", "errored", "rows")})
    return summary


async def latest_scores(symbol: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Recent daily score rows for one symbol (read surface for API/Learner)."""
    await _ensure()
    return await db.query(
        """SELECT day, symbol, n_factors, scores_json
             FROM daily_factor_scores
            WHERE symbol = :s ORDER BY day DESC LIMIT :n""",
        {"s": symbol.upper(), "n": int(limit)},
    )


async def scores_for_day(day: str) -> list[dict[str, Any]]:
    """All symbols' score rows for one trading day."""
    await _ensure()
    return await db.query(
        """SELECT day, symbol, n_factors, scores_json
             FROM daily_factor_scores WHERE day = :d ORDER BY symbol""",
        {"d": day},
    )
