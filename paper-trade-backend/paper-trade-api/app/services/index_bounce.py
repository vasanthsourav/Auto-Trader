"""
Index bounce detector — mean-reversion on NIFTY / BANKNIFTY / FINNIFTY / SENSEX.

WHY THIS EXISTS
---------------
The house strategy is BOUNCE, not trend (user directive 2026-08-05: *"our
strategy is to detect the market bounce and not on the trend .. make sure we
follow everywhere"*). `bounce_detector` already does this correctly for stocks —
it waits for an extended move, requires a confirmed reversal, then takes the
counter-trend side. The two INDEX generators did the opposite:

    index_intel   bias = "bull" if change > 0  ->  up = CE
    trend_signals side = "CE" if chg > 0       ->  comment: "BUY with the trend"

That is momentum-chasing under a mean-reversion mandate, and it is the direct
cause of the user's 2026-08-03 complaint (quoted in signals.py): *"8 out of 10
times the market gets stable and our premium decays"* — the predictable result of
buying CE into an already-extended index.

It also explains a threshold collision: index conviction was `45 + |chg|*20`,
i.e. computed from DISTANCE ALREADY TRAVELLED, so a signal became tradeable at
exactly the 0.50% point where `INDEX_MOVED_PCT` began flagging "move played out".
Distance travelled is not evidence of continuation; for intraday index moves it
is mild evidence against. This module scores the SETUP instead: how extended the
move is (a deeper stretch is a better fade) and how convincingly it has turned.

NOT A SIGN FLIP. `index down -> CE` on its own is catching a falling knife. The
extension must be there AND the reversal must be confirmed on closes.

DATA SOURCE
-----------
Samco serves NO candles for spot indices — the negative tokens (-21, -22, -101)
return HTTP 200 with an empty payload. The index FUTURE is a real NFO contract
that does have candles, and over a few 5-minute bars it tracks spot closely
enough for a directional read (basis drifts slowly, and we use the SHAPE of the
move, not its absolute level).
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from . import samco3
from .bounce_detector import _resample_to_5m

log = structlog.get_logger("index-bounce")

IST = ZoneInfo("Asia/Kolkata")

# Indices move far less than single stocks: the stock detector's 1.5% would
# almost never trigger on NIFTY, which typically ranges 0.4-1.0% intraday. These
# are the index-scale equivalents of the same idea — "the move has run far enough
# that a fade is worth taking".
DROP_PCT = float(os.getenv("ITB_INDEX_BOUNCE_DROP_PCT", "0.50"))
RALLY_PCT = float(os.getenv("ITB_INDEX_BOUNCE_RALLY_PCT", "0.50"))

# Minimum completed 5-minute bars before any read is attempted. Four bars = 20
# minutes, matching the stock detector, so nothing fires off the opening auction.
MIN_BARS = int(os.getenv("ITB_INDEX_BOUNCE_MIN_BARS", "4"))

# Index -> the FUTURE whose candles we read. Resolved via _ensure_token, which
# maps the plain index name to its near-month NFO contract.
# Spot tokens for the tick-built bars (the ONLY working index candle source).
_INDEX_TOKENS = {"NIFTY": "-21", "BANKNIFTY": "-22",
                 "FINNIFTY": "-29", "SENSEX": "-101"}

_INDEX_FUTURES = {
    "NIFTY": "NIFTY",
    "BANKNIFTY": "BANKNIFTY",
    "FINNIFTY": "FINNIFTY",
    "SENSEX": "SENSEX",
}


async def _index_candles(name: str) -> list[dict[str, Any]]:
    """Today's 5-minute bars for an index, via its future. Empty on any failure —
    a data outage must never be dressed up as a flat tape."""
    now = datetime.now(IST)
    start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    if now < start:
        return []
    # OUR OWN BARS FIRST. Samco serves no spot-index candles at all, and on
    # 2026-08-05 its chart API was returning Internal Server Error for every
    # symbol anyway. The tick stream carries spot indices, so this path works
    # when the broker's does not.
    tok = _INDEX_TOKENS.get(name)
    if tok:
        try:
            from . import tick_candles as _tc
            own = _tc.candles(tok)
            if len(own) >= MIN_BARS * 5:      # enough 1-min bars to form 5-min ones
                return _resample_to_5m(own)
        except Exception:  # noqa: BLE001 — fall through to the broker
            pass
    try:
        # Z-format day window, NOT datetime.isoformat() (fixed 2026-09-01): the
        # chart API silently returns an EMPTY payload for "+05:30"-offset
        # timestamps — HTTP 200, zero bars, no error anywhere. The same request
        # in the "{day}T…Z" shape every working caller uses returned 36 bars for
        # the same contract in the same minute. This module logged
        # "index_bounce_insufficient bars=0" for every index on its first live
        # run because of exactly this.
        day = now.strftime("%Y-%m-%d")
        c1m = await samco3.candles(_INDEX_FUTURES.get(name, name),
                                   start_iso=f"{day}T00:00:00.000Z",
                                   end_iso=f"{day}T23:59:59.000Z",
                                   resolution="1MIN")
    except Exception as e:  # noqa: BLE001
        log.warning("index_bounce_candles_failed", index=name, err=str(e)[:110])
        return []
    return _resample_to_5m(c1m or [])


def detect(c5m: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A confirmed index bounce, or None.

    Mirrors `bounce_detector._detect_bounce`'s core: an extension from the day's
    extreme, then TWO closes turning back against it. The side is deliberately
    COUNTER to the extended move — that is the whole point.
    """
    if not c5m or len(c5m) < MIN_BARS:
        return None
    highs = [c["high"] for c in c5m]
    lows = [c["low"] for c in c5m]
    closes = [c["close"] for c in c5m]
    day_high, day_low = max(highs), min(lows)
    if day_high <= 0 or day_low <= 0:
        return None
    ltp = closes[-1]
    last, prev, prev2 = closes[-1], closes[-2], closes[-3]

    drawdown_pct = ((day_high - ltp) / day_high) * 100.0
    rally_pct = ((ltp - day_low) / day_low) * 100.0

    # Sold off from the high, now turning UP two closes running -> buy the bounce.
    if drawdown_pct >= DROP_PCT and last > prev2 and prev > prev2:
        reversal = ((last - prev2) / prev2 * 100.0) if prev2 else 0.0
        return {
            "type": "index_bounce_back", "side": "CE",
            "drawdownPct": round(drawdown_pct, 2),
            "reversalPct": round(reversal, 3),
            "refLevel": round(day_low, 2), "currentPx": round(ltp, 2),
            # Setup quality, NOT distance from the previous close: depth of the
            # stretch being faded plus the strength of the turn.
            "conviction": round(min(85.0, 50.0 + drawdown_pct * 20.0 + reversal * 10.0), 2),
            "reason": (f"Fell {drawdown_pct:.2f}% off the day high, then 2 closes "
                       f"turning up ({reversal:+.2f}%) — buying the bounce"),
        }

    # Rallied off the low, now rolling OVER two closes running -> fade it.
    if rally_pct >= RALLY_PCT and last < prev2 and prev < prev2:
        reversal = ((prev2 - last) / prev2 * 100.0) if prev2 else 0.0
        return {
            "type": "index_bounce_down", "side": "PE",
            "rallyPct": round(rally_pct, 2),
            "reversalPct": round(reversal, 3),
            "refLevel": round(day_high, 2), "currentPx": round(ltp, 2),
            "conviction": round(min(85.0, 50.0 + rally_pct * 20.0 + reversal * 10.0), 2),
            "reason": (f"Rallied {rally_pct:.2f}% off the day low, then 2 closes "
                       f"rolling over ({reversal:+.2f}%) — fading the move"),
        }
    return None


