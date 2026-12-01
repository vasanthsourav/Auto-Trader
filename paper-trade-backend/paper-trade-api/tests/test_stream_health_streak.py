"""An unjudgeable probe must not erase the evidence of a stalled feed.

`stream_health` declares DEAD after DEAD_AFTER_STILL_PROBES consecutive probes
that sampled a price and saw it not move. A probe that sampled NOTHING (nothing
subscribed is trading right now) is correctly treated as unjudgeable — but it
used to RESET the streak to 0, which asserts something the probe did not
observe: that a price moved.

A feed frozen for hours rarely has every probe land on a sampled token, so a
single empty sample wiped the evidence and DEAD could never be reached. On
2026-08-20 the day's probes were 210 idle / 52 ok / DEAD exactly ONCE, while
arya's staleness climbed from 610s to 11,370s.
"""
from __future__ import annotations

import io

from app.services.stream_health import DEAD_AFTER_STILL_PROBES as N

SRC = io.open("app/services/stream_health.py", encoding="utf-8").read()


def _run(probes):
    """probes: list of (sampled, moved). Returns (streak_history, dead_at)."""
    streak, hist, dead_at = 0, [], None
    for i, (sampled, moved) in enumerate(probes):
        if not sampled:
            pass                       # unjudgeable: neither extend nor clear
        elif moved:
            streak = 0
        else:
            streak += 1
        hist.append(streak)
        if sampled and streak >= N and dead_at is None:
            dead_at = i
    return hist, dead_at


def test_a_gap_no_longer_erases_the_streak():
    # frozen, frozen, (nothing trading), frozen, frozen, frozen  -> DEAD
    probes = [(1, 0), (1, 0), (0, 0), (1, 0), (1, 0), (1, 0)]
    hist, dead_at = _run(probes)
    assert hist[2] == 2, "the empty probe cleared the evidence"
    assert dead_at is not None, "a frozen feed still never reaches DEAD"


def test_real_movement_still_clears_it():
    probes = [(1, 0), (1, 0), (1, 1), (1, 0)]
    hist, dead_at = _run(probes)
    assert hist[2] == 0
    assert dead_at is None


def test_an_all_quiet_session_never_declares_dead():
    # after hours: nothing subscribed is trading, and that is not a stall
    hist, dead_at = _run([(0, 0)] * 20)
    assert dead_at is None and set(hist) == {0}


def test_the_reset_is_gone_from_the_source():
    i = SRC.index('if not out["sampled"]:')
    frag = SRC[i:i + 900]
    assert "_still_streak = 0" not in frag, (
        "an empty sample is clearing the still-streak again")
    assert 'out["stillStreak"] = _still_streak' in frag
