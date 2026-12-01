"""Per-position budget for the live mirror (user 2026-07-30).

The mirror is reactive: it places whatever PAPER fired, in the order paper fired
it. On 2026-07-30 that order put the most expensive contract first —

    BANKNIFTY ₹22,471  -> FILLED, leaving ₹916 of a ₹23,387 account
    FINNIFTY  ₹20,283  -> refused, margin
    NIFTY      ₹7,890  -> refused, margin
    SENSEX     ₹7,770  -> refused, margin
    HINDALCO  ₹13,538  -> refused, margin

One position for the day, and the three cheapest candidates — which together fit
the account — were all turned away. The budget refuses any single order costing
more than its fair share of the REMAINING funds, so the balance spreads across
several positions instead of being eaten by whichever fired first.
"""
from __future__ import annotations

import pytest

TOLERANCE = 1.25


def slot_budget(funds: float, open_n: int, target: int = 3) -> float | None:
    """Mirror of trader._slot_budget, minus the DB read."""
    if target <= 1 or funds <= 0:
        return None
    slots_left = max(1, target - open_n)
    return (funds / slots_left) * TOLERANCE


def simulate(funds: float, fills: list[tuple[str, float]], target: int = 3):
    """Replay a day's paper fills through the mirror. Returns (placed, skipped)."""
    placed: list[tuple[str, float]] = []
    for name, cost in fills:
        budget = slot_budget(funds, len(placed), target)
        if budget is not None and cost > budget:
            continue                      # too expensive for one slot
        if cost > funds:
            continue                      # genuinely unaffordable
        placed.append((name, cost))
        funds -= cost
    return placed, funds


# The real 2026-07-30 sequence, in the order paper fired them.
TODAY = [
    ("BANKNIFTY", 22471.0),
    ("FINNIFTY", 20283.0),
    ("NIFTY", 7890.0),
    ("SENSEX", 7770.0),
    ("HINDALCO", 13538.0),
]
FUNDS = 23387.0


def test_without_budget_one_expensive_fill_eats_the_account():
    """Regression baseline — this is what actually happened."""
    placed, left = simulate(FUNDS, TODAY, target=1)   # target<=1 disables budgeting
    assert [n for n, _ in placed] == ["BANKNIFTY"]
    assert left == pytest.approx(916.0)


def test_budget_yields_multiple_positions_from_the_same_day():
    placed, left = simulate(FUNDS, TODAY, target=3)
    names = [n for n, _ in placed]
    assert len(placed) >= 2, f"expected 2-3 positions, got {names}"
    assert "BANKNIFTY" not in names, "the ₹22k contract must not take the whole account"
    assert left >= 0


def test_the_cheap_contracts_that_were_refused_now_get_in():
    """NIFTY and SENSEX each cost about a third of the account and were both
    turned away on the day. They are exactly what the budget is for."""
    placed, _ = simulate(FUNDS, TODAY, target=3)
    names = [n for n, _ in placed]
    assert "NIFTY" in names and "SENSEX" in names


def test_budget_relaxes_as_slots_fill():
    """With 3 targeted and 2 already open, the final slot may use what's left —
    otherwise the last of the money would sit idle forever."""
    assert slot_budget(10000, 0, 3) == pytest.approx(10000 / 3 * 1.25)
    assert slot_budget(10000, 2, 3) == pytest.approx(10000 * 1.25)


def test_tolerance_admits_a_marginally_over_contract():
    """₹23,387 over 3 slots is ₹7,796 exactly; a ₹7,890 NIFTY is 1.2% over and
    must still be allowed, or the account never deploys."""
    assert 7890.0 <= slot_budget(23387, 0, 3)
    assert 22471.0 > slot_budget(23387, 0, 3), "a ₹22k contract must still be refused"


def test_budgeting_is_disabled_at_target_one():
    assert slot_budget(23387, 0, 1) is None
    assert slot_budget(23387, 0, 0) is None


def test_no_budget_when_account_is_empty():
    assert slot_budget(0, 0, 3) is None
