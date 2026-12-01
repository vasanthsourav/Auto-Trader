"""Tick-speed high-water marks, so the ratchet ladder never misses a rung.

THE PROBLEM THIS SOLVES. The ladder (see exit_experiment.py) steps the stop up
when the PEAK clears +13%, +23%, +33%. Both exit loops sample the price on a
timer — real money every second, paper every five — and a rung is only recorded
if a sample happens to land while the price is above it. Option premia move in
bursts: a contract can spike through +13%, print for a few hundred milliseconds
and fall back between two samples. The trade genuinely reached the rung, the
book never saw it, and the stop stays at -8% instead of locking +10%.

Sampling faster is the obvious answer and the wrong one. It was already tried
and rejected in monitor.py: the tick cost ~2.26s with ten positions, so a
one-second poll simply queued. And it does not actually fix this — any polling
interval, however short, can still straddle a spike.

So do not sample. LISTEN. The arya stream already pushes every tick into the
process, and `stream.add_tick_observer` exists for exactly this. Keeping a
running maximum per token is O(1) per tick against a dict, which is cheap
enough for the stream's hot loop (the observer contract requires synchronous
and cheap, and this is one comparison and one store).

The exit loops then take max(their own sampled peak, this one). They keep full
authority over what to DO about it — nothing here exits a position or touches
the database. This module only makes sure that when the ladder is evaluated, it
is evaluated against the highest price the market actually printed rather than
the highest price we happened to look at.
"""
from __future__ import annotations

import os
from typing import Any

import structlog

log = structlog.get_logger("fast-peak")

# DISABLED 2026-08-17 AFTER IT CAUSED REAL-MONEY LOSSES. The high-water marks
# it fed into the ratchet ladder were wrong by orders of magnitude — MARUTI
# entry Rs 172.60 got a stop of Rs 535.06, RELIANCE entry Rs 13.90 got Rs 98.69
# — because a stop ABOVE entry makes `ltp <= stop` true on the very first tick.
# Three positions opened and stopped out instantly this morning, one of them
# (RELIANCE) inside two seconds, paying full round-trip brokerage for nothing.
#
# The peaks are keyed by the STREAM's token while the exit loop looks them up by
# `live_positions.sym`; when those disagree the lookup returns some OTHER
# instrument's price — an option priced at 172 inherits its underlying's 13,900
# — and the ladder faithfully converts that into a rung 20 levels up.
#
# Off until the key spaces are proven identical. The exit loop's own
# max(peak_price, ltp) is the correct, pre-existing behaviour and needs nothing
# from this module.
ENABLED = os.getenv("ITB_FAST_PEAK", "0") == "1"

# token -> highest last-traded price seen since the position was registered.
_peaks: dict[str, float] = {}
_ticks_seen = 0
_installed = False


def on_tick(token: str, ltp: float) -> None:
    """Stream hot-loop callback. Must stay O(1) and must never raise."""
    global _ticks_seen
    try:
        if ltp is None or ltp <= 0:
            return
        t = str(token)
        cur = _peaks.get(t)
        if cur is None or ltp > cur:
            _peaks[t] = float(ltp)
        _ticks_seen += 1
    except Exception:  # noqa: BLE001 — a bad tick must never break the stream
        pass


def track(token: str, seed: float | None = None) -> None:
    """Begin tracking a token. `seed` is usually the entry price, so a position
    that never trades above entry still has a sane high-water mark."""
    t = str(token)
    if t not in _peaks and seed and seed > 0:
        _peaks[t] = float(seed)


def peak_of(token: str) -> float | None:
    return _peaks.get(str(token))


def forget(token: str) -> None:
    """Drop a closed position's mark, so a later re-entry starts clean rather
    than inheriting the previous trade's high."""
    _peaks.pop(str(token), None)


def stats() -> dict[str, Any]:
    return {"enabled": ENABLED, "installed": _installed,
            "tracked": len(_peaks), "ticksSeen": _ticks_seen}


def install() -> None:
    """Register the observer. Idempotent; safe to call from any boot path."""
    global _installed
    if not ENABLED or _installed:
        return
    try:
        from app.services.grpc import stream
        stream.add_tick_observer(on_tick)
        _installed = True
        log.warning("FAST_PEAK_INSTALLED",
                    detail="ratchet rungs now measured on streamed ticks, not "
                           "on the exit loop's sampling interval")
    except Exception as e:  # noqa: BLE001 — never block boot on the fast path
        log.warning("fast_peak_install_failed", err=str(e)[:140])
