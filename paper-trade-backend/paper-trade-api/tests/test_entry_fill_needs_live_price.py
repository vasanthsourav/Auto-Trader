"""Opening paper fills need a live, in-range quote (2026-11-19).

AB10003's dead login 401'd every quote; the entry fell through to the caller's
limit (a frozen-chain premium) and booked FINNIFTY 27900PE at 140 while the
market traded 208-220. Exits keep the fallbacks so a position never strands.
"""
from __future__ import annotations

import asyncio

import pytest

from app.services import paper_broker as PB


@pytest.fixture
def broker(monkeypatch):
    orders = []

    async def tok(sym):
        return "123_NFO"

    async def append(uid, o):
        orders.append(o)

    async def no_intrinsic(sym):
        return 0.0

    monkeypatch.setattr(PB, "require_uid", lambda: "AB10003")
    monkeypatch.setattr(PB.samco3, "resolve_option_token", tok)
    monkeypatch.setattr(PB.positions_data, "append_order", append)
    monkeypatch.setattr(PB, "_intrinsic_value_for", no_intrinsic)
    return orders


def _quote(monkeypatch, q):
    async def get_quote(_t):
        if isinstance(q, Exception):
            raise q
        return q
    monkeypatch.setattr(PB.samco3, "get_quote", get_quote)


def _buy(**kw):
    return asyncio.run(PB.place_order(symbol="FINNIFTY23NOV2627900PE", side="BUY",
                                      qty=60, price=140.3, order_type="LIMIT", **kw))


def test_dead_session_entry_is_refused_not_filled_at_limit(broker, monkeypatch):
    _quote(monkeypatch, RuntimeError("http 401 on quote"))
    res = _buy(opening=True)
    assert "orderNumber" not in res and "no live quote" in res["statusMessage"]
    assert broker == []


def test_exit_still_falls_back_to_limit(broker, monkeypatch):
    _quote(monkeypatch, RuntimeError("http 401 on quote"))
    res = asyncio.run(PB.place_order(symbol="FINNIFTY23NOV2627900PE", side="SELL",
                                     qty=60, price=227.0, order_type="LIMIT"))
    assert res["orderNumber"] and res["fillPrice"] > 0


def test_quote_outside_day_range_refused(broker, monkeypatch):
    _quote(monkeypatch, {"ltp": 140.3, "high": 237.7, "low": 205.0})
    res = _buy(opening=True)
    assert "orderNumber" not in res and "outside" in res["statusMessage"]


def test_live_in_range_quote_fills(broker, monkeypatch):
    _quote(monkeypatch, {"ltp": 218.0, "high": 237.7, "low": 205.0})
    res = _buy(opening=True)
    assert res["orderNumber"] and abs(res["fillPrice"] - 218.0) < 3


def test_quote_without_range_fields_still_fills(broker, monkeypatch):
    """arya-shaped quotes may carry no high/low — don't refuse on missing data."""
    _quote(monkeypatch, {"ltp": 218.0})
    assert _buy(opening=True)["orderNumber"]


def test_mcx_token_symbol_is_quoted_directly(broker, monkeypatch):
    seen = []

    async def tok(sym):
        return None          # resolve_option_token can't map a token

    async def get_quote(t):
        seen.append(t)
        return {"ltp": 470.0, "high": 480.0, "low": 455.0}

    monkeypatch.setattr(PB.samco3, "resolve_option_token", tok)
    monkeypatch.setattr(PB.samco3, "get_quote", get_quote)
    res = asyncio.run(PB.place_order(symbol="586228_MFO", side="BUY", qty=50,
                                     price=458.13, order_type="LIMIT", opening=True))
    assert seen == ["586228_MFO"] and abs(res["fillPrice"] - 470.0) < 3
