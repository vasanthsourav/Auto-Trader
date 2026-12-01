"""A ladder exit is LADDER_LOCK, not BREAKEVEN_HIT (2026-08-18).

The ratchet ladder parks the stop ABOVE entry once the peak clears a rung, so
the `sl >= entry` test filed every ladder win as a breakeven scratch — 34 in
five days. Labels here are load-bearing: the daily learning sweep, the analyst's
loss buckets, the re-entry cooldowns and the LLM judge's evidence all key on
them, so the flat-exit experiment would have been reviewed on 26-Aug with its
only working mechanism recorded under the name of one that is switched off.
"""
import inspect

from app.services import exit_experiment as E
from app.services import monitor


def _label(trail_active: bool, trail_sl: float, sl: float, entry: float,
           peak: float) -> str:
    """The decision from the tick loop."""
    lad = E.ladder(entry, max(peak, entry))
    if trail_active and trail_sl >= sl:
        return "TRAIL_HIT"
    if lad is not None and sl >= entry:
        return "LADDER_LOCK"
    if sl >= entry:
        return "BREAKEVEN_HIT"
    return "SL_HIT"


def test_a_ladder_win_is_labelled_ladder_lock():
    """FINNIFTY 18-Aug: entry 168.84, peak 196.95 (+16.6%), stop locked at
    +10% = 185.72. Previously recorded as BREAKEVEN_HIT."""
    assert _label(False, 0.0, 185.72, 168.84, 196.95) == "LADDER_LOCK"


def test_a_real_breakeven_scratch_is_still_breakeven():
    """Stop above entry but the peak never cleared the +13% rung."""
    assert _label(False, 0.0, 101.0, 100.0, 105.0) == "BREAKEVEN_HIT"


def test_an_ordinary_stop_is_still_sl_hit():
    assert _label(False, 0.0, 92.0, 100.0, 104.0) == "SL_HIT"


def test_the_trail_still_wins_when_it_bound():
    assert _label(True, 190.0, 185.72, 168.84, 196.95) == "TRAIL_HIT"


def test_the_ladder_check_precedes_the_breakeven_check():
    """Order matters — breakeven would otherwise swallow every ladder exit."""
    src = inspect.getsource(monitor)
    i_lad = src.index('reason = "LADDER_LOCK"')
    i_be = src.index('reason = "BREAKEVEN_HIT"')
    assert i_lad < i_be
