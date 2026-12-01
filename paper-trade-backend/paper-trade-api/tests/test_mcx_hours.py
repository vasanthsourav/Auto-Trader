"""MCX hours (2026-11-17, operator): no new entry after 20:00, flat at 22:35 —
one square-off setting shared by paper and the live sleeve."""
from __future__ import annotations

import importlib
import inspect
from datetime import time

from app.services import eod as EOD
from app.services import scheduler as S


def test_squareoff_defaults_to_2235(monkeypatch):
    monkeypatch.delenv("ITB_MCX_SQUAREOFF", raising=False)
    assert EOD.mcx_squareoff_hm() == (22, 35)
    monkeypatch.setenv("ITB_MCX_SQUAREOFF", "bad")
    assert EOD.mcx_squareoff_hm() == (22, 35), "a typo must not move the square-off"


def test_paper_cron_and_session_table_share_the_setting():
    assert EOD.EXCHANGE_SESSION_CLOSE["MCX"] == EOD.mcx_squareoff_hm()
    src = inspect.getsource(S.start)
    assert "eod.mcx_squareoff_hm()" in src


def test_live_force_close_reads_the_same_setting(monkeypatch):
    monkeypatch.setenv("ITB_MCX_SQUAREOFF", "22:35")
    monkeypatch.setenv("ITB_MCX_ENTRY_CUTOFF", "20:00")
    from app.live_sleeve import market_hours as MH
    MH = importlib.reload(MH)
    assert MH._MCX_SQOFF == time(22, 35)
    assert MH._MCX_ENTRY_CUTOFF == time(20, 0)
    assert MH._MCX_ENTRY_CUTOFF < MH._MCX_SQOFF
