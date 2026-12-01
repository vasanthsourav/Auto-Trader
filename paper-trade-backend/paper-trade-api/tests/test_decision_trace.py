"""Why it traded / why it didn't: the day's decisions, explained."""
from __future__ import annotations

import json

from app.services import decision_trace as D

SHADOW = [
    {"option_sym": "NIFTY08DEC2626000CE", "underlying": "NIFTY", "side": "CE", "conviction": 62,
     "regime": "MIXED", "nifty_chg": -0.6, "taken": 1, "gate": None, "status": "resolved",
     "pnl_pct": 12, "win": 1, "time": "09:31", "news_sources": 3},
    {"option_sym": "LODHA26DEC1200CE", "underlying": "LODHA", "side": "CE", "conviction": 60,
     "taken": 1, "gate": None, "status": "resolved", "pnl_pct": 10, "win": 1, "time": "09:42"},
    {"option_sym": "TCS26DEC3500CE", "underlying": "TCS", "side": "CE", "conviction": 55,
     "taken": 0, "gate": "ce_on_flat_index", "status": "resolved", "pnl_pct": -30, "win": 0, "time": "09:40"},
    {"option_sym": "INFY26DEC1500CE", "underlying": "INFY", "side": "CE", "conviction": 57,
     "taken": 0, "gate": "ce_on_flat_index", "status": "resolved", "pnl_pct": -30, "win": 0, "time": "09:41"},
    {"option_sym": "WIPRO26DEC250CE", "underlying": "WIPRO", "side": "CE", "conviction": 58,
     "taken": 0, "gate": "ce_on_flat_index", "status": "resolved", "pnl_pct": 50, "win": 1, "time": "09:42"},
    {"option_sym": "HDFCBANK26DEC900PE", "underlying": "HDFCBANK", "side": "PE", "conviction": 51,
     "taken": 0, "gate": "max_per_underlying", "status": "open", "time": "10:05"},
]
REASONS = {"TCS26DEC3500CE": {"reason_text": "NIFTY +0.40% at entry — a CE bounce needs the index below 0.0%"}}
TRADES = [{"symbol": "NIFTY08DEC2626000CE", "entry_price": 100, "exit_price": 112.5, "pnl": 812.5,
           "exit_reason": "LADDER_LOCK", "generator": "index-intel",
           "meta_json": json.dumps({"drivers": [{"headline": "RBI holds rates, signals cuts"}, "FII buying returns"]})}]


def test_taken_trade_shows_what_happened_and_the_news_behind_it():
    out = D.build(SHADOW, REASONS, TRADES)
    taken = out["items"][0]
    assert taken["decision"] == "taken" and taken["outcome"]["kind"] == "actual"
    assert taken["outcome"]["pnlPct"] == 12.5 and taken["outcome"]["exitReason"] == "LADDER_LOCK"
    assert taken["news"] == ["RBI holds rates, signals cuts", "FII buying returns"]


def test_refused_candidates_show_the_rule_the_reason_and_what_would_have_happened():
    out = D.build(SHADOW, REASONS, TRADES)
    tcs = next(i for i in out["items"] if i["underlying"] == "TCS")
    assert tcs["rule"] == "ce_on_flat_index" and "CE bounce" in tcs["reason"]
    assert tcs["outcome"] == {"kind": "would-have", "pnlPct": -30.0, "win": False, "exitReason": None}
    hdfc = next(i for i in out["items"] if i["underlying"] == "HDFCBANK")
    assert hdfc["outcome"] == {"kind": "pending"}


def test_each_rule_gets_a_verdict_for_the_day():
    out = D.build(SHADOW, REASONS, TRADES)
    rules = {r["rule"]: r for r in out["rules"]}
    flat = rules["ce_on_flat_index"]
    assert flat["refused"] == 3 and flat["resolved"] == 3
    assert flat["wouldHaveWonPct"] == 33.3 and flat["wouldHaveAvgPct"] == -3.33
    assert out["takenBaseline"] == {"resolved": 2, "wouldHaveAvgPct": 11.0}
    assert flat["verdict"] == "blocked weaker trades than it took"      # -3.3% vs +11%
    assert rules["max_per_underlying"]["verdict"] == "too few to judge"
    assert out["counts"] == {"candidates": 6, "taken": 2, "refused": 4}


def test_a_taken_trade_still_open_shows_its_running_result():
    out = D.build(SHADOW, REASONS, TRADES, [{"symbol": "LODHA26DEC1200CE", "entry_price": 40,
                                             "ltp": 44, "unrealised": 600, "generator": "bounce-news"}])
    lodha = next(i for i in out["items"] if i["underlying"] == "LODHA")
    assert lodha["outcome"] == {"kind": "open", "pnl": 600.0, "pnlPct": 10.0, "generator": "bounce-news"}


def test_verdict_is_relative_to_what_was_taken():
    assert D.verdict(10, 50.0, 50.0) == "about the same as what it took"   # a strong day lifts both
    assert D.verdict(10, 40.0, 10.0) == "blocked better trades than it took"
    assert D.verdict(10, 40.0, None) == "no taken trades to compare with"
