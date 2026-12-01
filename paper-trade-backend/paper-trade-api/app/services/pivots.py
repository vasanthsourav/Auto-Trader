"""
Daily floor pivots + Central Pivot Range for the indices.

WHY THIS EXISTS
---------------
Measured on this book's own record (2026-08-05): of every NIFTY option entry that
could be classified against pivot levels, those made BEYOND R1 (for calls) or
BELOW S1 (for puts) numbered ten — and **all ten lost money**. Not one made a
rupee. The non-extended entries were a mixed bag, but the extended bucket was a
clean sweep of losses.

That is the "buying a move that has already run" failure in one number, and it is
exactly what the house strategy says it does not want: the mandate is to trade
BOUNCES, not to chase trends (see index_bounce.py). An index generator whose only
input is distance-from-previous-close cannot tell how far into a move it is; the
pivot levels can.

WHAT THIS IS NOT
----------------
It is not a signal generator. It answers one question — "has this move already
reached the level where continuation entries have historically failed?" — and the
caller decides. Kept deliberately narrow so it can be reasoned about.

DATA
----
Previous session's high/low/close from the Mongo daily index history
(`quote_data.index_history_day`, keyed by the same negative spot tokens Samco
uses: -21 NIFTY, -22 BANKNIFTY, -29 FINNIFTY, -101 SENSEX). That collection is
maintained independently of the broker's chart API, which serves no index candles
and was returning errors for every instrument on the day this was written.
"""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import structlog

log = structlog.get_logger("pivots")

IST = ZoneInfo("Asia/Kolkata")

MONGO_URI = os.getenv("ITB_QUOTE_MONGO_URI", "mongodb://127.0.0.1:10020/")
MONGO_DB = os.getenv("ITB_QUOTE_MONGO_DB", "quote_data")
MONGO_COLL = os.getenv("ITB_INDEX_HISTORY_COLL", "index_history_day")

# Enforcement switch. Default ON: the evidence is one-sided (0 wins in 10), but a
# single env var can disable it without a deploy if it proves too strict.
ENFORCE = os.getenv("ITB_PIVOT_GATE", "1") == "1"

# How far past R1/S1 counts as "extended". 0.0 = the level itself is the line.
# A small positive value would allow a marginal overshoot; kept at zero because
# every measured loss was at or beyond the level, not merely near it.
TOLERANCE_PCT = float(os.getenv("ITB_PIVOT_TOLERANCE_PCT", "0.0"))

INDEX_TOKENS = {"NIFTY": "-21", "BANKNIFTY": "-22",
                "FINNIFTY": "-29", "SENSEX": "-101"}

# (token, date) -> levels. Daily pivots change once a day; recomputing per signal
# would hammer Mongo on every tick.
_cache: dict[tuple[str, str], dict[str, float]] = {}


def _prev_session(token: str, on: datetime) -> dict[str, float] | None:
    """Most recent daily bar strictly BEFORE `on`. Returns None when history is
    unavailable — the caller must then not gate, rather than guess."""
    try:
        import pymongo
    except Exception:  # noqa: BLE001 — pymongo absent is not fatal
        return None
    try:
        cli = pymongo.MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        col = cli[MONGO_DB][MONGO_COLL]
        row = col.find_one({"symbol": token, "time": {"$lt": datetime(on.year, on.month, on.day)}},
                           sort=[("time", -1)])
    except Exception as e:  # noqa: BLE001 — a history outage must not block trading
        log.warning("pivots_history_unavailable", token=token, err=str(e)[:110])
        return None
    if not row:
        return None
    try:
        return {"h": float(row["high"]), "l": float(row["low"]), "c": float(row["close"])}
    except Exception:  # noqa: BLE001
        return None


def levels(symbol: str, on: datetime | None = None) -> dict[str, float] | None:
    """Pivot, R1-R3, S1-S3 and the Central Pivot Range for `symbol`, or None when
    the previous session cannot be read."""
    tok = INDEX_TOKENS.get((symbol or "").upper())
    if not tok:
        return None
    now = on or datetime.now(IST)
    key = (tok, now.date().isoformat())
    if key in _cache:
        return _cache[key]
    prev = _prev_session(tok, now)
    if not prev:
        return None
    H, L, C = prev["h"], prev["l"], prev["c"]
    P = (H + L + C) / 3.0
    BC = (H + L) / 2.0
    TC = 2 * P - BC
    out = {
        "pivot": P, "bc": min(BC, TC), "tc": max(BC, TC),
        "r1": 2 * P - L, "s1": 2 * P - H,
        "r2": P + (H - L), "s2": P - (H - L),
        "r3": H + 2 * (P - L), "s3": L - 2 * (H - P),
        "prevHigh": H, "prevLow": L, "prevClose": C,
    }
    _cache[key] = out
    return out


def check(symbol: str, side: str, spot: float,
          on: datetime | None = None) -> tuple[bool, str | None]:
    """(allowed, reason_if_blocked) for an index entry at `spot`.

    Blocks a CE at or above R1, and a PE at or below S1 — the two cases that lost
    ten times out of ten. Everything else passes.

    When history is unavailable this ALLOWS the trade and says so. A data outage
    must not silently become a trading halt; that failure mode has already cost
    this system a session (the broker chart API on 2026-08-05).
    """
    if not ENFORCE:
        return True, None
    lv = levels(symbol, on)
    if not lv or spot <= 0:
        return True, None
    sd = (side or "").upper()
    tol = TOLERANCE_PCT / 100.0
    if sd == "CE" and spot >= lv["r1"] * (1 + tol):
        return False, (f"{symbol} at {spot:,.0f} is at/above R1 {lv['r1']:,.0f} — "
                       f"CE into an extended move (0 of 10 such entries have won)")
    if sd == "PE" and spot <= lv["s1"] * (1 - tol):
        return False, (f"{symbol} at {spot:,.0f} is at/below S1 {lv['s1']:,.0f} — "
                       f"PE into an extended move (0 of 10 such entries have won)")
    return True, None


def describe(symbol: str, spot: float, on: datetime | None = None) -> str | None:
    """One-line human summary for the signal's driver list, or None."""
    lv = levels(symbol, on)
    if not lv or spot <= 0:
        return None
    if spot >= lv["tc"]:
        zone = "above the central range"
    elif spot <= lv["bc"]:
        zone = "below the central range"
    else:
        zone = "inside the central range"
    return (f"{symbol} {spot:,.0f} is {zone} "
            f"(CPR {lv['bc']:,.0f}–{lv['tc']:,.0f}); R1 {lv['r1']:,.0f}, S1 {lv['s1']:,.0f}")
