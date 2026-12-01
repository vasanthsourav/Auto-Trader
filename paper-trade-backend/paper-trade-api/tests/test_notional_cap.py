"""The per-trade notional ceiling (2026-08-15).

Pins the bound that the conviction multiplier does not provide. The risk budget
bounds max-loss = cost x SL%, which is only a bound while the stop is enforced;
measured on this book the largest positions realise -20.9% against a configured
8%. These tests describe what one trade may be worth when that assumption fails.
"""
import pytest

from app.services import entry


def test_the_trade_that_motivated_this_is_capped():
    """PIDILITINDAUG261660PE: premium 36.43, lot 1000, sized to 10 lots =
    Rs 364,300. It lost Rs 76,132. At the Rs 100,000 ceiling it is 2 lots."""
    lots = entry._cap_lots_to_notional(10, 1000, 36.43, symbol="PIDILITE")
    assert lots == 2
    assert lots * 1000 * 36.43 <= entry.MAX_TRADE_NOTIONAL_INR


def test_ordinary_trades_are_untouched():
    """Median notional is Rs 18,700 — the ceiling must be invisible there,
    or it is not a tail guard, it is a resize of the whole book."""
    assert entry._cap_lots_to_notional(1, 50, 100.0) == 1      # Rs 5,000
    assert entry._cap_lots_to_notional(3, 75, 80.0) == 3       # Rs 18,000


def test_never_returns_zero_lots():
    """A single lot over the ceiling still trades, loudly. Returning 0 would
    make expensive contracts permanently untradeable — a different bug."""
    assert entry._cap_lots_to_notional(1, 1000, 500.0) == 1    # Rs 500,000
    assert entry._cap_lots_to_notional(5, 1000, 500.0) == 1


@pytest.mark.parametrize("lots,lot,prem", [(8, 500, 45.0), (20, 250, 60.0), (4, 1200, 90.0)])
def test_result_always_respects_the_ceiling(lots, lot, prem):
    got = entry._cap_lots_to_notional(lots, lot, prem)
    assert 1 <= got <= lots
    assert got == 1 or got * lot * prem <= entry.MAX_TRADE_NOTIONAL_INR


def test_disabled_by_zero():
    """Operators must be able to switch a risk guard off without a deploy."""
    old = entry.MAX_TRADE_NOTIONAL_INR
    try:
        entry.MAX_TRADE_NOTIONAL_INR = 0
        assert entry._cap_lots_to_notional(10, 1000, 36.43) == 10
    finally:
        entry.MAX_TRADE_NOTIONAL_INR = old
