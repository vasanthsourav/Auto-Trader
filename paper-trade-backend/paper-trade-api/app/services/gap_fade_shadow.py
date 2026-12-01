"""Gap-fade selection rule, recorded as a SHADOW book (no orders, ever).

THE RULE. Rank NIFTY-50 by opening gap. If the index gapped UP, SHORT the
biggest gappers; if it gapped DOWN, LONG the weakest; if flat, take both sides.
From `github.com/arshadakl/intraday-trading-bot`, which is the only part of that
repo this book does not already have — ORB trades the NIFTY future and has no
stock-selection logic at all.

WHY SHADOW AND NOT LIVE. The 6-year backtest (ops/studies/gap_fade_study.py)
found six consecutive positive years and then a NEGATIVE 2026, on an edge thin
enough that charges eat 55% of gross. That is an edge worth watching, not
funding. This module records what the rule WOULD have picked so that in a few
months there is forward evidence instead of a backtest whose last year is bad.

WHY IT DOES NOT USE `shadow_trades`. That table's resolver is LONG-ONLY:

    if high >= target_price:  win = 1        # target is ABOVE entry
    elif low <= sl_price:     win = 0        # stop is BELOW entry
    pnl_pct = (exit - entry) / entry * 100   # unsigned

Every one of those is inverted for a SHORT, so a gap-up day's picks would score
backwards — the same defect as `bounce_down`. Rather than change a resolver
18,000+ rows depend on, this book resolves itself. It is also equity, not
options, and settles at the close rather than on a stop/target, so it shares
almost nothing with the option shadow book beyond the word "shadow".
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db
from . import samco3

log = structlog.get_logger("gap-fade-shadow")

IST = timezone(timedelta(hours=5, minutes=30))
ENABLED = os.getenv("ITB_GAP_FADE_SHADOW", "0") == "1"

GAP_THRESHOLD_PCT = float(os.getenv("ITB_GAP_FADE_THRESHOLD_PCT", "0.2"))
PER_SIDE = int(os.getenv("ITB_GAP_FADE_PER_SIDE", "4"))
NOTIONAL_INR = float(os.getenv("ITB_GAP_FADE_NOTIONAL_INR", "40000"))
NIFTY_TOKEN = "-21"

# ── Charges: NSE equity INTRADAY (MIS), both legs, discount-broker rates.
# CANONICAL HERE. ops/studies/gap_fade_study.py imports this function rather
# than keeping its own copy, so the backtest and the forward shadow can never
# quietly diverge on what a trade costs — which on a rule this thin is the
# difference between profitable and not.
BROKERAGE_CAP = 20.0
BROKERAGE_PCT = 0.0003
STT_SELL_PCT = 0.00025
TXN_PCT = 0.0000297
STAMP_BUY_PCT = 0.00003
GST_PCT = 0.18
SEBI_PCT = 0.000001


def charges(buy_value: float, sell_value: float) -> float:
    """Round-trip cost of one intraday equity trade, in rupees."""
    turnover = buy_value + sell_value
    brok = min(BROKERAGE_CAP, buy_value * BROKERAGE_PCT) + \
           min(BROKERAGE_CAP, sell_value * BROKERAGE_PCT)
    txn = turnover * TXN_PCT
    return (brok + txn + sell_value * STT_SELL_PCT
            + buy_value * STAMP_BUY_PCT + turnover * SEBI_PCT
            + (brok + txn) * GST_PCT)


_DDL = """
CREATE TABLE IF NOT EXISTS gap_fade_shadow (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  day           DATE         NOT NULL,
  symbol        VARCHAR(32)  NOT NULL,
  side          VARCHAR(8)   NOT NULL,
  gap_type      VARCHAR(12)  NOT NULL,
  index_gap_pct DECIMAL(8,3) NOT NULL,
  index_open    DECIMAL(12,2) NOT NULL,
  index_prev_cl DECIMAL(12,2) NOT NULL,
  stock_gap_pct DECIMAL(8,3) NOT NULL,
  rank_in_side  INT          NOT NULL,
  open_price    DECIMAL(12,2) NOT NULL,
  entry_ltp     DECIMAL(12,2) NULL,
  qty           INT          NOT NULL,
  close_price   DECIMAL(12,2) NULL,
  gross_inr     DECIMAL(14,2) NULL,
  net_inr       DECIMAL(14,2) NULL,
  status        VARCHAR(12)  NOT NULL DEFAULT 'open',
  created_at    DATETIME     NOT NULL,
  resolved_at   DATETIME     NULL,
  UNIQUE KEY uq_day_symbol (day, symbol),
  KEY idx_day (day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _ist_now() -> datetime:
    return datetime.now(IST)


async def _same_session_as_last_record(open_px: float, prev_cl: float) -> bool:
    """True when the quote API is serving a session we have ALREADY recorded.

    THE HOLIDAY PROBLEM. The scheduler fires every weekday, but NSE closes for
    ~15 holidays a year, and on those days the quote API serves the previous
    session's numbers quite happily. Recording then would invent a day of picks
    at stale prices and settle them at those same prices — a manufactured day of
    flat trades that quietly dilutes every statistic built on this table.

    WHY NOT A TIMESTAMP. The obvious guard is `lastTradedTime`, and it does not
    work here. Measured 2026-09-29: a spot index is computed rather than traded,
    so `-21` returns None for it every day; and for stocks the field is present
    only when the quote came from the arya replica — the samco3 fallback omits
    it, so the guard silently flips to "stale" whenever the feed is routed. A
    check that depends on which source answered is not a check.

    WHY NOT A CALENDAR. There is no trading-holiday calendar in this codebase
    (`stream_health._market_open_now` is weekday-and-clock only), and a
    hand-maintained list of NSE holidays is one more thing to be wrong.

    So: compare the INDEX's open and previous close against the last day we
    recorded. Those two numbers identify a session exactly. If they have not
    moved, the exchange has not opened again since, whatever the calendar says
    — which also covers a data feed frozen on an old session, not just holidays.
    """
    row = await db.query_one(
        "SELECT index_open, index_prev_cl FROM gap_fade_shadow "
        "ORDER BY day DESC, id DESC LIMIT 1", {})
    if not row:
        return False
    return (abs(float(row["index_open"]) - open_px) < 0.01
            and abs(float(row["index_prev_cl"]) - prev_cl) < 0.01)


def _gap_pct(q: dict[str, Any]) -> float | None:
    """(open - prevClose) / prevClose, in percent.

    Deliberately NOT `changePct`: that is LTP against the previous close, so by
    09:20 it already contains the drift we are trying to measure, and ranking on
    it would pick stocks by where they are now rather than where they opened.
    """
    o = float(q.get("open") or 0)
    pc = float(q.get("prevClose") or 0)
    if o <= 0 or pc <= 0:
        return None
    return (o - pc) / pc * 100.0


async def _universe() -> list[str]:
    """The NIFTY-50 names, from the list the backtest used."""
    import json
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "..", "..", "..", "ops", "studies", "nifty50_names.json")
    path = os.path.abspath(path)
    try:
        with open(path) as f:
            return list(json.load(f))
    except Exception as e:  # noqa: BLE001
        log.warning("gap_fade_universe_missing", path=path, err=str(e)[:100])
        return []


async def record_picks() -> int:
    """Classify the index gap, rank the universe, and record today's picks."""
    if not ENABLED:
        return 0
    await _ensure()
    day = _ist_now().date().isoformat()

    try:
        idx = await samco3.get_quote(NIFTY_TOKEN)
    except Exception as e:  # noqa: BLE001
        log.warning("gap_fade_index_quote_failed", err=str(e)[:120])
        return 0
    igap = _gap_pct(idx)
    if igap is None:
        log.warning("gap_fade_index_gap_unavailable")
        return 0
    idx_open = float(idx.get("open") or 0)
    idx_prev = float(idx.get("prevClose") or 0)
    if await _same_session_as_last_record(idx_open, idx_prev):
        log.info("gap_fade_skipped_same_session", index_open=idx_open,
                 detail="exchange has not opened a new session since the last "
                        "recorded day — holiday, or a frozen feed")
        return 0
    gap_type = ("GAP_UP" if igap > GAP_THRESHOLD_PCT
                else "GAP_DOWN" if igap < -GAP_THRESHOLD_PCT else "FLAT")

    ranked: list[tuple[float, str, dict]] = []
    for name in await _universe():
        try:
            q = await samco3.get_quote(name)
        except Exception:  # noqa: BLE001 — one bad symbol must not stop the sweep
            continue
        if not q:
            continue
        g = _gap_pct(q)
        if g is not None:
            ranked.append((g, name, q))
    if len(ranked) < PER_SIDE * 2:
        log.warning("gap_fade_universe_too_thin", got=len(ranked))
        return 0
    ranked.sort(key=lambda x: -x[0])

    top, bot = ranked[:PER_SIDE], ranked[-PER_SIDE:]
    if gap_type == "GAP_UP":
        picks = [(r, "SHORT", i + 1) for i, r in enumerate(top)]
    elif gap_type == "GAP_DOWN":
        picks = [(r, "LONG", i + 1) for i, r in enumerate(reversed(bot))]
    else:
        half = max(1, PER_SIDE // 2)
        picks = ([(r, "SHORT", i + 1) for i, r in enumerate(top[:half])]
                 + [(r, "LONG", i + 1) for i, r in enumerate(reversed(bot[-half:]))])

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    n = 0
    for (g, name, q), side, rank in picks:
        op = float(q.get("open") or 0)
        qty = int(NOTIONAL_INR // op) if op > 0 else 0
        if qty <= 0:
            continue
        # INSERT IGNORE + the unique key make a scheduler retry harmless; a
        # re-run must never double-record a day.
        await db.execute(
            """INSERT IGNORE INTO gap_fade_shadow
                 (day, symbol, side, gap_type, index_gap_pct, index_open,
                  index_prev_cl, stock_gap_pct, rank_in_side, open_price,
                  entry_ltp, qty, status, created_at)
               VALUES (:d,:s,:sd,:gt,:ig,:io,:ip,:sg,:rk,:op,:lt,:q,'open',:t)""",
            {"d": day, "s": name, "sd": side, "gt": gap_type,
             "ig": round(igap, 3), "io": round(idx_open, 2),
             "ip": round(idx_prev, 2), "sg": round(g, 3), "rk": rank,
             "op": round(op, 2), "lt": round(float(q.get("ltp") or 0), 2),
             "q": qty, "t": now})
        n += 1
    log.info("gap_fade_recorded", day=day, gap_type=gap_type,
             index_gap_pct=round(igap, 3), picks=n)
    return n


async def resolve_day() -> int:
    """Settle today's picks at the closing price."""
    if not ENABLED:
        return 0
    await _ensure()
    day = _ist_now().date().isoformat()
    rows = await db.query(
        "SELECT id, symbol, side, open_price, qty FROM gap_fade_shadow "
        "WHERE day=:d AND status='open'", {"d": day})
    if not rows:
        return 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    n = 0
    for r in rows:
        try:
            q = await samco3.get_quote(str(r["symbol"]))
        except Exception:  # noqa: BLE001
            continue
        close = float((q or {}).get("ltp") or 0)
        if close <= 0:
            continue
        entry, qty = float(r["open_price"]), int(r["qty"])
        if str(r["side"]).upper() == "LONG":
            gross = (close - entry) * qty
            buy_v, sell_v = entry * qty, close * qty
        else:
            gross = (entry - close) * qty
            buy_v, sell_v = close * qty, entry * qty
        net = gross - charges(buy_v, sell_v)
        await db.execute(
            """UPDATE gap_fade_shadow SET close_price=:c, gross_inr=:g, net_inr=:n,
               status='closed', resolved_at=:t WHERE id=:id""",
            {"c": round(close, 2), "g": round(gross, 2), "n": round(net, 2),
             "t": now, "id": r["id"]})
        n += 1
    if n:
        tot = await db.query_one(
            "SELECT COALESCE(SUM(net_inr),0) s FROM gap_fade_shadow WHERE day=:d", {"d": day})
        log.info("gap_fade_resolved", day=day, n=n,
                 net_inr=round(float((tot or {}).get("s") or 0)))
    return n
