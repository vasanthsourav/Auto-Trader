"""A negative funds figure is an accounting artefact, not zero capacity.

The broker returns two numbers and EITHER can go negative. Taking the wrong one
has now silently zeroed out a funded account twice, in mirror images:

    2026-07-24   avlToTrade -47,297   cashBal +12,683
                 min() -> 0.  "no funds Rs 0" with Rs 12.7k idle.
                 Fixed by using cashBal alone.
    2026-08-24   avlToTrade +11,143   cashBal    -244
                 cashBal alone -> 0.  AB10001 placed no real order all
                 morning while holding Rs 11.1k.

`avlToTrade` goes negative when pledged collateral is over-utilised; `cashBal`
goes negative on a pending charge or unsettled debit. Neither means "you have
nothing". The larger of the two, floored at zero, is right for both.

Being optimistic is cheap and self-correcting — RMS is the real authority and
its quoted ceiling clamps this the moment it refuses one order. Being
pessimistic costs the whole trading day, silently, which is exactly what
happened.
"""
from __future__ import annotations

import io


def _spendable(cash: float, avl: float, reserved: float = 0.0) -> float:
    """The rule as written in available_margin_status."""
    return max(0.0, max(cash, avl) - reserved)


def test_the_2026_07_24_incident():
    assert _spendable(cash=12683, avl=-47297) == 12683


def test_the_2026_08_24_incident():
    assert _spendable(cash=-243.57, avl=11142.93) == 11142.93


def test_both_positive_takes_the_larger():
    assert _spendable(cash=5000, avl=9000) == 9000


def test_genuinely_empty_is_still_zero():
    assert _spendable(cash=0, avl=0) == 0
    assert _spendable(cash=-500, avl=-9000) == 0


def test_in_flight_commitments_still_subtract():
    assert _spendable(cash=-244, avl=11143, reserved=8000) == 3143


def test_neither_min_nor_cash_alone_survives_both_incidents():
    """Why the rule is max() and not either previous attempt."""
    assert min(12683, -47297) <= 0          # min() failed 24-Jul
    assert max(-243.57, 0) == 0             # cashBal-alone failed 24-Aug
    # max() is the only one correct for both
    assert _spendable(12683, -47297) > 0 and _spendable(-243.57, 11142.93) > 0


def test_the_source_uses_max_and_says_why():
    src = io.open("app/live_sleeve/execute.py", encoding="utf-8").read()
    assert "max(0.0, max(cash, avl) - _reserved_margin(uid))" in src
    assert "margin_figure_negative_using_larger" in src, (
        "a negative figure must be logged, not silently absorbed")
    # and RMS must still be able to clamp it back down
    assert "_rms is not None and _rms < val" in src
