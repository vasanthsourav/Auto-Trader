"""Stop-exit labelling (2026-07-29 regression).

On 2026-07-29 four index options exited at ~entry and were all logged SL_HIT —
two of them at a price ABOVE entry (147.38 → 148.01, 209.84 → 210.54). Nothing
was broken about the exit itself: the breakeven ratchet had raised the hard SL
to entry+LOCK after each ran +12%, so the stop that fired sat at ~entry, and the
trades were banked flat instead of round-tripping to −30%.

The LABEL was the defect, and it is load-bearing:
  • entry._check_consec_sl_cooldown blocks re-entry into any underlying that
    "already stopped out (SL_HIT) today" — breakeven exits locked NIFTY and
    SENSEX out for the session;
  • 3 SL_HITs on one side pause that side entirely;
  • analyst tags SL_HIT as `sl_bleed`, feeding the "full stop-outs are the
    dominant loss bucket" lesson the LLM judge uses to veto candidates.

So mislabelled protected exits made the desk progressively more restrictive on
evidence that was never real. These pins keep the three cases distinct.
"""
from __future__ import annotations

import pytest

from app.services import paper_broker


def classify(*, trail_active: bool, sl: float, entry: float) -> str:
    """The monitor's stop-exit classification, mirrored so the rule is pinned
    without standing up a tick loop, a feed and a DB."""
    if trail_active:
        return "TRAIL_HIT"
    if sl >= entry:
        return "BREAKEVEN_HIT"
    return "SL_HIT"


# The four real exits, with the stop the breakeven ratchet had set (entry×1.01).
REAL_EXITS = [
    ("SENSEX30JUL2677500CE", 268.74, 268.60),
    ("NIFTY04AUG2624200CE", 147.38, 148.01),
    ("NIFTY04AUG2624250CE", 118.54, 118.16),
    ("SENSEX30JUL2677600CE", 209.84, 210.54),
]


@pytest.mark.parametrize("sym,entry,exit_px", REAL_EXITS)
def test_the_four_misreported_exits_are_breakeven_not_stopouts(sym, entry, exit_px):
    be_lock = round(entry * 1.01, 2)
    assert classify(trail_active=False, sl=be_lock, entry=entry) == "BREAKEVEN_HIT", sym
    # And each really did fire at the breakeven stop, not the original -30% one.
    assert exit_px <= be_lock, f"{sym} exit {exit_px} above breakeven stop {be_lock}"
    assert exit_px > entry * 0.70, f"{sym} exit was nowhere near the original SL"


def test_a_real_stopout_is_still_sl_hit():
    """A stop that never ratcheted — still below entry — stays SL_HIT, so the
    genuine loss bucket and its re-entry cooldown keep working."""
    assert classify(trail_active=False, sl=103.17, entry=147.38) == "SL_HIT"


def test_trail_still_wins_over_breakeven():
    """Once the trail arms it owns the exit label, even though its stop is also
    above entry — TRAIL_HIT and BREAKEVEN_HIT must not collapse together."""
    assert classify(trail_active=True, sl=160.0, entry=147.38) == "TRAIL_HIT"


def test_sl_exactly_at_entry_is_breakeven():
    """Boundary: a stop ratcheted to exactly entry is protection, not a loss."""
    assert classify(trail_active=False, sl=147.38, entry=147.38) == "BREAKEVEN_HIT"


def test_breakeven_hit_is_an_allowed_exit_reason():
    """paper_broker rejects unknown reasons — an unlisted label would make the
    close fail outright rather than mislabel it."""
    assert "BREAKEVEN_HIT" in paper_broker.ALLOWED_EXIT_REASONS
    assert "SL_HIT" in paper_broker.ALLOWED_EXIT_REASONS


def test_breakeven_is_not_tagged_as_sl_bleed():
    """The analyst's mistake tagger keys off the exact reason string. A
    breakeven exit must NOT earn `sl_bleed`, or it keeps inflating the "full
    stop-outs are the dominant loss bucket" lesson that drives the playbook —
    which is what made the judge progressively more restrictive."""
    from app.services.analyst import _tag_mistakes
    base = {"symbol": "NIFTY04AUG2624200CE", "qty": 65, "entry_price": 147.38,
            "exit_price": 148.01, "pnl": -10.57}

    assert "sl_bleed" in _tag_mistakes({**base, "exit_reason": "SL_HIT"})
    assert "sl_bleed" not in _tag_mistakes({**base, "exit_reason": "BREAKEVEN_HIT"})
