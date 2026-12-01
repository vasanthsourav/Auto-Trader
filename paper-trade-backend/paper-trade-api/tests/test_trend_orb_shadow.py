"""Index opening-range breakout shadow rule (2026-11-19) — pure simulation."""
from __future__ import annotations

from app.services.trend_orb_shadow import simulate


def _bars(path):
    """path: list of (HH:MM, close); o/h/l collapse to the close for clarity."""
    return [{"t": t, "o": c, "h": c, "l": c, "c": c} for t, c in path]


def _day(after):
    rng = [(f"09:{m:02d}", 100.0 + (0.2 if m % 2 else -0.2)) for m in range(15, 45)]
    return _bars(rng + after)


def test_no_breakout_is_no_trade():
    r = simulate(_day([("09:50", 100.1), ("13:30", 100.1)]))
    assert r["side"] == "-" and r["or_high"] == 100.2 and r["or_low"] == 99.8


def test_long_breakout_trails_and_exits():
    r = simulate(_day([("10:00", 100.5), ("11:00", 102.0), ("12:00", 101.4)]),
                 trail_pct=0.5)
    assert r["side"] == "CE" and r["entry_hm"] == "10:00"
    assert r["exit_how"] == "TRAIL" and r["exit_hm"] == "12:00"
    assert r["exit_spot"] == round(102.0 * 0.995, 2)
    assert r["r_index"] > 0


def test_short_breakout_hits_initial_stop():
    r = simulate(_day([("10:05", 99.5), ("10:30", 100.3)]), trail_pct=5)
    assert r["side"] == "PE" and r["exit_how"] == "STOP" and r["exit_spot"] == 100.2
    assert r["r_index"] == -1.0


def test_no_entry_after_last_entry():
    r = simulate(_day([("13:30", 101.0)]))
    assert r["side"] == "-"


def test_held_to_time_exit():
    r = simulate(_day([("10:00", 100.5), ("15:15", 101.0)]), trail_pct=5)
    assert r["side"] == "CE" and r["exit_how"] == "TIME" and r["exit_hm"] == "15:15"


def test_only_past_bars_decide_entry():
    """A later spike must not change an earlier decision (no look-ahead)."""
    base = [("10:00", 100.5), ("11:00", 101.0)]
    a = simulate(_day(base + [("15:15", 101.0)]), trail_pct=5)
    b = simulate(_day(base + [("14:00", 140.0), ("15:15", 101.0)]), trail_pct=5)
    assert a["entry_hm"] == b["entry_hm"] == "10:00"
