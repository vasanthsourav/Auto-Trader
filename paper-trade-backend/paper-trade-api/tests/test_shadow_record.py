"""Shadow track record — the honest backtest for agentic strategies (#5).

Agentic strategies (news/momentum/LLM) have no rule-tree to replay over
candles, so `shadow.strategy_record` surfaces the agent's REAL resolved
shadow book instead. DB is mocked (like test_pnl) — we assert the arithmetic:
win-rate, expectancy, taken-vs-shadow split, and the cumulative equity curve.
"""
from __future__ import annotations

import pytest

from app.services import shadow


@pytest.fixture(autouse=True)
def _no_ddl(monkeypatch):
    async def _ensure():
        return None
    monkeypatch.setattr(shadow, "_ensure", _ensure)


def _mock_rows(monkeypatch, rows):
    async def _q(sql, params=None):
        return rows
    monkeypatch.setattr(shadow.db, "query", _q)


async def test_empty_strategy_is_safe(monkeypatch):
    _mock_rows(monkeypatch, [])
    rec = await shadow.strategy_record(999, days=30)
    assert rec["hasData"] is False
    assert rec["resolved"] == 0
    assert "note" in rec


async def test_stats_and_curve_math(monkeypatch):
    # 4 resolved shadows across 2 days: 3 wins, 1 loss → 75% win rate.
    rows = [
        {"day": "2026-07-01", "taken": 1, "win": 1, "pnl_pct": 40.0, "gate": None},
        {"day": "2026-07-01", "taken": 0, "win": 0, "pnl_pct": -20.0, "gate": "llm_judge"},
        {"day": "2026-07-02", "taken": 0, "win": 1, "pnl_pct": 60.0, "gate": "below_threshold"},
        {"day": "2026-07-02", "taken": 0, "win": 1, "pnl_pct": 20.0, "gate": "llm_judge"},
    ]
    _mock_rows(monkeypatch, rows)
    rec = await shadow.strategy_record(2, days=30)

    assert rec["hasData"] is True
    assert rec["resolved"] == 4
    assert rec["wins"] == 3 and rec["losses"] == 1
    assert rec["winRate"] == 75.0
    assert rec["avgWinPct"] == 40.0          # (40+60+20)/3
    assert rec["avgLossPct"] == -20.0
    # expectancy = 0.75*40 + 0.25*(-20) = 25.0
    assert rec["expectancyPct"] == 25.0
    # taken: 1 row, win → 100%; shadow: 3 rows, 2 win → 66.7%
    assert rec["takenWinRate"] == 100.0 and rec["takenN"] == 1
    assert rec["shadowWinRate"] == 66.7 and rec["shadowN"] == 3

    # Equity curve is cumulative sum of pnl_pct by day.
    curve = rec["equityCurve"]
    assert [p["date"] for p in curve] == ["2026-07-01", "2026-07-02"]
    assert curve[0]["dailyPct"] == 20.0          # 40 + (-20)
    assert curve[0]["cumulativePct"] == 20.0
    assert curve[1]["dailyPct"] == 80.0          # 60 + 20
    assert curve[1]["cumulativePct"] == 100.0    # 20 + 80

    # llm_judge refused 2 (one loss, one win) → 50% refused-win-rate.
    gate_map = {g["gate"]: g for g in rec["byGate"]}
    assert gate_map["llm_judge"]["n"] == 2
    assert gate_map["llm_judge"]["refusedWinRate"] == 50.0
