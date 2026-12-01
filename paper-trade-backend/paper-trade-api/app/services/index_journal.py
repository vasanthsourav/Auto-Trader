"""
Index signal journal — every index signal, the instant it arrives, with its full
reasoning and what happened to it.

WHY
---
Until now an index signal left no trace at generation time. A trade recorded its
thesis only if it FIRED; a signal that was blocked — by the pivot gate, an event
blackout, conviction, or funds — vanished without ever being written down. So the
questions that matter when reviewing a strategy could not be answered:

  * what time did the signal actually arrive?
  * what was the market state at that moment?
  * why did it fire, or why was it refused?
  * did the refusals turn out to be right?

That last one is the whole point. A gate that blocks losing trades is only
provably valuable if the blocks are recorded alongside the fires.

DESIGN
------
One row per index signal per generation cycle, written at the moment the signal
is produced — not at entry, and not at exit. `outcome` starts as EMITTED or
BLOCKED and is enriched later by the report, which joins to the trade record.

Deliberately append-only and never fails the caller: journalling must not be able
to break signal generation.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import structlog

log = structlog.get_logger("index-journal")

_DDL = """
CREATE TABLE IF NOT EXISTS index_signal_log (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  ts DATETIME NOT NULL,
  trade_date DATE NOT NULL,
  symbol VARCHAR(32) NOT NULL,
  side VARCHAR(4) NOT NULL,
  generator VARCHAR(40) NULL,
  conviction DECIMAL(10,4) NULL,
  option_symbol VARCHAR(191) NULL,
  spot DECIMAL(18,4) NULL,
  chg_pct DECIMAL(10,4) NULL,
  pivot DECIMAL(18,4) NULL,
  r1 DECIMAL(18,4) NULL,
  s1 DECIMAL(18,4) NULL,
  r2 DECIMAL(18,4) NULL,
  s2 DECIMAL(18,4) NULL,
  r3 DECIMAL(18,4) NULL,
  s3 DECIMAL(18,4) NULL,
  cpr_low DECIMAL(18,4) NULL,
  cpr_high DECIMAL(18,4) NULL,
  cpr_width_pct DECIMAL(10,4) NULL,
  prev_high DECIMAL(18,4) NULL,
  prev_low DECIMAL(18,4) NULL,
  prev_close DECIMAL(18,4) NULL,
  strike DECIMAL(18,4) NULL,
  expiry VARCHAR(24) NULL,
  entry_price DECIMAL(18,4) NULL,
  exit_price DECIMAL(18,4) NULL,
  pnl DECIMAL(18,4) NULL,
  exit_reason VARCHAR(64) NULL,
  entry_at DATETIME NULL,
  exit_at DATETIME NULL,
  outcome VARCHAR(24) NOT NULL,
  block_reason VARCHAR(400) NULL,
  thesis VARCHAR(500) NULL,
  drivers_json LONGTEXT NULL,
  PRIMARY KEY (id),
  KEY idx_day (trade_date, ts),
  KEY idx_sym (symbol, trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


# Columns added after the table first shipped. Applied idempotently so an
# existing table is upgraded in place rather than needing a migration step.
_ADDITIVE = [
    "r2 DECIMAL(18,4) NULL", "s2 DECIMAL(18,4) NULL",
    "r3 DECIMAL(18,4) NULL", "s3 DECIMAL(18,4) NULL",
    "cpr_width_pct DECIMAL(10,4) NULL",
    "prev_high DECIMAL(18,4) NULL", "prev_low DECIMAL(18,4) NULL",
    "prev_close DECIMAL(18,4) NULL",
    "strike DECIMAL(18,4) NULL", "expiry VARCHAR(24) NULL",
    "entry_price DECIMAL(18,4) NULL", "exit_price DECIMAL(18,4) NULL",
    "pnl DECIMAL(18,4) NULL", "exit_reason VARCHAR(64) NULL",
    "entry_at DATETIME NULL", "exit_at DATETIME NULL",
    # The new add-ons, so tomorrow's journal explains a signal end to end:
    # what the news said, whether an event blackout was in force, and what the
    # desk's overall read was at that moment.
    "news_bearing VARCHAR(16) NULL", "news_net DECIMAL(10,4) NULL",
    "news_items_json LONGTEXT NULL",
    "event_blackout TINYINT(1) NULL", "event_reason VARCHAR(300) NULL",
    "desk_bias VARCHAR(16) NULL", "desk_summary VARCHAR(600) NULL",
]


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    from app.database import client as db
    await db.execute(_DDL)
    for col in _ADDITIVE:
        try:
            await db.execute(f"ALTER TABLE index_signal_log ADD COLUMN {col}")
        except Exception:  # noqa: BLE001 — already present
            pass
    _ready = True


async def record(*, symbol: str, side: str, outcome: str,
                 generator: str | None = None,
                 conviction: float | None = None,
                 option_symbol: str | None = None,
                 spot: float | None = None,
                 chg_pct: float | None = None,
                 block_reason: str | None = None,
                 thesis: str | None = None,
                 strike: float | None = None,
                 expiry: str | None = None,
                 news_bearing: str | None = None,
                 news_net: float | None = None,
                 news_items: list[dict[str, Any]] | None = None,
                 event_blackout: bool | None = None,
                 event_reason: str | None = None,
                 desk_bias: str | None = None,
                 desk_summary: str | None = None,
                 drivers: list[dict[str, Any]] | None = None) -> None:
    """Write one journal row. Never raises."""
    try:
        await _ensure()
        from app.database import client as db
        from . import pivots as _piv
        lv = _piv.levels(symbol) or {}
        now = datetime.now(timezone.utc)
        await db.execute(
            """INSERT INTO index_signal_log
               (ts, trade_date, symbol, side, generator, conviction, option_symbol,
                spot, chg_pct, pivot, r1, s1, r2, s2, r3, s3,
                cpr_low, cpr_high, cpr_width_pct,
                prev_high, prev_low, prev_close, strike, expiry,
                news_bearing, news_net, news_items_json,
                event_blackout, event_reason, desk_bias, desk_summary,
                outcome, block_reason, thesis, drivers_json)
               VALUES (:ts,:d,:sym,:sd,:g,:cv,:opt,:spot,:chg,:p,:r1,:s1,:r2,:s2,
                       :r3,:s3,:cl,:ch,:cw,:ph,:pl,:pc,:stk,:exp,
                       :nb,:nn,:ni,:eb,:er,:db,:ds,
                       :o,:br,:th,:dj)""",
            {"ts": now.strftime("%Y-%m-%d %H:%M:%S"),
             "d": now.strftime("%Y-%m-%d"),
             "sym": (symbol or "")[:32], "sd": (side or "")[:4],
             "g": (generator or None), "cv": conviction,
             "opt": (option_symbol or None), "spot": spot, "chg": chg_pct,
             "p": lv.get("pivot"), "r1": lv.get("r1"), "s1": lv.get("s1"),
             "r2": lv.get("r2"), "s2": lv.get("s2"),
             "r3": lv.get("r3"), "s3": lv.get("s3"),
             "cl": lv.get("bc"), "ch": lv.get("tc"),
             "cw": (round((lv["tc"] - lv["bc"]) / lv["pivot"] * 100, 4)
                    if lv.get("pivot") else None),
             "ph": lv.get("prevHigh"), "pl": lv.get("prevLow"),
             "pc": lv.get("prevClose"),
             "stk": strike, "exp": (expiry or None) and str(expiry)[:24],
             "nb": (news_bearing or None) and str(news_bearing)[:16],
             "nn": news_net,
             "ni": json.dumps(news_items[:6]) if news_items else None,
             "eb": (1 if event_blackout else 0) if event_blackout is not None else None,
             "er": (event_reason or None) and str(event_reason)[:300],
             "db": (desk_bias or None) and str(desk_bias)[:16],
             "ds": (desk_summary or None) and str(desk_summary)[:600],
             "o": (outcome or "")[:24],
             "br": (block_reason or None) and str(block_reason)[:400],
             "th": (thesis or None) and str(thesis)[:500],
             "dj": json.dumps(drivers[:10]) if drivers else None})
    except Exception as e:  # noqa: BLE001 — journalling must never break signals
        log.warning("index_journal_write_failed", symbol=symbol, err=str(e)[:120])


async def for_date_grouped(d: str) -> list[dict[str, Any]]:
    """One row per DISTINCT signal for an ISO date, oldest first.

    The engine re-journals every live signal on each scan, so a single signal
    yields dozens of near-identical rows — 2026-08-06 produced 349 rows from 10
    signals. Reporting those raw is unreadable and overstates activity tenfold.
    Collapsed on (symbol, side, strike, expiry): `first_seen` is when the signal
    ARRIVED, `samples` is how often it was re-confirmed while it stayed live, and
    the fired/blocked counts show whether a signal changed verdict during its
    life (BANKNIFTY 58000 passed 8 scans then was refused on 60).
    """
    try:
        await _ensure()
        from app.database import client as db
        return await db.query(
            """SELECT symbol, side, strike, expiry, option_symbol, generator,
                      MIN(ts) first_seen, MAX(ts) last_seen, COUNT(*) samples,
                      MIN(conviction) conv_min, MAX(conviction) conv_max,
                      SUM(outcome='FIRED') fired, SUM(outcome='BLOCKED') blocked,
                      MAX(spot) spot, MAX(pivot) pivot, MAX(r1) r1, MAX(s1) s1,
                      -- Aliases kept COLUMN-COMPATIBLE with for_date() so the
                      -- existing report renderer works unchanged: `ts` is the
                      -- arrival time, `conviction` the peak, `outcome` the
                      -- verdict it ended on.
                      MIN(ts) ts, MAX(conviction) conviction,
                      IF(SUM(outcome='FIRED') > 0, 'FIRED', 'BLOCKED') outcome,
                      MAX(cpr_low) cpr_low, MAX(cpr_high) cpr_high,
                      MAX(r2) r2, MAX(s2) s2, MAX(r3) r3, MAX(s3) s3,
                      MAX(chg_pct) chg_pct, MAX(prev_close) prev_close,
                      GROUP_CONCAT(DISTINCT block_reason SEPARATOR ' | ') block_reason,
                      GROUP_CONCAT(DISTINCT thesis SEPARATOR ' | ') thesis,
                      GROUP_CONCAT(DISTINCT news_bearing) news_bearing,
                      GROUP_CONCAT(DISTINCT desk_bias) desk_bias,
                      MAX(event_blackout) event_blackout,
                      MAX(entry_price) entry_price, MAX(exit_price) exit_price,
                      MAX(pnl) pnl, GROUP_CONCAT(DISTINCT exit_reason) exit_reason,
                      MIN(entry_at) entry_at, MAX(exit_at) exit_at
               FROM index_signal_log WHERE trade_date = :d
               GROUP BY symbol, side, strike, expiry, option_symbol, generator
               ORDER BY first_seen""",
            {"d": d})
    except Exception as e:  # noqa: BLE001
        log.warning("index_journal_grouped_read_failed", err=str(e)[:120])
        return []


async def for_date(d: str) -> list[dict[str, Any]]:
    """All journal rows for an ISO date (UTC day), oldest first."""
    try:
        await _ensure()
        from app.database import client as db
        return await db.query(
            "SELECT * FROM index_signal_log WHERE trade_date = :d ORDER BY ts",
            {"d": d})
    except Exception as e:  # noqa: BLE001
        log.warning("index_journal_read_failed", err=str(e)[:120])
        return []


async def link_trades(d: str) -> int:
    """Fill entry/exit/P&L onto each journal row from the trade record.

    The journal is written at SIGNAL time, when no entry exists yet. Rather than
    updating rows live from the entry path — which would couple journalling to
    order execution and could fail mid-trade — the link is done afterwards by
    matching option symbol within the day. Called by the report before rendering,
    so the journal is self-contained by the time anyone reads it.

    A signal that never became a trade keeps NULL entry/exit, which is the
    truthful answer: it was emitted and not taken.
    """
    try:
        await _ensure()
        from app.database import client as db
        rows = await db.query(
            "SELECT id, option_symbol FROM index_signal_log "
            "WHERE trade_date = :d AND option_symbol IS NOT NULL "
            "AND entry_price IS NULL", {"d": d})
        n = 0
        for r in rows:
            t = await db.query_one(
                """SELECT entry_price, exit_price, pnl, exit_reason,
                          entry_time, exit_time
                   FROM paper_trades
                   WHERE symbol = :s AND DATE(entry_time) = :d
                   ORDER BY id LIMIT 1""",
                {"s": r["option_symbol"], "d": d})
            if not t:
                continue
            await db.execute(
                """UPDATE index_signal_log
                   SET entry_price=:e, exit_price=:x, pnl=:p, exit_reason=:r,
                       entry_at=:ea, exit_at=:xa
                   WHERE id=:i""",
                {"e": t["entry_price"], "x": t["exit_price"], "p": t["pnl"],
                 "r": (t["exit_reason"] or None), "ea": t["entry_time"],
                 "xa": t["exit_time"], "i": r["id"]})
            n += 1
        if n:
            log.info("index_journal_linked", day=d, rows=n)
        return n
    except Exception as e:  # noqa: BLE001
        log.warning("index_journal_link_failed", day=d, err=str(e)[:120])
        return 0