async def scan() -> list[dict[str, Any]]:
    """Confirmed index bounces right now. Never raises."""
    out: list[dict[str, Any]] = []
    for name in _INDEX_FUTURES:
        try:
            c5m = await _index_candles(name)
            if len(c5m) < MIN_BARS:
                log.info("index_bounce_insufficient", index=name, bars=len(c5m),
                         need=MIN_BARS)
                continue
            hit = detect(c5m)
            if hit:
                out.append({"symbol": name, "generator": "index-bounce", **hit})
                log.info("index_bounce_found", index=name, side=hit["side"],
                         conviction=hit["conviction"], type=hit["type"])
        except Exception as e:  # noqa: BLE001 — one index must not kill the scan
            log.warning("index_bounce_failed", index=name, err=str(e)[:110])
    return out


# ── SHADOW RECORDER (2026-08-31) ────────────────────────────────────────
#
# The two trend generators this module was written to replace were killed
# today (ITB_INDEX_TREND_GENERATORS, see signals.py) — they were 75% of the
# paper book's loss. This module had been sitting UNWIRED since it was
# written: zero callers, zero trades ever tagged "index-bounce".
#
# It now runs in SHADOW, in the scheduler seat the killed generator vacated:
# every confirmed setup is recorded here, no signal enters the tradable
# stream, no order can result. The record is what earns (or refuses) the
# promotion to paper trading — the same shadow-first path the MCX spread
# sleeve walks. Counterfactuals run on refLevel/currentPx against the index
# future's own candles; deliberately NO option selection or premiums here.
#
# DEDUPE: scan() re-confirms the same setup every cycle until the tape moves
# on, so the unique key is (day, symbol, side, ref_level) — a new day-extreme
# is a new setup, a re-print of the same one is INSERT IGNOREd.
INDEX_BOUNCE_SHADOW_ON = os.getenv("ITB_INDEX_BOUNCE_SHADOW", "1") == "1"
# The scheduler calls record_shadow() once per uid per signal cycle; the scan
# itself is uid-independent, so a module-level throttle keeps it to one sweep
# per ~4 minutes regardless of account count (candles are cached 60s anyway;
# this just avoids pointless repeat inserts).
_SHADOW_EVERY_S = 240.0
_last_shadow_at = 0.0

