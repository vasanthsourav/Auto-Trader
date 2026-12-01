"""Strict no-re-entry rule (2026-07-24): one open position per contract.

A contract that is already open must NEVER be re-entered — no scaling, no
averaging, no duplicate row — in paper OR live. These tests pin the paper
backstop in ``paper_broker.open_position`` and the ``is_contract_open`` helper
that the entry choke points gate on. (The live path is gated in
``live_sleeve.execute.place_live`` against the same-contract broker token.)
"""
from __future__ import annotations

import pytest

from app.services import paper_broker


@pytest.fixture(autouse=True)
def _fixed_env(monkeypatch):
    monkeypatch.setattr(paper_broker, "require_uid", lambda: "u1")

    async def _no_nifty(_tok):
        return {}
    monkeypatch.setattr(paper_broker.samco3, "get_quote", _no_nifty)


def _stub_store(monkeypatch, open_rows: list[dict]):
    """Wire positions_data with a controllable open list; record writes."""
    calls = {"insert": [], "close": []}

    async def _list_open(_uid):
        return list(open_rows)

    async def _insert(_uid, p):
        calls["insert"].append(p)

    async def _close(_uid, pid, ltp, reason):
        calls["close"].append((pid, reason))

    monkeypatch.setattr(paper_broker.positions_data, "list_open", _list_open)
    monkeypatch.setattr(paper_broker.positions_data, "insert_position", _insert)
    monkeypatch.setattr(paper_broker.positions_data, "close_position", _close)
    return calls


async def test_is_contract_open_true_for_held_contract(monkeypatch):
    _stub_store(monkeypatch, [{"symbol": "CRUDEOIL 8900 PE", "qty": 100, "id": "a"}])
    assert await paper_broker.is_contract_open("CRUDEOIL 8900 PE") is True


async def test_is_contract_open_false_for_absent_and_distinct_contracts(monkeypatch):
    # CRUDEOILM (mini) and a different strike are DISTINCT contracts — not blocked.
    _stub_store(monkeypatch, [{"symbol": "CRUDEOIL 8900 PE", "qty": 100, "id": "a"}])
    assert await paper_broker.is_contract_open("CRUDEOILM 8900 PE") is False
    assert await paper_broker.is_contract_open("CRUDEOIL 8850 PE") is False


async def test_open_position_blocks_duplicate_no_scale_no_insert(monkeypatch):
    existing = {"symbol": "CRUDEOIL 8900 PE", "qty": 100, "entry": 693.45,
                "id": "pos-1", "ltp": 700.0, "side": "BUY"}
    calls = _stub_store(monkeypatch, [existing])

    result = await paper_broker.open_position(
        symbol="CRUDEOIL 8900 PE", exchange="MCX", product="NRML",
        side="BUY", qty=100, entry_price=750.0, order_id="ord-2")

    # Returns the existing position UNCHANGED — no averaging, no scale-replace.
    assert result is existing
    assert result["qty"] == 100          # not 200 (would be the old average-in)
    assert result["entry"] == 693.45     # unchanged (no weighted-avg)
    assert calls["insert"] == []         # no duplicate/averaged row written
    assert calls["close"] == []          # no SCALE_REPLACE close


async def test_open_position_inserts_a_new_contract(monkeypatch):
    calls = _stub_store(monkeypatch, [{"symbol": "CRUDEOIL 8900 PE", "qty": 100, "id": "a"}])

    result = await paper_broker.open_position(
        symbol="CRUDEOILM 8900 PE", exchange="MCX", product="NRML",
        side="BUY", qty=50, entry_price=701.24, order_id="ord-9")

    assert result["symbol"] == "CRUDEOILM 8900 PE"
    assert result["status"] == "OPEN"
    assert len(calls["insert"]) == 1     # the new, distinct contract IS opened
    assert calls["insert"][0]["symbol"] == "CRUDEOILM 8900 PE"
