"""Tests for the MCX options-only entry gate (2026-07-07).

Single-contract MCX futures don't cover brokerage on an intraday round-trip,
so the engine restricts MCX to options. These pin that contract: futures
blocked, options through.
"""
from __future__ import annotations

from app.services import entry


async def test_mcx_future_blocked():
    r = await entry._check_mcx_options_only(
        {"segment": "MCX", "instrumentType": "future", "symbol": "CRUDEOILM"})
    assert r["ok"] is False
    assert "brokerage" in r["reason"].lower()


async def test_mcx_option_allowed():
    r = await entry._check_mcx_options_only(
        {"segment": "MCX", "instrumentType": "option", "side": "CE"})
    assert r["ok"] is True


async def test_equity_option_unaffected():
    r = await entry._check_mcx_options_only(
        {"segment": "NFO", "instrumentType": "option", "side": "PE"})
    assert r["ok"] is True


async def test_non_mcx_future_unaffected():
    # only MCX is restricted — an equity/index future (if any) isn't our concern here
    r = await entry._check_mcx_options_only(
        {"segment": "NFO", "instrumentType": "future"})
    assert r["ok"] is True


# ── MCX conviction pre-filter (2026-07-07) ──────────────────────────────────
# Regression guard for the 2nd "no MCX trade" root cause: MCX momentum scores
# cluster just under the equity bar (a clean crude trend topped out at 59.97 vs
# a 60 floor), so MCX must use its own lower threshold, not inherit stock's.
from app.services import auto_trader as at  # noqa: E402


def test_mcx_signal_uses_mcx_threshold_not_stock():
    sig = {"segment": "MCX", "symbol": "CRUDEOIL"}
    # stock bar 60, index bar 50, MCX bar 50 → MCX signal must get 50, not 60.
    assert at._threshold_for(sig, 60.0, 50.0, 50.0) == 50.0


def test_mcx_clean_trend_clears_its_bar_but_not_the_stock_bar():
    conv = 59.97  # the real CRUDEOIL score that was silently dropped
    sig = {"segment": "MCX", "symbol": "CRUDEOIL"}
    assert conv < at._threshold_for(sig, 60.0, 50.0, None)   # old: inherited 60 → dropped
    assert conv >= at._threshold_for(sig, 60.0, 50.0, 50.0)  # new: MCX bar 50 → clears


def test_non_mcx_ignores_mcx_threshold():
    # An equity stock signal must still get the stock bar even when an MCX bar exists.
    sig = {"segment": "FNO", "symbol": "TCS"}
    assert at._threshold_for(sig, 60.0, 50.0, 40.0) == 60.0
    # An index signal still gets the index bar.
    idx = {"segment": "FNO", "symbol": "NIFTY"}
    assert at._threshold_for(idx, 60.0, 50.0, 40.0) == 50.0
