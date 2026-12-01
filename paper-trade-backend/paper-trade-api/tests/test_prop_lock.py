"""Proportional lock, MCX paper A/B (2026-11-17) — scope, control, label."""
from __future__ import annotations

import pytest

from app.services import monitor as M
from app.services import paper_broker as PB


@pytest.fixture
def lock_on(monkeypatch):
    monkeypatch.setattr(M, "PROP_LOCK_ACTIVATE_PCT", 3.0)
    monkeypatch.setattr(M, "PROP_LOCK_FRAC", 0.5)
    monkeypatch.setattr(M, "PROP_LOCK_GENS", frozenset({"mcx-momentum", "mcx-bounce"}))
    monkeypatch.setattr(M, "PROP_LOCK_EXEMPT_UIDS", frozenset({"AB10002"}))


def _t(gen="mcx-momentum", entry=100.0, sl=70.0, peak=100.0):
    return {"symbol": "581987_MFO", "entry": entry, "sl": sl, "target": None,
            "trailActive": False, "trailSL": 0.0, "peakLTP": peak,
            "trailTargetActive": False, "generator": gen}


_CFG = {"trailActivatePct": 99.0, "trailFloorPct": 0.0, "trailBufferPct": 0.10,
        "targetPct": 9.99, "trailTargetBufferPct": 0.05,
        "breakevenTriggerPct": 99.0, "breakevenLockPct": 0.0}


def test_off_by_default_changes_nothing(monkeypatch):
    monkeypatch.setattr(M, "PROP_LOCK_ACTIVATE_PCT", 0.0)   # the code default
    monkeypatch.setattr(M, "PROP_LOCK_FRAC", 0.0)
    t = _t()
    M._update_trailing(t, 104.0, _CFG, "AB10001")
    assert t["sl"] == 70.0, "with the env unset the lock must not exist"


def test_locks_half_the_peak_gain_on_mcx(lock_on):
    t = _t()
    M._update_trailing(t, 104.0, _CFG, "AB10001")        # peak +4%
    assert t["sl"] == pytest.approx(102.0)                  # keeps +2%
    M._update_trailing(t, 101.0, _CFG, "AB10001")         # pullback: never lowers
    assert t["sl"] == pytest.approx(102.0)


def test_does_not_arm_below_three_percent(lock_on):
    t = _t()
    M._update_trailing(t, 102.5, _CFG, "AB10001")
    assert t["sl"] == 70.0


def test_control_account_and_other_generators_untouched(lock_on):
    ctrl = _t()
    M._update_trailing(ctrl, 110.0, _CFG, "AB10002")
    assert ctrl["sl"] == 70.0, "AB10002 is the A/B control"
    idx = _t(gen="index-intel")
    M._update_trailing(idx, 110.0, _CFG, "AB10001")
    assert idx["sl"] == 70.0, "evidence is MCX-only; index options keep their exits"


def test_exit_is_labelled_prop_lock_and_whitelisted(lock_on):
    t = _t(sl=102.0, peak=104.0)                            # as reloaded from the DB
    assert M._prop_lock_bound(t, "AB10001")
    assert not M._prop_lock_bound(t, "AB10002")
    assert not M._prop_lock_bound(_t(sl=70.0, peak=104.0), "AB10001"), "a plain stop is SL_HIT"
    assert "PROP_LOCK" in PB.ALLOWED_EXIT_REASONS


def test_bounce_news_arm_with_per_generator_control(lock_on, monkeypatch):
    """19-Nov: bounce-news joins the lock on AB10001; AB10003 (same gates) is
    its control; the MCX arm on AB10003 is untouched."""
    monkeypatch.setattr(M, "PROP_LOCK_GENS",
                        frozenset({"mcx-momentum", "mcx-bounce", "bounce-news"}))
    monkeypatch.setattr(M, "PROP_LOCK_EXEMPT_BY_GEN",
                        M._parse_exempt_by_gen("bounce-news:AB10003"))
    assert M._prop_lock_applies(_t(gen="bounce-news"), "AB10001")
    assert not M._prop_lock_applies(_t(gen="bounce-news"), "AB10003")
    assert not M._prop_lock_applies(_t(gen="bounce-news"), "AB10002")
    assert M._prop_lock_applies(_t(gen="mcx-momentum"), "AB10003")
    t = _t(gen="bounce-news", entry=20.0, sl=19.0, peak=20.0)
    M._update_trailing(t, 21.0, _CFG, "AB10001")            # +5% peak
    assert t["sl"] == pytest.approx(20.5)                   # keeps +2.5%


def test_parse_exempt_by_gen():
    assert M._parse_exempt_by_gen("") == {}
    assert M._parse_exempt_by_gen("bounce-news:AB10003;mcx-bounce:A, B") == {
        "bounce-news": frozenset({"AB10003"}), "mcx-bounce": frozenset({"A", "B"})}
