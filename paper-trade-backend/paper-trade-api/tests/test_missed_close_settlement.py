"""A square-off missed by downtime settles at the scheduled minute's price,
not at whatever the market shows when the engine comes back."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

from app.services import eod, paper_broker, samco3


def _bar(hh, mm, close):
    t = int(datetime(2026, 11, 30, hh, mm, tzinfo=timezone.utc).timestamp() * 1000)  # IST wall clock
    return {"t": t, "open": close, "high": close, "low": close, "close": close, "vol": 1}


def test_scheduled_close_times_match_the_crons(monkeypatch):
    monkeypatch.setenv("ITB_MCX_SQUAREOFF", "22:35")
    d = date(2026, 11, 30)
    assert eod.scheduled_close_time("NFO", d) == datetime(2026, 11, 30, 15, 10)
    assert eod.scheduled_close_time("MCX", d) == datetime(2026, 11, 30, 22, 35)


def test_settles_at_the_bar_of_the_missed_minute(monkeypatch):
    seen = {}

    async def fake_candles(sym, *, start_iso, end_iso, resolution="1MIN"):
        seen.update(sym=sym, end=end_iso)
        return [_bar(22, 33, 101.0), _bar(22, 35, 102.5), _bar(22, 36, 140.0)]  # 22:36 is too late
    monkeypatch.setattr(samco3, "candles", fake_candles)
    monkeypatch.setattr(eod, "mcx_squareoff_hm", lambda: (22, 35))
    pos = {"symbol": "586228_MFO", "exchange": "MCX", "ltp": 90.0,
           "entryTime": "2026-11-30T08:41:25"}                        # 14:11 IST
    px, src = asyncio.run(eod.settle_price_for_missed_close(pos))
    assert (px, src) == (102.5, "scheduled_bar")
    assert seen["end"].startswith("2026-11-30T22:35")


def test_falls_back_to_the_last_mark_not_the_morning_price(monkeypatch):
    async def no_bars(*_a, **_k):
        raise RuntimeError("expired contract has no candles")
    monkeypatch.setattr(samco3, "candles", no_bars)
    pos = {"symbol": "NIFTY25NOV2626000CE", "exchange": "NFO", "ltp": 55.0,
           "entryTime": "2026-11-25T04:00:00"}
    assert asyncio.run(eod.settle_price_for_missed_close(pos)) == (55.0, "last_mark")
    assert asyncio.run(eod.settle_price_for_missed_close({**pos, "ltp": 0})) == (None, "live")


def test_a_settled_close_books_exactly_that_price(monkeypatch):
    orders = []

    async def append(uid, o):
        orders.append(o)

    async def must_not_quote(*_a, **_k):
        raise AssertionError("a settlement must not fetch a live quote")

    monkeypatch.setattr(paper_broker, "require_uid", lambda: "U1")
    monkeypatch.setattr(paper_broker.positions_data, "append_order", append)
    monkeypatch.setattr(paper_broker.samco3, "get_quote", must_not_quote)
    res = asyncio.run(paper_broker.place_order(symbol="586228_MFO", side="SELL", qty=50,
                                               price=90.0, settle_price=102.5))
    assert res["fillPrice"] == 102.5 and orders[0]["statusMessage"] == "PAPER_SETTLED"
