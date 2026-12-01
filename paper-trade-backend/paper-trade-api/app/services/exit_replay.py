"""Replay a price path through the REAL exit code (monitor._update_trailing +
monitor.decide_exit) and report where, why and at what price it would exit.

Used by the golden-day test (a recorded path must keep producing the same exits,
so a refactor cannot quietly change what closes a position) and usable for
"what would the current settings have done on this day" questions.

Inside each 1-minute bar the price is visited open → low → high → close on an
up bar and open → high → low → close on a down bar; the monitor polls every few
seconds, so this is the natural tick order a bar implies. Exits fill at the
tick price that crossed the level, as the paper monitor does. The one-time SL
loosen (a DB-backed step) is not replayed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from . import exit_experiment, monitor


def exit_config(generator: str) -> dict[str, float]:
    """The paper exit config the monitor would resolve for `generator` with no
    per-user overrides: the defaults, then the flat-exit package overlay."""
    d = monitor.DEFAULTS
    base = {
        "slPct": d["slPct"] / 100, "targetPct": d["targetPct"] / 100,
        "trailActivatePct": d["trailActivatePct"] / 100, "trailFloorPct": d["trailFloorPct"] / 100,
        "trailBufferPct": d["trailBufferPct"] / 100, "trailTargetBufferPct": d["trailTargetBufferPct"] / 100,
        "breakevenTriggerPct": monitor.BREAKEVEN_TRIGGER_PCT, "breakevenLockPct": monitor.BREAKEVEN_LOCK_PCT,
    }
    return exit_experiment.apply(base, generator)


def _ticks(bar: dict[str, float]) -> list[float]:
    o, h, l, c = bar["o"], bar["h"], bar["l"], bar["c"]
    return [o, l, h, c] if c >= o else [o, h, l, c]


def replay(bars: list[dict[str, float]], *, generator: str, uid: str = "REPLAY",
           entry_time: datetime | None = None, qty: int = 100) -> dict[str, Any]:
    """bars: [{m, o, h, l, c}] with the entry at bars[0].o."""
    cfg = exit_config(generator)
    entry = float(bars[0]["o"])
    start = entry_time or datetime(2026, 1, 5, 4, 30, tzinfo=timezone.utc)   # 10:00 IST
    target_pct = cfg.get("targetPct")
    t: dict[str, Any] = {
        "symbol": "REPLAY", "exchange": "NFO", "product": "MIS", "side": "BUY", "qty": qty,
        "entry": entry, "sl": round(entry * (1 - cfg["slPct"]), 2),
        "target": round(entry * (1 + target_pct), 2) if target_pct else None,
        "trailActive": False, "trailSL": 0.0, "peakLTP": entry, "trailTargetActive": False,
        "partialBooked": False, "generator": generator, "slLooseCount": 0,
        "slPctEffective": cfg["slPct"] * 100, "entryTime": start.replace(tzinfo=None),
    }
    for bar in bars:
        now = start + timedelta(minutes=int(bar["m"]))
        for px in _ticks(bar):
            monitor._update_trailing(t, px, cfg, uid)
            _changed, reason, stop = monitor.decide_exit(t, px, uid, now_utc=now)
            if reason:
                return {"reason": reason, "minute": int(bar["m"]), "price": round(px, 2),
                        "peak": round(t["peakLTP"], 2), "stop": round(stop, 2),
                        "pnlPct": round((px / entry - 1) * 100, 2)}
    last = bars[-1]
    return {"reason": "HELD", "minute": int(last["m"]), "price": round(last["c"], 2),
            "peak": round(t["peakLTP"], 2), "stop": round(max(t["sl"], t["trailSL"]), 2),
            "pnlPct": round((last["c"] / entry - 1) * 100, 2)}