_SHADOW_DDL = """
CREATE TABLE IF NOT EXISTS index_bounce_shadow (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  day DATE NOT NULL,
  symbol VARCHAR(32) NOT NULL,
  side VARCHAR(4) NOT NULL,
  setup_type VARCHAR(32) NULL,
  conviction DECIMAL(6,2) NULL,
  ref_level DECIMAL(18,2) NOT NULL,
  current_px DECIMAL(18,2) NULL,
  stretch_pct DECIMAL(8,3) NULL,        -- drawdownPct / rallyPct at confirm
  reversal_pct DECIMAL(8,3) NULL,
  detail VARCHAR(255) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_setup (day, symbol, side, ref_level),
  INDEX idx_day (day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_shadow_ready = False


async def record_shadow() -> int:
    """Run scan() and persist any confirmed setups. Returns rows added.

    Best-effort and throttled; never raises. Needs a bound samco3 session for
    the candle reads, so call it where one exists (the scheduler's signal loop).
    """
    global _last_shadow_at, _shadow_ready
    if not INDEX_BOUNCE_SHADOW_ON:
        return 0
    import time as _t
    now = _t.monotonic()
    if now - _last_shadow_at < _SHADOW_EVERY_S:
        return 0
    _last_shadow_at = now
    try:
        from app.database import client as db
        if not _shadow_ready:
            await db.execute(_SHADOW_DDL)
            _shadow_ready = True
        hits = await scan()
        added = 0
        day = datetime.now(IST).date().isoformat()
        for h in hits:
            res = await db.execute(
                """INSERT IGNORE INTO index_bounce_shadow
                   (day, symbol, side, setup_type, conviction, ref_level,
                    current_px, stretch_pct, reversal_pct, detail)
                   VALUES (:d, :s, :side, :t, :c, :ref, :px, :st, :rev, :det)""",
                {"d": day, "s": h.get("symbol"), "side": h.get("side"),
                 "t": h.get("type"), "c": h.get("conviction"),
                 "ref": h.get("refLevel"), "px": h.get("currentPx"),
                 "st": h.get("drawdownPct") or h.get("rallyPct"),
                 "rev": h.get("reversalPct"),
                 "det": (h.get("reason") or "")[:255]})
            # sqlalchemy result rowcount: 1 = inserted, 0 = duplicate ignored
            try:
                added += int(getattr(res, "rowcount", 0) or 0)
            except Exception:  # noqa: BLE001
                pass
        if added:
            log.info("index_bounce_shadow_recorded", added=added, scanned=len(hits))
        return added
    except Exception as e:  # noqa: BLE001 — shadow must never break the cycle
        log.info("index_bounce_shadow_failed", err=str(e)[:120])
        return 0
