"""Tests for the equity-curve drawdown math in track_record.

_max_drawdown is the number the honest track record shows as "max
drawdown" — a headline trust metric, so its arithmetic is pinned here.
It's a pure function; no mocking needed.
"""
from __future__ import annotations

from app.services.track_record import _max_drawdown


def test_peak_to_trough_drop():
    # rises 100->120, falls to 90 (worst), recovers to 110
    dd_abs, dd_pct = _max_drawdown([100, 120, 90, 110])
    assert dd_abs == 30.0          # 120 - 90
    assert dd_pct == 25.0          # 30 / 120


def test_monotonic_rise_has_no_drawdown():
    assert _max_drawdown([100, 110, 130]) == (0.0, 0.0)


def test_empty_curve_is_zero():
    assert _max_drawdown([]) == (0.0, 0.0)


def test_deepest_trough_wins_not_the_last():
    # a shallow late dip must not mask an earlier deeper one
    dd_abs, dd_pct = _max_drawdown([100, 50, 80, 75])
    assert dd_abs == 50.0          # the 100 -> 50 crash, not 80 -> 75


def test_new_peak_resets_the_reference():
    # drop is measured from the running peak, not the origin
    dd_abs, _ = _max_drawdown([100, 200, 150])
    assert dd_abs == 50.0          # 200 - 150, not 100 - 150
