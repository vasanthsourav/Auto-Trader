"""
Intraday bounce detector — surfaces reversal candidates the news-driven
pipeline would never catch.

Two signal types:
  bounce_back  — Underlying dropped ≥ DROP_PCT from intraday high, then
                 the last 2 5-minute candles closed higher than the prior.
                 Mean-reversion play. Side = CE.
  bounce_down  — Underlying rallied ≥ RALLY_PCT from intraday low, then
                 the last 2 5-minute candles closed lower than the prior.
                 Failed-rally play. Side = PE.

Both feed back into `signals.py` aggregation as a non-news driver. The
regular pipeline (option chain → ATM strike → 18-gate → phantom-strike
→ buying-power) handles execution unchanged.

Data source: Samco `/intraday/candleData` (1-min OHLCV bars), resampled
to 5m. Per-symbol responses cached for 60 s to bound load during a sweep
across all 214 F&O underlyings. Concurrency capped to BATCH_SIZE so we
don't fire 214 parallel calls at Samco. Failed fetches are skipped
silently — a single bad symbol must not crash the sweep.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from . import instruments
from . import samco3
from config.config_context import config

log = structlog.get_logger("bounce-detector")

BATCH_SIZE = 8
CANDLE_TTL_S = 60.0
DROP_PCT = config.trading.bounce_drop_pct
RALLY_PCT = config.trading.bounce_rally_pct

IST = ZoneInfo("Asia/Kolkata")
_INDEX_SET = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}

# (exchange, symbol) → {fetched_at: float, candles: list[dict]}
_candle_cache: dict[tuple[str, str], dict[str, Any]] = {}


# Patterns the scan is allowed to emit. See the evidence table in _scan_one.
_raw_patterns = os.getenv("ITB_BOUNCE_PATTERNS", "bounce_back,hammer_at_support")
_ENABLED_PATTERNS: set[str] | None = (
    None if _raw_patterns.strip().lower() == "all"
    else {p.strip() for p in _raw_patterns.split(",") if p.strip()})


def _today_window_iso() -> tuple[str, str]:
    """Return (sd, ed) ISO-8601 UTC strings spanning today's IST session
    open (09:15) to *now*. Samco's historicalChart takes ISO-Z strings."""
    now_utc = datetime.now(timezone.utc)
    today_open_ist = datetime.now(IST).replace(
        hour=9, minute=15, second=0, microsecond=0)
    sd = today_open_ist.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")
    ed = now_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return sd, ed


async def _fetch_candles(symbol: str, exchange: str = "NSE") -> list[dict[str, Any]]:
    """Fetch today's 1-min OHLCV bars for ``symbol``. Routes through the
    Samco 3.0 historicalChart adapter (was: Trade API /intraday/candleData
    before 2026-05-12). ``samco3.candles`` resolves symbol→token via
    search internally and projects to the same shape the legacy fetcher
    returned: ``[{t, open, high, low, close, vol}]`` with ``t`` in epoch
    ms. ``exchange`` is kept in the cache key for back-compat but is no
    longer used in the request — samco3 derives it from the resolved
    token (e.g. ``2885_NSE``).
    """
    key = (exchange, symbol)
    now = time.time()
    cached = _candle_cache.get(key)
    if cached and now - cached["fetched_at"] < CANDLE_TTL_S:
        return cached["candles"]

    if not samco3.has_session():
        # Sweep runs from the scheduler which has no UID cookie context;
        # the boot-time rebind already populated samco3 from the DB. If
        # we're still unbound here, something deeper is wrong — log once
        # and bail rather than spam the universe with 401s.
        log.warning("bounce_detector_no_samco3_session", symbol=symbol)
        _candle_cache[key] = {"fetched_at": now, "candles": []}
        return []

    sd, ed = _today_window_iso()
    # OWN BARS FIRST (2026-08-05). Built from the live arya tick stream, so a
    # broker chart outage — which on 05-08 returned Internal Server Error for
    # every symbol and silently stopped this detector — can no longer blind the
    # core strategy. Samco stays as the fallback because our bars only exist
    # from when the process started watching a token.
    try:
        from . import tick_candles as _tc
        _own = _tc.candles(await samco3._ensure_token(symbol) or symbol)
        if len(_own) >= 4:
            _candle_cache[key] = {"fetched_at": now, "candles": _own}
            return _own
    except Exception:  # noqa: BLE001 — fall through to the broker
        pass
    try:
        bars = await samco3.candles(symbol, start_iso=sd, end_iso=ed,
                                      resolution="1MIN")
        _candle_cache[key] = {"fetched_at": now, "candles": bars}
        return bars
    except Exception as e:
        log.warning("candles_fetch_failed", symbol=symbol, err=str(e))
        _candle_cache[key] = {"fetched_at": now, "candles": []}
        return []


