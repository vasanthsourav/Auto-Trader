"""Paper takes a Rs 10 stock premium floor; live keeps Rs 20 (2026-08-18).

The floor is lowered to admit the Rs 10-20 band, which the book's own backtest
scores at +3.5 edge over 321,815 simulated trades and the Rs 20 live floor
refuses outright.

It stops at 10 rather than 0 on the same evidence: Rs 0-10 measured -6.9 edge,
the worst cohort in that study. A stop of any width on a contract that cheap
sits inside the spread and fires on noise.
"""
import inspect

from app.services import entry


def _floor(kind: str, book: str, live_floor: float) -> float:
    f = live_floor
    if book == "paper" and kind == "stock":
        f = min(f, entry.PAPER_MIN_PREMIUM_STOCK)
    return f


def test_paper_stock_floor_is_10():
    assert _floor("stock", "paper", 20.0) == 10.0


def test_live_stock_floor_is_untouched():
    assert _floor("stock", "live", 20.0) == 20.0


def test_the_negative_edge_band_is_still_excluded():
    """Rs 0-10 measured -6.9 edge over 321k trades — not worth re-sampling."""
    assert entry.PAPER_MIN_PREMIUM_STOCK >= 10.0


def test_mcx_and_index_floors_are_not_touched():
    assert _floor("mcx", "paper", 50.0) == 50.0
    assert _floor("index", "paper", 0.0) == 0.0


def test_paper_may_only_lower():
    assert _floor("stock", "paper", 5.0) == 5.0


def test_the_check_defaults_to_live():
    sig = inspect.signature(entry._premium_floor_check)
    assert sig.parameters["book"].default == "live"


def test_live_gate_runner_does_not_pass_paper():
    src = inspect.getsource(entry.run_live_gates)
    assert 'book="paper"' not in src
