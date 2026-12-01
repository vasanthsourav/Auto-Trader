"""Paper has no limits (2026-08-13): the consecutive-loss and weekly halts are
off by default (2026-11-17) but still computed."""
from __future__ import annotations

import asyncio

from app.services import halts as H


def test_consecutive_losses_do_not_halt_paper_by_default(monkeypatch):
    async def corpus(_uid):
        return {"consecutive_losses": 9, "current_corpus": 1_000_000}
    monkeypatch.setattr(H.corpus_data, "get_corpus", corpus)
    monkeypatch.setattr(H, "CONSEC_LOSS_HALT_ENABLED", False)
    r = asyncio.run(H.check_consecutive_loss_halt("AB10002"))
    assert r["halted"] is False and r["losses"] == 9, "still reported, not enforced"
    monkeypatch.setattr(H, "CONSEC_LOSS_HALT_ENABLED", True)
    assert asyncio.run(H.check_consecutive_loss_halt("AB10002"))["halted"] is True


def test_weekly_circuit_reports_without_tripping(monkeypatch):
    async def corpus(_uid):
        return {"current_corpus": 1_000_000}

    async def week(_uid, _days):
        return -500_000.0
    monkeypatch.setattr(H.corpus_data, "get_corpus", corpus)
    monkeypatch.setattr(H, "_rolling_realised_pnl", week)
    monkeypatch.setattr(H, "WEEKLY_LOSS_CIRCUIT_ENABLED", False)
    r = asyncio.run(H.check_weekly_loss_circuit("AB10001"))
    assert r["tripped"] is False and r["pnl_7d"] == -500_000.0
