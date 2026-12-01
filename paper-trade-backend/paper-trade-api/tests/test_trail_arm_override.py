"""The operator's trail arm price must govern the EXIT, not just the display.

Shipped 2026-08-14: the admin panel let an operator set the trail, the screen
accepted it, and the position still armed on the envelope's percentage — an
edit the UI confirms and the engine ignores. These pin the override at the two
places it has to hold, so display and exit can never disagree again.
"""
import pytest


def _arm(ltp: float, entry: float, act_pct: float, pos_arm: float) -> bool:
    """The exact predicate from trader.py's exit loop."""
    profit_pct = (ltp - entry) / entry
    return (ltp >= pos_arm) if pos_arm > 0 else profit_pct >= act_pct


def test_operator_arm_price_governs_not_the_envelope():
    # entry 66.07, envelope arms at +6% => 70.03. Operator set 80.
    # At 75 the ENVELOPE would arm; the operator's 80 must not.
    assert _arm(75.0, 66.07, 0.06, 80.0) is False, (
        "armed at the envelope's 70.03 after the operator moved it to 80")
    assert _arm(80.0, 66.07, 0.06, 80.0) is True


def test_envelope_still_applies_when_no_override():
    assert _arm(70.5, 66.07, 0.06, 0.0) is True
    assert _arm(69.0, 66.07, 0.06, 0.0) is False


@pytest.mark.parametrize("bad", [0.0, None])
def test_absent_override_falls_back_cleanly(bad):
    assert _arm(70.5, 66.07, 0.06, float(bad or 0)) is True


def test_exit_loop_reads_the_column():
    """Guards the wiring: the predicate must read trail_arm_price from the row.
    A pure-logic test cannot catch the column being dropped from the query."""
    import inspect
    from app.live_sleeve import trader
    src = inspect.getsource(trader)
    assert 'p["trail_arm_price"]' in src
    assert "trail_active = ((ltp >= pos_arm)" in src
