"""Live rupee figures must use tradable UNITS, not raw qty (2026-07-30).

On MCX the broker reports `qty` in LOTS, so every rupee figure must multiply by
the ScripMaster lot; on NFO/BFO `qty` is already units. That rule was hand-written
in SIX places and had drifted — some tested `exchange == "MCX"`, others
`in ("MCX","MFO")`, so a position stored as MFO silently skipped the multiplier in
half of them. A seventh copy in the live P&L overlay showed CRUDEOILM (lot 10) at
-Rs 115.40 against a real -Rs 1,154.00.

All seven now call execute.units_for(). These tests exercise THAT function, not a
copy of it, so a regression in the real code fails here.
"""
from __future__ import annotations

import pytest

from app.live_sleeve import execute


def pnl(*, ltp: float, avg: float, qty: int, sym: str, exchange: str) -> float:
    return round((ltp - avg) * execute.units_for(sym, qty, exchange), 2)


# ── the rule ──────────────────────────────────────────────────────────────
def test_nfo_qty_is_already_units(monkeypatch):
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 625)
    assert execute.units_for("73358_NFO", 625, "NFO") == 625


def test_bfo_qty_is_already_units(monkeypatch):
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 20)
    assert execute.units_for("1145203_BFO", 40, "BFO") == 40


def test_mcx_multiplies_by_the_lot(monkeypatch):
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 10)
    assert execute.units_for("573881_MFO", 4, "MCX") == 40


def test_mfo_is_treated_as_mcx(monkeypatch):
    """The drift that made this dangerous: half the old copies tested only
    == "MCX", so an MFO-tagged row skipped the multiplier entirely."""
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 10)
    assert execute.units_for("573881_MFO", 4, "MFO") == 40
    assert execute.units_for("573881_MFO", 4, "mfo") == 40


def test_unknown_lot_falls_back_to_one(monkeypatch):
    """A missing ScripMaster lot must never zero out a position."""
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: None)
    assert execute.units_for("X_MFO", 7, "MCX") == 7


def test_zero_and_none_qty_are_safe(monkeypatch):
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 10)
    assert execute.units_for("X_MFO", 0, "MCX") == 0
    assert execute.units_for("X_MFO", None, "MCX") == 0


def test_missing_exchange_does_not_multiply(monkeypatch):
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 10)
    assert execute.units_for("X", 4, None) == 4
    assert execute.units_for("X", 4, "") == 4


# ── the real position that exposed it ─────────────────────────────────────
def test_the_crudeoilm_position_matches_the_broker(monkeypatch):
    """Broker reported pnl -1154.00 for CRUDEOILM17AUG268100CE."""
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 10)
    assert pnl(ltp=498.05, avg=526.90, qty=4,
               sym="573881_MFO", exchange="MCX") == pytest.approx(-1154.00)


def test_the_bug_value_is_no_longer_produced(monkeypatch):
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 10)
    assert pnl(ltp=498.05, avg=526.90, qty=4,
               sym="573881_MFO", exchange="MCX") != pytest.approx(-115.40)


def test_equity_option_pnl_unaffected(monkeypatch):
    """AXISBANK 625 units at +0.20 -> +Rs 125."""
    monkeypatch.setattr(execute, "real_lot_for_sym", lambda s: 625)
    assert pnl(ltp=20.95, avg=20.75, qty=625,
               sym="73358_NFO", exchange="NFO") == pytest.approx(125.00)
