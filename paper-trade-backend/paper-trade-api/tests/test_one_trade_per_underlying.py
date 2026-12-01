"""One trade per underlying per day, all segments (2026-11-19, operator)."""
from __future__ import annotations

import asyncio

from app.services import book_scope as B
from app.services import entry as E


def test_monthly_stock_options_resolve_to_the_stock():
    """The month used to be glued on (ASIANPAINTNOV), so the cap never matched."""
    assert B.resolve_underlying("ASIANPAINTNOV262580PE") == "ASIANPAINT"
    assert B.resolve_underlying("HDFCBANKNOV26810PE") == "HDFCBANK"
    assert B.resolve_underlying("M&MNOV263000CE") == "M&M"
    assert B.resolve_underlying("BAJAJ-AUTONOV269000CE") == "BAJAJ-AUTO"


def test_index_and_mcx_forms_unchanged():
    assert B.resolve_underlying("NIFTY23NOV2625150PE") == "NIFTY"
    assert B.resolve_underlying("NIFTY2681124650PE") == "NIFTY"
    assert B.resolve_underlying("SENSEX19NOV2681900PE") == "SENSEX"


def test_second_trade_on_the_same_underlying_is_refused(monkeypatch):
    monkeypatch.setattr(E, "MAX_TRADES_PER_UNDERLYING", 1)

    async def ensure(_uid):
        return 15

    async def traded(_user_id, und, _book):
        return 1 if und == "ASIANPAINT" else 0
    from app.repositories import users as U
    monkeypatch.setattr(U, "ensure_user", ensure)
    monkeypatch.setattr(B, "traded_today", traded)
    cand = {"symbol": "ASIANPAINT", "optionSymbol": "ASIANPAINTNOV262560PE"}
    assert asyncio.run(E._check_max_per_underlying("AB10002", cand))["ok"] is False
    other = {"symbol": "HDFCAMC", "optionSymbol": "HDFCAMCNOV262640PE"}
    assert asyncio.run(E._check_max_per_underlying("AB10002", other))["ok"] is True


def test_mcx_display_symbol_resolves_to_the_commodity():
    """19-Nov: 'SILVERM 1800 CE' never matched the stored 'SILVERM'."""
    assert E._candidate_underlying({"symbol": "SILVERM 1800 CE", "optionSymbol": "588014_MFO"}) == "SILVERM"
    assert E._candidate_underlying({"symbol": "ASIANPAINT"}) == "ASIANPAINT"
    assert E._candidate_underlying({"symbol": "NIFTY", "optionSymbol": "NIFTY23NOV2625150PE"}) == "NIFTY"
    assert E._candidate_underlying({"optionSymbol": "HDFCBANKNOV26810PE"}) == "HDFCBANK"
