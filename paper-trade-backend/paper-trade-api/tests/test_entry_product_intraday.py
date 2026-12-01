"""Derivative ENTRIES go in as Intraday; exits follow the position (2026-08-19).

Operator directive: "since we are nearing expiry, buy the contracts on INTRADAY
so the margin will be reduced." Intraday (MIS) needs less margin than Overnight
(NRML), and into expiry that decides whether an entry fills at all — the margin
refusals that trapped AUBANK and NAUKRI on 17-Aug.
"""
import inspect

from app.live_sleeve import execute, trader


def test_options_enter_as_intraday():
    assert execute._product_for("NFO", "option") == "Intraday"
    assert execute._product_for("BFO", "option") == "Intraday"


def test_mcx_enters_as_intraday():
    assert execute._product_for("MCX", "option") == "Intraday"
    assert execute._product_for("MCX", "future") == "Intraday"


def test_cash_equity_is_untouched():
    """Delivery is a different question and this directive did not touch it."""
    assert execute._product_for("NSE", "equity") == "Delivery"
    assert execute._product_for("BSE", "") == "Delivery"


def test_it_is_revocable_without_a_deploy():
    assert execute.ENTRY_PRODUCT_DERIVATIVES in ("Intraday", "Overnight")


def test_exits_still_read_the_product_from_the_broker():
    """An Intraday open must be closed as Intraday and an Overnight open as
    Overnight — the exit must never assume the entry preference."""
    src = inspect.getsource(trader)
    assert 'broker_prod = (held.get(sym) or {}).get("product")' in src
    assert 'execute.normalize_product(broker_prod' in src
