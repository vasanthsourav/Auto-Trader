"""
Index Intelligence — NIFTY / BANKNIFTY / FINNIFTY directional read.

Returns the rich shape the dashboard's Index Intelligence tiles expect:
  high, low, estPremium, estCost, confidence, timing, reasons[], topNews
The FE renders `idx.estCost.toLocaleString(...)` unconditionally, so a
missing field would silently break the whole panel.

Migrated 2026-05-12: was ``samco.get_index_quote(name)`` (Trade API REST).
Now uses ``samco3.get_quote(token)`` (Samco 3.0 GraphQL via the bound
session). Samco 3.0 represents spot indices as negative-integer tokens
(``-21`` = Nifty 50, ``-22`` = Nifty Bank, etc.) — confirmed via
``symbolSearch`` — so we cache the resolution at module level.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import os

import structlog

from . import samco3

log = structlog.get_logger("index-intel")

# Minimum |changePct| before an index is called directional at all. Below this
# an index move is indistinguishable from bid-ask drift, and a CE/PE off that is
# a coin flip wearing a conviction score. Env-overridable so it can be tuned
# without a deploy.
#
# Loosened 0.15 -> 0.05 (2026-08-05). At 0.15 a flat morning produced NO index
# signals at all — NIFTY -0.09%, BANKNIFTY -0.11%, FINNIFTY +0.01% were all
# suppressed and the Signals panel showed only SENSEX, which reads as a broken
# feed rather than a quiet tape.
#
# That was belt-and-braces. TWO independent protections exist and they do
# different jobs: this deadband decides whether a signal EXISTS, while the
# conviction bar (indexThreshold 55, i.e. |chg| >= 0.50%) decides whether it may
# TRADE. Yesterday's actual bug was low-conviction index signals being traded —
# the threshold alone fixes that. Suppressing the signal object as well only
# cost visibility, and a trader who cannot see a weak read cannot judge it.
#
# 0.05 still refuses a direction on genuine noise (a few ticks off the previous
# close) while letting a real-but-small move surface with an honest low
# conviction that cannot clear 55.
INDEX_DEADBAND_PCT = float(os.getenv("ITB_INDEX_DEADBAND_PCT", "0.05"))

# 1-hour trend bias (checklist gate 2). Calendar days of 1-min history to pull —
# 5 covers a long weekend and still leaves enough completed hourly bars. Three
# hourly bars is the shortest window that describes a trend rather than a single
# hour's noise; below MIN_TREND_PCT across that window the tape is called flat.
TREND_LOOKBACK_DAYS = int(os.getenv("ITB_TREND_LOOKBACK_DAYS", "5"))
MIN_TREND_BARS = int(os.getenv("ITB_TREND_MIN_BARS", "3"))
MIN_TREND_PCT = float(os.getenv("ITB_TREND_MIN_PCT", "0.20"))
TREND_CACHE_TTL_S = float(os.getenv("ITB_TREND_CACHE_TTL_S", "60"))

# token -> (fetched_at, result). Caches None results too: when the chart feed
# can't serve an index, retrying every tick just burns round-trips to re-learn
# the same thing.
_TREND_CACHE: dict[str, tuple[float, dict | None]] = {}

# Index → Samco 3.0 token. Discovered via search 2026-05-12. MIDCPNIFTY
# ("Nifty Midcap Select") returned 0 hits across name variants; leaving
# ``token=None`` so the loop below skips it cleanly without raising. Add
# the token here once Samco exposes it.
_INDICES = [
    {"symbol": "NIFTY",      "token": "-21",  "lotSize": 65,  "step": 50},
    {"symbol": "BANKNIFTY",  "token": "-22",  "lotSize": 35,  "step": 100},
    {"symbol": "FINNIFTY",   "token": "-29",  "lotSize": 40,  "step": 50},
    {"symbol": "MIDCPNIFTY", "token": None,   "lotSize": 75,  "step": 25},
    {"symbol": "SENSEX",     "token": "-101", "lotSize": 10,  "step": 100},
]


def _resample_to_60m(c1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resample 1-min candles to hourly. Mirrors `bounce_detector._resample_to_5m`
    (same bar shape, same UNIX-ms `t`), bucketed to the hour. The trailing bucket
    is kept — intraday the newest hour is always partial, and dropping it would
    discard the most recent information, which is the part that matters."""
    if not c1m:
        return []
    out: list[dict[str, Any]] = []
    bucket: dict[str, Any] | None = None
    for c in c1m:
        bucket_start = int(c["t"] - (c["t"] % 3600000))
        if not bucket or bucket["t"] != bucket_start:
            if bucket:
                out.append(bucket)
            bucket = {"t": bucket_start, "open": c["open"], "high": c["high"],
                      "low": c["low"], "close": c["close"], "vol": c.get("vol") or 0}
        else:
            bucket["high"] = max(bucket["high"], c["high"])
            bucket["low"] = min(bucket["low"], c["low"])
            bucket["close"] = c["close"]
            bucket["vol"] += c.get("vol") or 0
    if bucket:
        out.append(bucket)
    return out


