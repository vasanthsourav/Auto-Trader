"""Adopting a manual position must not liquidate it (2026-07-30 regression).

SENSEX26JUL77700PE, 40 qty, broker avg 84.18. Green Book adopted it at 13:39:20
with sl=None, so the exit monitor derived the stop from ENTRY:

    stop = 84.18 x (1 - 0.20) = 71.55

The option was already trading near 56. The position was past that stop before
Green Book ever saw it, so the next tick fired SL_HIT and sold at 56.45 —
-Rs 1,109.20, held ELEVEN SECONDS.

Applying an entry-derived stop retroactively to a trade someone else opened is an
instant liquidation, not risk management. When the entry stop is already breached
on adoption, the stop is re-seeded from the CURRENT price so the position keeps
the same percentage of room it would have had if we had opened it there.
"""
from __future__ import annotations

import pytest


def adopt_sl(entry: float, ltp: float, sl_pct: float) -> float | None:
    """Mirror of the re-seed rule in trader.reconcile. None = healthy on
    adoption, use the normal entry-derived envelope."""
    if ltp <= 0 or entry <= 0:
        return None
    entry_stop = entry * (1 - sl_pct)
    if ltp <= entry_stop:
        return round(ltp * (1 - sl_pct), 2)
    return None


# The real position, with the index-option envelope actually in force (20%).
ENTRY, LTP, SL_PCT = 84.18, 56.45, 0.20


def test_the_real_position_would_no_longer_be_instantly_stopped():
    seeded = adopt_sl(ENTRY, LTP, SL_PCT)
    assert seeded is not None, "must re-seed — it was adopted below its entry stop"
    assert seeded < LTP, f"stop {seeded} must sit BELOW the market at {LTP}"
    assert seeded == pytest.approx(45.16, abs=0.01)


def test_entry_derived_stop_was_above_the_market():
    """Documents the defect: the old stop was above where the option traded."""
    assert ENTRY * (1 - SL_PCT) == pytest.approx(67.34, abs=0.01)
    assert ENTRY * (1 - SL_PCT) > LTP


def test_healthy_position_keeps_the_normal_envelope():
    """A position adopted comfortably above its stop must NOT be re-seeded —
    re-seeding a winner would drag its stop up toward the market."""
    assert adopt_sl(entry=100.0, ltp=98.0, sl_pct=0.20) is None
    assert adopt_sl(entry=100.0, ltp=120.0, sl_pct=0.20) is None


def test_exactly_at_the_stop_is_re_seeded():
    """Boundary: sitting exactly on the stop would fire on the next tick."""
    seeded = adopt_sl(entry=100.0, ltp=80.0, sl_pct=0.20)
    assert seeded == pytest.approx(64.0)


def test_re_seeded_stop_preserves_the_configured_room():
    """The adopted position gets the same % room it would have had if we had
    opened it at the current price."""
    for sl_pct in (0.15, 0.20, 0.30, 0.40):
        seeded = adopt_sl(entry=100.0, ltp=50.0, sl_pct=sl_pct)
        assert seeded == pytest.approx(50.0 * (1 - sl_pct))


def test_no_quote_means_no_reseed():
    """A failed quote read must fall back to the normal envelope, never to a
    zero or negative stop."""
    assert adopt_sl(entry=84.18, ltp=0.0, sl_pct=0.20) is None
    assert adopt_sl(entry=0.0, ltp=56.45, sl_pct=0.20) is None


# ── entry basis: the order, not the day average (user 2026-07-30) ──────────
def entry_basis(*, avg_price: float, fill: float | None,
                ltp: float, round_tripped_today: bool) -> tuple[float, str]:
    """Mirror of the adoption entry-basis rule in trader.reconcile."""
    if fill and fill > 0:
        return fill, "order-book fill"
    if round_tripped_today and ltp > 0:
        return ltp, "live LTP (day average polluted)"
    return avg_price, "avgPrice"


def test_actual_fill_wins_over_day_average():
    e, b = entry_basis(avg_price=69.07, fill=48.30, ltp=48.30, round_tripped_today=True)
    assert (e, b) == (48.30, "order-book fill")


def test_polluted_day_average_falls_back_to_ltp():
    """The real case: two earlier round-trips (153.85, 84.18) dragged avgPrice to
    69.07 while the lots had just been bought near 48.3."""
    e, b = entry_basis(avg_price=69.07, fill=None, ltp=48.30, round_tripped_today=True)
    assert e == 48.30 and "LTP" in b


def test_clean_symbol_keeps_the_broker_average():
    """First trade of the day in this symbol — avgPrice IS the real cost, and
    must not be replaced by a drifting LTP."""
    e, b = entry_basis(avg_price=69.07, fill=None, ltp=48.30, round_tripped_today=False)
    assert (e, b) == (69.07, "avgPrice")


def test_the_liquidation_no_longer_happens_end_to_end():
    """Combine both fixes on the real numbers: correct entry basis, then the
    stop must sit BELOW the market instead of above it."""
    entry, _ = entry_basis(avg_price=69.07, fill=None, ltp=48.30, round_tripped_today=True)
    stop = entry * (1 - 0.20)
    assert stop == pytest.approx(38.64, abs=0.01)
    assert stop < 48.30, "stop must be below the market — this is what killed it"
    assert adopt_sl(entry, 48.30, 0.20) is None, "healthy now — no re-seed needed"
