"""An operator's stop must be the stop — on the screen and in the engine.

TCS26AUG2260PE (entry 24.60) was set to 15.00 from the admin portal. The write
landed every time; the cell redrew at 17.22 and the operator reported "i cannot
set the SL to 15". 17.22 is entry x 0.70 — the value `stop_price` is seeded with
when a position opens, which the UI outranked the instruction with because it
treats that column as the trailed level in force.

These tests pin the precedence in both places that decide it, because the whole
class of bug is the two disagreeing.
"""
from __future__ import annotations

import io
import re

SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()


def _ratchet(stop_col: float | None, sl_col: float | None, entry: float):
    """The serializer's rule, as published to the UI."""
    return (stop_col if stop_col is not None
            and (sl_col is None or stop_col > entry) else None)


def _shown(sl, stop_price):
    """AdminAccounts.tsx: max(sl, stopPrice) when both exist."""
    if sl is not None and stop_price is not None:
        return max(sl, stop_price)
    return sl if sl is not None else stop_price


def test_the_reported_position_now_shows_the_operator_stop():
    entry, seed, operator = 24.60, 17.22, 15.00
    assert _shown(operator, _ratchet(seed, operator, entry)) == 15.00


def test_a_real_ratchet_still_wins():
    # trail climbed to 28.00 on a 24.60 entry: above the operator's floor and
    # the level that would actually fire, so it must keep the column.
    entry, locked, operator = 24.60, 28.00, 15.00
    assert _ratchet(locked, operator, entry) == 28.00
    assert _shown(operator, _ratchet(locked, operator, entry)) == 28.00


def test_seed_still_governs_when_the_operator_set_nothing():
    entry, seed = 24.60, 17.22
    assert _ratchet(seed, None, entry) == 17.22


def test_engine_gates_the_seed_on_the_same_test():
    # base_sl <- operator SL, then the seed is zeroed unless it is above entry.
    m = re.search(r"_ratchet = float\(p\[\"stop_price\"\] or 0\)\s*\n"
                  r"\s*if pos_sl > 0 and _ratchet <= entry:\s*\n"
                  r"\s*_ratchet = 0\.0", SRC)
    assert m, "the exit loop no longer gates the seeded stop_price"


def test_engine_never_reads_the_raw_column_into_its_max():
    # Both max() sites must go through the gated value; a raw read reinstates
    # the seed and the screen and the engine diverge again.
    assert 'max(float(p["stop_price"] or 0), trail_stop' not in SRC
    assert 'max(stop, _l_sl, float(p["stop_price"] or 0))' not in SRC
    assert "stop = max(_ratchet, trail_stop, base_sl)" in SRC
    assert "stop = max(stop, _l_sl, _ratchet)" in SRC


def test_serializer_publishes_the_gated_value():
    assert '"stopPrice": _ratchet,' in SRC
    assert '"stopPrice": _stop_col,' not in SRC
