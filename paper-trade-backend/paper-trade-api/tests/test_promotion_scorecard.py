"""Promotion scorecard (2026-11-17, gap 7) — the bar for real money."""
from __future__ import annotations

import importlib.util
import os
from datetime import date, timedelta

_P = os.path.join(os.path.dirname(__file__), "..", "..", "..", "ops", "studies", "promotion_scorecard.py")
_spec = importlib.util.spec_from_file_location("promotion_scorecard", _P)
SC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SC)

TODAY = date(2026, 11, 20)


def _trades(r_per_day, days):
    return [(TODAY - timedelta(days=k), r) for k in range(days) for r in r_per_day]


def test_r_uses_the_trades_own_stop_when_below_entry():
    assert SC.r_multiple(-1000, 100, 100, sl=90) == -1.0         # risk 100 x 10
    assert SC.r_multiple(-800, 100, 100, sl=105) == -1.0         # ratcheted: fall back to 8%


def test_consistent_positive_book_passes():
    v = SC.verdict(_trades([0.4, -0.2], 28), TODAY)
    assert v["pass"], v["checks"]


def test_one_great_week_is_not_enough():
    rs = [(TODAY, 30.0)] + [(TODAY - timedelta(days=k), -0.1) for k in range(7, 35) for _ in range(2)]
    v = SC.verdict(rs, TODAY)
    assert not v["pass"] and not v["checks"]["3/4 recent weeks positive"]


def test_too_few_sessions_fails():
    v = SC.verdict(_trades([1.0, 1.0, 1.0], 10), TODAY)
    assert not v["checks"][f"sessions >= {SC.MIN_SESSIONS}"]