async def trend_1h(token: str, symbol: str | None = None) -> dict[str, Any] | None:
    """Real 1-hour trend bias for an index, or None when it cannot be measured.

    Added 2026-08-04. Checklist gate 2 ("1H trend bias confirmed") had never
    been backed by anything: the index-intel path hardcoded `trend1h: True` and
    every other path left it unset for an advisory pass. No hourly bar was ever
    fetched anywhere in the system.

    Returning None is a first-class outcome, not a failure to paper over — the
    caller must then leave the gate unsupplied so it reports honestly rather
    than asserting a confirmation that no data supports.

    Bias is the sign of the move across the completed hourly bars in the
    lookback, gated by MIN_TREND_PCT so a flat tape reads "flat" instead of
    being rounded into a direction by a stray tick.
    """
    # Cached (2026-08-04). The per-position advisory calls this for every open
    # index position on every poll; without a TTL that is one chart round-trip
    # per position per tick against a 5-day 1-min payload. An hourly bias does
    # not move meaningfully inside a minute.
    import time as _time
    _hit = _TREND_CACHE.get(token)
    if _hit and (_time.time() - _hit[0]) < TREND_CACHE_TTL_S:
        return _hit[1]

    ist = ZoneInfo("Asia/Kolkata")
    now = datetime.now(ist)
    start = (now - timedelta(days=TREND_LOOKBACK_DAYS)).replace(
        hour=9, minute=15, second=0, microsecond=0)

    # Samco's chart API does not serve SPOT indices (2026-08-05). Requesting the
    # negative spot token returns HTTP 200 with an empty payload — no error, just
    # no bars — so this gate silently produced nothing all session: 27 ×
    # `trend_1h_insufficient bars_1m=0 token=-101`, while stock tokens
    # (`NNNN_NSE`) returned candles perfectly well for the bounce detector.
    #
    # The index FUTURE is the fallback: `_ensure_token("NIFTY")` resolves to a
    # tradeable NFO contract (58072_NFO), which the chart API does serve. For a
    # 3-hour directional read the future tracks spot closely enough — basis
    # drifts slowly and we only take the SIGN of the move, not its magnitude.
    #
    # Candidates are tried in order and the first with enough bars wins; which
    # one worked is logged, so this stays diagnosable rather than mysterious.
    candidates = [c for c in (token, (symbol or "").upper() or None) if c]
    c1m: list[dict[str, Any]] = []
    used = None
    for cand in candidates:
        try:
            bars = await samco3.candles(cand, start_iso=start.isoformat(),
                                        end_iso=now.isoformat(), resolution="1MIN")
        except Exception as e:  # noqa: BLE001 — a chart hiccup must not block signals
            log.warning("trend_1h_fetch_failed", token=cand, err=str(e))
            continue
        if len(_resample_to_60m(bars or [])) >= MIN_TREND_BARS:
            c1m, used = bars, cand
            break
    c60 = _resample_to_60m(c1m or [])
    if len(c60) < MIN_TREND_BARS:
        log.info("trend_1h_insufficient", token=token, tried=candidates,
                 bars_1m=len(c1m or []), bars_60m=len(c60), need=MIN_TREND_BARS)
        _TREND_CACHE[token] = (_time.time(), None)
        return None
    log.info("trend_1h_source", token=token, used=used, bars_60m=len(c60))
    window = c60[-MIN_TREND_BARS:]
    first_open = float(window[0]["open"] or 0)
    last_close = float(window[-1]["close"] or 0)
    if first_open <= 0:
        return None
    move_pct = (last_close - first_open) / first_open * 100.0
    if abs(move_pct) < MIN_TREND_PCT:
        bias = "flat"
    else:
        bias = "bull" if move_pct > 0 else "bear"
    res = {"bias": bias, "movePct": round(move_pct, 2),
           "bars": len(c60), "window": MIN_TREND_BARS, "source": used}
    _TREND_CACHE[token] = (_time.time(), res)
    return res


