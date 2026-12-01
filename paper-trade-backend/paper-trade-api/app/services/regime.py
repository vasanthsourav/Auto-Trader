"""Market-regime classifier — tags the session so the strategy adapts.

The analyst's edge map proved regime matters: 'trend_neutral' (range) days win
~70% while strong-trend counter-moves win ~20%. One playbook in all weather
bleeds. This module reads the live index tape and classifies the day, so the
entry/sizing layer can lean in when conditions favor the strategy and pull back
when they don't.

Regimes (from multi-index trend strength + intraday volatility):
  TRENDING_UP / TRENDING_DOWN — |avg index %chg| >= STRONG_TREND_PCT and the
        major indices agree → take with-trend only, size normal.
  VOLATILE — wide intraday range (fast two-way moves) → size DOWN, raise the bar.
  RANGE — indices flat, tight range → mean-reversion bounces shine; size normal.
  MIXED — weak/conflicting signal → neutral.

VIX and breadth are not wired upstream yet (always None); they're left as hooks
so the classifier sharpens automatically once those feeds exist.

Public:
  await classify()        -> {regime, trend_pct, agree, vol_pct, vix, confidence, ...}
  await regime_params()   -> {size_mult, conviction_delta, note} the entry layer reads
"""
from __future__ import annotations

import time as _time
from typing import Any

import structlog

from . import samco3

log = structlog.get_logger("regime")

_INDICES = {"NIFTY": "-21", "BANKNIFTY": "-22", "SENSEX": "-101"}

STRONG_TREND_PCT = 0.60   # |avg %chg| beyond this = trending
RANGE_PCT = 0.25          # |avg %chg| below this = flat/range
VOL_RANGE_PCT = 1.40      # NIFTY intraday (high-low)/prevClose beyond this = volatile

# Intraday-shift detector (2026-07-02). trend_pct is DAY change vs prev
# close, so a gap-fade-recover session reads "MIXED" all afternoon while
# the tape is actually rallying — on 2026-07-02 the judge skipped 149
# afternoon setups citing the morning's mixed regime and 76% of the
# resolved skips would have won. We keep a rolling in-process NIFTY tape
# (one point per classify call) and reclassify MIXED/RANGE as trending
# when the last ~30 min moved more than SHIFT_TREND_PCT.
SHIFT_TREND_PCT = 0.30
SHIFT_WINDOW_S = 1800.0
_nifty_tape: list[tuple[float, float]] = []   # (epoch_s, ltp), pruned to window

_cache: dict[str, Any] = {"at": 0.0, "data": None}


def _intraday_shift(now: float, ltp: float) -> float | None:
    """%-move of NIFTY over the tape window ending now. None until the
    tape spans at least half the window (fresh process = no opinion)."""
    _nifty_tape.append((now, ltp))
    while _nifty_tape and now - _nifty_tape[0][0] > SHIFT_WINDOW_S:
        _nifty_tape.pop(0)
    if not _nifty_tape or (now - _nifty_tape[0][0]) < SHIFT_WINDOW_S / 2:
        return None
    base = _nifty_tape[0][1]
    return ((ltp - base) / base * 100) if base > 0 else None


async def classify() -> dict[str, Any]:
    """Classify the current session regime from the live index tape. Cached 60s."""
    now = _time.time()
    if _cache["data"] is not None and now - _cache["at"] < 60:
        return _cache["data"]

    chgs: list[float] = []
    nifty: dict[str, Any] = {}
    for name, tok in _INDICES.items():
        try:
            q = await samco3.get_quote(tok)
        except Exception:
            continue
        if not q or float(q.get("ltp") or 0) <= 0:
            continue
        chgs.append(float(q.get("changePct") or 0))
        if name == "NIFTY":
            nifty = q

    if not chgs:
        out = {"regime": "UNKNOWN", "trend_pct": 0.0, "agree": 0,
               "vol_pct": 0.0, "vix": None, "confidence": 0.0,
               "note": "index quotes unavailable"}
        _cache.update(at=now, data=out)
        return out

    trend = sum(chgs) / len(chgs)
    agree = sum(1 for c in chgs if (c > 0) == (trend > 0))  # indices agreeing with the avg
    agree_frac = agree / len(chgs)

    # Intraday volatility from NIFTY's day range vs prev close.
    pc = float(nifty.get("prevClose") or 0)
    hi = float(nifty.get("high") or 0)
    lo = float(nifty.get("low") or 0)
    vol_pct = ((hi - lo) / pc * 100) if (pc > 0 and hi > lo > 0) else 0.0

    shift = _intraday_shift(now, float(nifty.get("ltp") or 0)) if nifty else None

    if abs(trend) >= STRONG_TREND_PCT and agree_frac >= 0.66:
        regime = "TRENDING_UP" if trend > 0 else "TRENDING_DOWN"
        conf = min(1.0, abs(trend) / 1.2) * agree_frac
    elif vol_pct >= VOL_RANGE_PCT:
        regime = "VOLATILE"
        conf = min(1.0, vol_pct / 2.5)
    elif abs(trend) <= RANGE_PCT:
        regime = "RANGE"
        conf = 1.0 - abs(trend) / RANGE_PCT
    else:
        regime = "MIXED"
        conf = 0.4

    note = None
    if regime in ("MIXED", "RANGE") and shift is not None and abs(shift) >= SHIFT_TREND_PCT:
        # Day-change says flat, but the last half hour is actually moving —
        # trade the tape in front of us, not the morning's ghost.
        regime = "TRENDING_UP" if shift > 0 else "TRENDING_DOWN"
        conf = min(1.0, abs(shift) / 0.8) * 0.7
        note = f"intraday shift {shift:+.2f}%/30min overrides flat day-change"

    out = {"regime": regime, "trend_pct": round(trend, 2), "agree": agree,
           "indices": len(chgs), "vol_pct": round(vol_pct, 2), "vix": None,
           "intraday_shift_pct": round(shift, 2) if shift is not None else None,
           "confidence": round(conf, 2), **({"note": note} if note else {})}
    _cache.update(at=now, data=out)
    log.info("regime_classified", **out)
    return out


# Per-regime tuning the entry / sizing layer reads. size_mult scales position
# size; conviction_delta is added to the conviction bar (higher = more selective).
_PARAMS = {
    "RANGE":         {"size_mult": 1.0,  "conviction_delta": 0,
                      "note": "range — mean-reversion favored, normal size"},
    "TRENDING_UP":   {"size_mult": 1.0,  "conviction_delta": 3,
                      "note": "uptrend — with-trend only (gate enforces), slightly selective"},
    "TRENDING_DOWN": {"size_mult": 1.0,  "conviction_delta": 3,
                      "note": "downtrend — with-trend only, slightly selective"},
    "VOLATILE":      {"size_mult": 0.5,  "conviction_delta": 10,
                      "note": "volatile — size halved, conviction bar raised +10"},
    "MIXED":         {"size_mult": 0.75, "conviction_delta": 5,
                      "note": "mixed — modestly cautious"},
    "UNKNOWN":       {"size_mult": 1.0,  "conviction_delta": 0, "note": "no data — neutral"},
}


async def regime_params() -> dict[str, Any]:
    r = (await classify())["regime"]
    p = dict(_PARAMS.get(r, _PARAMS["UNKNOWN"]))
    p["regime"] = r
    return p