def _resample_to_5m(c1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resample 1-min candles to 5-min. Drops a partial trailing bar."""
    if not c1m:
        return []
    out: list[dict[str, Any]] = []
    bucket: dict[str, Any] | None = None
    for c in c1m:
        t = c["t"]
        # Floor to a 5-min bucket boundary (UNIX ms).
        bucket_start = int(t - ((t // 60000) % 5) * 60000 - (t % 60000))
        if not bucket or bucket["t"] != bucket_start:
            if bucket:
                out.append(bucket)
            bucket = {"t": bucket_start, "open": c["open"], "high": c["high"],
                      "low": c["low"], "close": c["close"], "vol": c["vol"]}
        else:
            bucket["high"] = max(bucket["high"], c["high"])
            bucket["low"] = min(bucket["low"], c["low"])
            bucket["close"] = c["close"]
            bucket["vol"] += c["vol"]
    if bucket:
        out.append(bucket)
    return out


def _nearest_round(px: float) -> float | None:
    """Snap to the nearest 'major' round-number S/R based on price scale.

    Round numbers act as psychological S/R (Reliance ₹3000, BSE ₹4000,
    NIFTY 25000, etc.). Step sizes scale with price so we don't return
    a level the price has already crossed thirty times today.
    """
    if px <= 0:
        return None
    if px >= 5000:
        step = 100.0
    elif px >= 1000:
        step = 50.0
    elif px >= 200:
        step = 10.0
    elif px >= 50:
        step = 5.0
    else:
        step = 1.0
    return round(px / step) * step


def _detect_bounce(c5m: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return reversal metadata or None. Needs ≥ 4 5-min bars.

    Patterns (in priority order — first match wins so the strongest
    setup gets reported):
      1. bounce_back / bounce_down       — multi-bar drawdown/rally reversal off day extreme
      2. hammer_at_support               — single-bar bullish reversal at day_low + volume
      3. shooting_star_at_resistance     — single-bar bearish reversal at day_high + volume
      4. bullish_engulfing_at_support    — 2-bar engulfing pattern at day_low
      5. bearish_engulfing_at_resistance — 2-bar engulfing pattern at day_high
      6. day_open_reclaim_bull           — wicked below today's open, last close back above
      7. day_open_reject_bear            — spiked above today's open, last close back below
      8. round_number_reject_bear        — tagged round number from below, closed back under
      9. round_number_reclaim_bull       — tagged round number from above, closed back over
    """
    if not c5m or len(c5m) < 4:
        return None
    highs = [c["high"] for c in c5m]
    lows = [c["low"] for c in c5m]
    closes = [c["close"] for c in c5m]
    day_high = max(highs)
    day_low = min(lows)
    ltp = closes[-1]
    last_bar = c5m[-1]
    prev_bar = c5m[-2]
    day_open = c5m[0]["open"]
    last, prev, prev2 = closes[-1], closes[-2], closes[-3]

    if day_high <= 0 or day_low <= 0:
        return None
    drawdown_pct = ((day_high - ltp) / day_high) * 100
    rally_pct = ((ltp - day_low) / day_low) * 100

    # bounce_back: dropped ≥ DROP_PCT from day high, last 2 bars > prior2.
    if drawdown_pct >= DROP_PCT and last > prev2 and prev > prev2:
        return {
            "type": "bounce_back", "side": "CE",
            "strength": min(20, drawdown_pct * 3 + rally_pct),
            "refLevel": round(day_low, 2),
            "currentPx": round(ltp, 2),
            "drawdownPct": round(drawdown_pct, 2),
            "reclaimedPct": round(rally_pct, 2),
            "reversalBars": 2,
        }

    # bounce_down: rallied ≥ RALLY_PCT from day low, last 2 bars < prior2.
    if rally_pct >= RALLY_PCT and last < prev2 and prev < prev2:
        return {
            "type": "bounce_down", "side": "PE",
            "strength": min(20, rally_pct * 3 + drawdown_pct),
            "refLevel": round(day_high, 2),
            "currentPx": round(ltp, 2),
            "rallyPct": round(rally_pct, 2),
            "fadeFromHighPct": round(drawdown_pct, 2),
            "reversalBars": 2,
        }

    # ── Single-bar candle patterns at intraday S/R ──────────────────────
    # Volume confirmation uses the avg of the 5 bars BEFORE the latest one.
    avg_vol = sum(c.get("vol") or 0 for c in c5m[-6:-1]) / 5 if len(c5m) >= 6 else 0
    body = abs(last_bar["close"] - last_bar["open"])
    upper_wick = last_bar["high"] - max(last_bar["close"], last_bar["open"])
    lower_wick = min(last_bar["close"], last_bar["open"]) - last_bar["low"]
    rng = last_bar["high"] - last_bar["low"]
    vol_ok = avg_vol > 0 and (last_bar.get("vol") or 0) > avg_vol * 1.4
    near_low = day_low > 0 and (last_bar["low"] - day_low) / day_low < 0.005
    near_high = day_high > 0 and (day_high - last_bar["high"]) / day_high < 0.005

    # Hammer at support: long lower wick, small body, close in upper third, near day low.
    if rng > 0 and near_low and vol_ok and lower_wick > 2 * body and upper_wick < body:
        return {
            "type": "hammer_at_support", "side": "CE",
            "strength": min(20, 8 + drawdown_pct + (lower_wick / rng) * 8),
            "refLevel": round(day_low, 2),
            "currentPx": round(ltp, 2),
            "wickRatio": round(lower_wick / rng, 2),
            "volMult": round((last_bar.get("vol") or 0) / max(avg_vol, 1), 2),
            "reversalBars": 1,
        }

    # Shooting star at resistance: long upper wick, small body, close in lower third, near day high.
    if rng > 0 and near_high and vol_ok and upper_wick > 2 * body and lower_wick < body:
        return {
            "type": "shooting_star_at_resistance", "side": "PE",
            "strength": min(20, 8 + rally_pct + (upper_wick / rng) * 8),
            "refLevel": round(day_high, 2),
            "currentPx": round(ltp, 2),
            "wickRatio": round(upper_wick / rng, 2),
            "volMult": round((last_bar.get("vol") or 0) / max(avg_vol, 1), 2),
            "reversalBars": 1,
        }

    # Bullish engulfing at support: prior bar red, last bar green and engulfs prior body.
    prev_red = prev_bar["close"] < prev_bar["open"]
    last_green = last_bar["close"] > last_bar["open"]
    if (near_low and vol_ok and prev_red and last_green
            and last_bar["close"] > prev_bar["open"]
            and last_bar["open"] < prev_bar["close"]):
        return {
            "type": "bullish_engulfing_at_support", "side": "CE",
            "strength": min(20, 7 + drawdown_pct + (body / max(rng, 1)) * 5),
            "refLevel": round(day_low, 2),
            "currentPx": round(ltp, 2),
            "volMult": round((last_bar.get("vol") or 0) / max(avg_vol, 1), 2),
            "reversalBars": 2,
        }

    # Bearish engulfing at resistance: prior bar green, last bar red and engulfs prior body.
    prev_green = prev_bar["close"] > prev_bar["open"]
    last_red = last_bar["close"] < last_bar["open"]
    if (near_high and vol_ok and prev_green and last_red
            and last_bar["close"] < prev_bar["open"]
            and last_bar["open"] > prev_bar["close"]):
        return {
            "type": "bearish_engulfing_at_resistance", "side": "PE",
            "strength": min(20, 7 + rally_pct + (body / max(rng, 1)) * 5),
            "refLevel": round(day_high, 2),
            "currentPx": round(ltp, 2),
            "volMult": round((last_bar.get("vol") or 0) / max(avg_vol, 1), 2),
            "reversalBars": 2,
        }

    # ── Today's opening-price rejection (proxy for prev close + gap) ────
    # If price wicked below the opening level and the last bar closed back
    # above it, the open is acting as support. Mirror image for resistance.
    if day_open > 0:
        dist_pct = abs(ltp - day_open) / day_open * 100
        # Cap to 4% — beyond that, "open" isn't acting as a near-term level.
        if dist_pct < 4:
            if (last_bar["low"] < day_open * 0.998
                    and last_bar["close"] > day_open
                    and last_bar["close"] > last_bar["open"]):
                return {
                    "type": "day_open_reclaim_bull", "side": "CE",
                    "strength": min(18, 7 + dist_pct * 2),
                    "refLevel": round(day_open, 2),
                    "currentPx": round(ltp, 2),
                    "reversalBars": 1,
                }
            if (last_bar["high"] > day_open * 1.002
                    and last_bar["close"] < day_open
                    and last_bar["close"] < last_bar["open"]):
                return {
                    "type": "day_open_reject_bear", "side": "PE",
                    "strength": min(18, 7 + dist_pct * 2),
                    "refLevel": round(day_open, 2),
                    "currentPx": round(ltp, 2),
                    "reversalBars": 1,
                }

    # ── Round-number S/R rejection ─────────────────────────────────────
    rn = _nearest_round(ltp)
    if rn is not None and rn > 0:
        # Only meaningful if price actually tagged the level inside the last bar.
        rn_lower = rn * 0.998
        rn_upper = rn * 1.002
        # Test from below (resistance) — high tagged rn, close back below it.
        if last_bar["high"] >= rn_lower and ltp < rn * 0.997 and last_red:
            return {
                "type": "round_number_reject_bear", "side": "PE",
                "strength": min(15, 6 + ((last_bar["high"] - ltp) / max(ltp, 1)) * 100),
                "refLevel": rn,
                "currentPx": round(ltp, 2),
                "reversalBars": 1,
            }
        # Test from above (support) — low tagged rn, close back above it.
        if last_bar["low"] <= rn_upper and ltp > rn * 1.003 and last_green:
            return {
                "type": "round_number_reclaim_bull", "side": "CE",
                "strength": min(15, 6 + ((ltp - last_bar["low"]) / max(ltp, 1)) * 100),
                "refLevel": rn,
                "currentPx": round(ltp, 2),
                "reversalBars": 1,
            }

    return None


async def _scan_one(sym: str) -> dict[str, Any] | None:
    """Scan a single symbol — fetch → resample → detect.

    Skips indices: NIFTY/BANKNIFTY/etc. don't quote on
    `/intraday/candleData`, and `index_intel.py` already produces
    directional candidates for them via `/quote/indexQuote`.

    Early-session fallback: until we have enough 1-min bars to form four
    5-min buckets (~20 min post-open), detect on the raw 1-min series so
    the first signals can fire ~minute 4-5 of the session.
    """
    if sym in _INDEX_SET:
        return None
    c1m = await _fetch_candles(sym, "NSE")
    if len(c1m) < 4:
        return None
    c5m = _resample_to_5m(c1m)
    # No 1-minute fallback (2026-08-04). This was:
    #     series = c5m if len(c5m) >= 4 else c1m
    # which silently ran the SAME thresholds — 2-candle confirmation, DROP_PCT
    # from the intraday high — on 1-minute bars whenever fewer than four 5-min
    # candles existed, i.e. for the whole opening window. "Two consecutive
    # higher closes" is 10 minutes of sustained direction on 5-min bars but
    # only 2 on 1-min, so the detector ran at its loosest over the least
    # reliable prints of the day.
    #
    # It did NOT cause early entries — MIN_ENTRY_MINUTES (paper) and
    # _ENTRY_START (live) both hard-floor entries at 09:35 regardless of when a
    # signal appears. What it did was let a pattern derived from 2 minutes of
    # 1-min bars survive to become a 09:35 entry, competing on equal footing
    # with one built from real 5-minute structure. This is a signal-quality
    # fix, not a timing fix. Wait for genuine 5-minute bars.
    if len(c5m) < 4:
        return None
    b = _detect_bounce(c5m)
    if not b:
        return None
    # PATTERN ALLOWLIST (2026-08-13). The detector is nine rules wearing one
    # name, and they are not equally good. Replaying the PRODUCTION detector
    # over 1,768 stock-future sessions (Jul-2026) and scoring what the
    # underlying did next — against a random-bar baseline from the same
    # sessions, so intraday drift is controlled for — gave edge in points at
    # 15/30/60 min:
    #
    #   bounce_back                 CE  n=2239   +2.9  +2.2  +1.0   KEEP
    #   hammer_at_support           CE  n= 224   -2.4  -0.1  +1.0   KEEP (marginal)
    #   day_open_reclaim_bull       CE  n= 157   -3.6  -4.3  +3.2   drop
    #   round_number_reclaim_bull   CE  n= 489   -4.6  -3.9  -0.8   drop
    #   round_number_reject_bear    PE  n= 464   -4.0  -3.1  -2.2   drop
    #   shooting_star_at_resistance PE  n= 256   -5.8  -3.5  -3.1   drop
    #   bounce_down                 PE  n=3808   -6.5  -4.1  -3.5   drop (worst, biggest)
    #   day_open_reject_bear        PE  n= 115  -14.8 -14.0  -1.5   drop
    #
    # `bounce_down` is the highest-volume pattern in the book and it is
    # ANTI-predictive: it fires puts and the underlying then rises 46.4% of the
    # time against a 39.9% baseline. Live corroboration on the paper book:
    # bounce-news lost ₹3,919 on 12-Aug and ₹23,007 on 13-Aug across 106 trades,
    # while index-trend (which does not use this detector) made money both days.
    #
    # This removes LOSING trades rather than capping winners — the legitimate
    # way to lift a win rate. Set ITB_BOUNCE_PATTERNS to a comma list to change
    # it, or "all" to restore every pattern.
    if _ENABLED_PATTERNS and b.get("type") not in _ENABLED_PATTERNS:
        log.debug("bounce_pattern_disabled", symbol=sym, pattern=b.get("type"))
        return None
    return {"symbol": sym, **b}


async def scan_bounces(opts: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Sweep F&O underlyings for bounce patterns. Returns candidates in
    the `signals.py` candidate shape so they can merge with news-driven
    candidates downstream."""
    opts = opts or {}
    if opts.get("symbols"):
        universe = opts["symbols"]
    else:
        # Use the async loader so we hit the DB (or refresh) instead of the
        # synchronous in-memory cache, which is empty until either the
        # 09:14 pre-market scan ran or someone explicitly populated it.
        u = await instruments.get_fno_universe()
        universe = [x["symbol"] for x in u["underlyings"]]
    if not universe:
        return []

    found: list[dict[str, Any]] = []
    for i in range(0, len(universe), BATCH_SIZE):
        batch = universe[i:i + BATCH_SIZE]
        results = await asyncio.gather(*(_scan_one(s) for s in batch),
                                        return_exceptions=True)
        for r in results:
            if isinstance(r, dict):
                found.append(r)

    candidates: list[dict[str, Any]] = []
    for b in found:
        t = b["type"]
        if t == "bounce_back":
            title = (f"Bounce back — drop {b['drawdownPct']}% from high, "
                     f"reclaiming {b['reclaimedPct']}% off low ({b['reversalBars']}-bar reversal)")
        elif t == "bounce_down":
            title = (f"Bounce down — rally {b['rallyPct']}% from low, "
                     f"rejected {b['fadeFromHighPct']}% off high ({b['reversalBars']}-bar reversal)")
        elif t == "hammer_at_support":
            title = (f"Hammer at day-low ₹{b['refLevel']} — lower-wick {b['wickRatio']}, "
                     f"vol {b['volMult']}× avg")
        elif t == "shooting_star_at_resistance":
            title = (f"Shooting star at day-high ₹{b['refLevel']} — upper-wick {b['wickRatio']}, "
                     f"vol {b['volMult']}× avg")
        elif t == "bullish_engulfing_at_support":
            title = f"Bullish engulfing at day-low ₹{b['refLevel']} — vol {b['volMult']}× avg"
        elif t == "bearish_engulfing_at_resistance":
            title = f"Bearish engulfing at day-high ₹{b['refLevel']} — vol {b['volMult']}× avg"
        elif t == "day_open_reclaim_bull":
            title = f"Reclaim of day-open ₹{b['refLevel']} — opening price acting as support"
        elif t == "day_open_reject_bear":
            title = f"Rejection at day-open ₹{b['refLevel']} — opening price acting as resistance"
        elif t == "round_number_reject_bear":
            title = f"Round-number rejection ₹{b['refLevel']} — psychological resistance held"
        elif t == "round_number_reclaim_bull":
            title = f"Round-number reclaim ₹{b['refLevel']} — psychological support held"
        else:
            title = f"Reversal pattern {t} at ₹{b.get('refLevel')}"
        # Conviction scaling: detector strength is 5-20. News candidates
        # can reach 50-100. Floor bounce conviction at 25 and scale 2.5×
        # so a strength-16 bounce lands at ~65 raw conviction — competitive
        # with a multi-news-driven candidate. 18-gate funnel still applies.
        candidates.append({
            "symbol": b["symbol"],
            "side": b["side"],
            "sector": "BOUNCE",
            "conviction": max(25, b["strength"] * 2.5),
            "drivers": [{
                "title": title,
                "source": "BounceDetector",
                "score": b["strength"] if b["side"] == "CE" else -b["strength"],
                "published": datetime.now(timezone.utc).isoformat(),
            }],
            "bounce": b,
            "source": "bounce",
        })
    if candidates:
        log.info("bounces_found", count=len(candidates),
                 symbols=[c["symbol"] for c in candidates])
    return candidates