async def compute_index_intel() -> dict[str, Any]:
    out: dict[str, Any] = {
        "indices": [],
        "generated": datetime.now(timezone.utc).isoformat(),
    }
    for idx in _INDICES:
        token = idx.get("token")
        if not token:
            log.debug("index_skipped_no_token", symbol=idx["symbol"])
            continue
        try:
            q = await samco3.get_quote(token)
        except Exception as e:
            log.warning("index_quote_failed", index=idx["symbol"], err=str(e))
            continue
        ltp = float(q.get("ltp") or 0)
        if ltp <= 0:
            continue
        change = float(q.get("change") or 0)
        change_pct = float(q.get("changePct") or 0)
        high = float(q.get("high") or ltp)
        low = float(q.get("low") or ltp)
        # Directional deadband (2026-08-04). `bias` keyed off the SIGN of
        # `change` alone, so an index sitting a paisa from its previous close
        # still emitted a full directional CE/PE. Paired with the old confidence
        # floor — exactly 50.0 at zero movement, equal to user 13's
        # indexThreshold — that made the conviction gate a no-op: every fresh
        # index signal cleared it no matter how small the move. Staleness was
        # the only thing that ever blocked one. Demand a real move first.
        if abs(change_pct) < INDEX_DEADBAND_PCT:
            continue
        bias = "bull" if change > 0 else "bear"
        side = "CE" if bias == "bull" else "PE"
        atm = round(ltp / idx["step"]) * idx["step"]
        # Re-based curve (2026-08-04). `50 + |chg|*5` needed a 7% index move to
        # reach its 85 cap, so real days (0–1.5%) squeezed into a 50–57.5 band
        # that carried no information — always-on below a 50 threshold, and
        # unreachable above 75. This spans 48–85 across the moves indices
        # actually make: 0.15% → 48, 0.75% → 60, 1.5% → 75, 2%+ → capped.
        confidence = min(85, 45 + abs(change_pct) * 20)
        # Real hourly bias, or None when the chart feed can't supply enough bars.
        # Carried on the payload so signals.py can fill checklist gate 2 with a
        # measurement — and leave it unsupplied when this is None.
        t1h = await trend_1h(token, idx["symbol"])
        est_premium = round(ltp * 0.005, 2)
        est_cost = round(est_premium * idx["lotSize"], 2)
        out["indices"].append({
            "symbol": idx["symbol"], "side": side, "bias": bias,
            "spot": ltp,
            "high": high, "low": low,
            "change": change, "changePct": change_pct,
            "bestStrike": atm, "lotSize": idx["lotSize"],
            "estPremium": est_premium,
            "estCost": est_cost,
            "confidence": round(confidence, 2),
            "score": round(abs(change), 2),
            "timing": "good",
            "reasons": [{
                "text": f"{idx['symbol']} {bias} {change:+.2f} ({change_pct:+.2f}%)",
                "tone": "good" if abs(change_pct) >= 0.3 else "neutral",
            }],
            "trend1h": t1h,
            "topNews": [], "pcr": None, "iv": None,
        })
    return out
