"""First-hour grace stop for bounce-news (2026-09-30) — built OFF.

Trades that survive the first hour win 52%; the loss is almost all stop-outs
inside it. The grace window WIDENS the raw entry stop for the first N minutes.
A wider stop is the textbook way to raise win% while destroying R:R, so the
safety properties below are what make it safe to have in the code at all.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.services import monitor as M

NOW = datetime(2026, 9, 30, 5, 0, 0, tzinfo=timezone.utc)
ENTRY = NOW.replace(tzinfo=None) - timedelta(minutes=10)     # 10 min old, naive UTC


def _t(**kw):
    base = {"generator": "bounce-news", "side": "BUY", "entry": 100.0,
            "trailActive": False, "entryTime": ENTRY, "sl": 92.0}
    base.update(kw)
    return base


def _g(t, eff=92.0, gmin=30.0, gpct=12.0):
    return M._grace_widened_sl(t, eff, now=NOW, grace_min=gmin, grace_sl_pct=gpct)


def test_off_by_default():
    assert M.GRACE_MIN == 0 and M.GRACE_SL_PCT == 0, "grace stop armed without an env setting"
    assert M._grace_widened_sl(_t(), 92.0, now=NOW) == 92.0


def test_widens_the_raw_stop_inside_the_window():
    assert abs(_g(_t()) - 88.0) < 1e-9          # 12% below 100


def test_never_narrows_a_stop():
    """If the raw stop is already wider than the grace stop, keep it."""
    assert _g(_t(), eff=80.0) == 80.0


def test_steps_aside_once_a_ratchet_has_lifted_the_stop():
    """Breakeven / ladder / proportional lock put the stop at or above entry.
    Widening THAT would hand back profit the book already locked."""
    assert _g(_t(), eff=101.0) == 101.0
    assert _g(_t(), eff=100.0) == 100.0


def test_steps_aside_once_the_trail_is_active():
    assert _g(_t(trailActive=True)) == 92.0


def test_only_inside_the_window():
    old = ENTRY - timedelta(minutes=40)          # 50 min old, window is 30
    assert _g(_t(entryTime=old)) == 92.0


def test_only_bounce_news_and_only_longs():
    assert _g(_t(generator="mcx-momentum")) == 92.0
    assert _g(_t(side="SELL")) == 92.0


def test_unknown_age_gets_no_grace():
    assert _g(_t(entryTime=None)) == 92.0


def test_capped_at_the_inherited_ceiling():
    """The exit-geometry guards hold every stop to MAX_INHERITED_SL_PCT; the
    grace window may not become a way around that ceiling."""
    widest = 100.0 * (1 - M.MAX_INHERITED_SL_PCT / 100.0)
    assert _g(_t(), eff=99.0, gpct=60.0) >= widest - 1e-9


def test_is_pure():
    t = _t()
    snapshot = dict(t)
    _g(t)
    assert t == snapshot, "the grace computation wrote to the position"
