"""Spread entry and spread marks use ONE price source (2026-11-19).

On 19-Nov the chain (aryad, feed unreachable) froze at a credit of 347.20 while
the legs traded ~80; marks use per-leg get_quote, so every entry "made" the gap
five minutes later — +₹10.7 lakh of fake P&L in a day.
"""
from __future__ import annotations

import asyncio
import pytest

from app.services import samco3, spread_broker as SB


class _DB:
    def __init__(self):
        self.inserts = []

    async def execute(self, sql, params):
        if "INSERT INTO spread_positions" in sql:
            self.inserts.append(params)

    async def query_one(self, sql, params):
        return {"m": 0}


@pytest.fixture
def broker(monkeypatch):
    db = _DB()
    monkeypatch.setattr(SB, "db", db)

    async def _noop(*_a, **_k):
        return None

    async def _uid(_u):
        return 15

    async def _corpus(_u):
        return {"current_corpus": 10_000_000}

    monkeypatch.setattr(SB, "_ensure_schema", _noop)
    monkeypatch.setattr(SB.users_data, "ensure_user", _uid)
    monkeypatch.setattr(SB.corpus_data, "get_corpus", _corpus)
    return db


def _bull_put(credit=347.20, lot=30, width=1000.0):
    return {"type": "bull_put", "side": "PE", "underlying": "BANKNIFTY",
            "expiry": "23NOV2026", "short_sym": "62442_NFO", "long_sym": "62336_NFO",
            "credit": credit, "width": width, "lot": lot,
            "max_loss": round((width - credit) * lot), "max_profit": round(credit * lot),
            "breakeven": 61652.8}


def _quotes(monkeypatch, prices):
    async def q(sym):
        return {"ltp": prices[sym]}
    monkeypatch.setattr(samco3, "get_quote", q)


def test_entry_credit_is_the_live_leg_value_not_the_chain(broker, monkeypatch):
    _quotes(monkeypatch, {"62442_NFO": 300.0, "62336_NFO": 100.0})  # live credit 200
    res = asyncio.run(SB.open_spread("AB10002", _bull_put(credit=347.20), lots=1))
    assert res["ok"], res
    row = broker.inserts[0]
    assert row["cr"] == 200.0          # stored credit = what the marks will see
    assert row["cv"] == 200.0
    assert row["ls"] == 30
    assert row["ml"] == (1000 - 200) * 30
    assert row["mp"] == 200 * 30


def test_immediate_mark_after_entry_is_flat(broker, monkeypatch):
    """The bug's signature: a profit with no market move. Now zero."""
    _quotes(monkeypatch, {"62442_NFO": 300.0, "62336_NFO": 100.0})
    asyncio.run(SB.open_spread("AB10002", _bull_put(), lots=1))
    row = broker.inserts[0]
    val = asyncio.run(SB._spread_value([{"sym": "62442_NFO", "action": "SELL"},
                                        {"sym": "62336_NFO", "action": "BUY"}]))
    assert (row["cr"] - val) * row["ls"] == 0


def test_unpriceable_leg_refuses(broker, monkeypatch):
    _quotes(monkeypatch, {"62442_NFO": 300.0, "62336_NFO": 0.0})
    res = asyncio.run(SB.open_spread("AB10002", _bull_put(), lots=1))
    assert not res["ok"] and not broker.inserts


def test_live_credit_failing_ror_refuses(broker, monkeypatch):
    _quotes(monkeypatch, {"62442_NFO": 72.35, "62336_NFO": 19.85})  # 52.5 on 1000 wide
    res = asyncio.run(SB.open_spread("AB10002", _bull_put(), lots=1))
    assert not res["ok"] and not broker.inserts
