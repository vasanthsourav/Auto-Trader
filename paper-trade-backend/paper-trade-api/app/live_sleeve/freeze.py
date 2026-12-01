"""REAL-MONEY FREEZE — the admin portal's lock, with teeth.

Operator directive 2026-08-21: "once i have locked it no orders should be taken
care by the system for the real trade alone... paper trade should happen as it
is", scoped to entries AND exits, resuming automatically on unlock.

WHAT THIS IS NOT. `ops/HALT_ALL` (fleet halt) already stops new real ENTRIES
and deliberately leaves exits running, so an open position stays manageable.
This is the stronger switch the operator asked for: while it is on, the engine
places NO real order of any kind. Paper is untouched — it is the measurement
book and freezing it would cost data for no safety benefit.

BE CLEAR ABOUT THE COST: while frozen, open real positions have NO STOP LOSS.
The stop is still computed, displayed and recorded; nothing acts on it. That is
the operator's explicit choice, made with this consequence stated. Every
refusal is logged so the unmanaged risk is visible rather than implied.

A MARKER FILE, NOT MEMORY — the same reasoning as HALT_ALL. The API restarts
several times a day (deploys, supervisor respawns) and a safety flag that
silently lifts on restart is worse than no flag at all. It also means the
freeze can be cleared from a terminal (`rm ops/REAL_FROZEN`) if the portal
itself is down.

Cached for a second: the exit loop asks once per position per tick, and a stat
syscall per position per second is pointless when the answer changes on a
human's button press.
"""
from __future__ import annotations

import pathlib
import time
from typing import Any

import structlog

log = structlog.get_logger("real-freeze")

MARKER = pathlib.Path(__file__).resolve().parents[3].parent / "ops" / "REAL_FROZEN"
_TTL_S = 1.0
_cache: tuple[float, bool, str] = (0.0, False, "")


def state() -> tuple[bool, str]:
    """(frozen, note). Cheap enough to call once per position per tick."""
    global _cache
    now = time.time()
    if now - _cache[0] < _TTL_S:
        return _cache[1], _cache[2]
    try:
        if MARKER.exists():
            note = ""
            try:
                note = MARKER.read_text()[:160].strip()
            except Exception:  # noqa: BLE001
                pass
            _cache = (now, True, note)
        else:
            _cache = (now, False, "")
    except Exception as e:  # noqa: BLE001 — an unreadable marker must not wedge trading
        # FAIL OPEN, LOUDLY. Failing closed here would freeze real money on a
        # filesystem hiccup and, because exits are in scope, strand open
        # positions with no stop. A freeze is a deliberate act; infer it from
        # nothing.
        log.warning("real_freeze_check_failed", err=str(e)[:120])
        _cache = (now, False, "")
    return _cache[1], _cache[2]


def is_frozen() -> bool:
    return state()[0]


def set_frozen(on: bool, note: str = "") -> dict[str, Any]:
    """Write or remove the marker. Returns the resulting state."""
    global _cache
    try:
        if on:
            MARKER.parent.mkdir(parents=True, exist_ok=True)
            MARKER.write_text(note or "locked from the admin portal")
            log.warning("REAL_MONEY_FROZEN", note=note,
                        detail="no real entries AND no real exits — open "
                               "positions have NO stop until unlocked")
        else:
            MARKER.unlink(missing_ok=True)
            log.warning("REAL_MONEY_RESUMED",
                        detail="entries and exits are live again")
    finally:
        _cache = (0.0, False, "")      # force the next read to hit the disk
    frozen, n = state()
    return {"frozen": frozen, "note": n}
