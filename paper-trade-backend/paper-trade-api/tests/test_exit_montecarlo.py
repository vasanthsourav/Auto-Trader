"""Exit stress test: block bootstrap through the real exit code."""
from __future__ import annotations

import json
import random
from pathlib import Path

from app.services import exit_montecarlo as MC
from tests.test_golden_exit_replay import pinned  # noqa: F401  (same pinned exit settings)

PATHS = list(json.loads((Path(__file__).parent / "fixtures" / "exit_paths.json").read_text())["paths"].values())


def test_ratios_rebuild_the_path():
    p = [{"o": 100, "h": 102, "l": 99, "c": 101}, {"o": 101, "h": 105, "l": 100, "c": 104}]
    r = MC.to_ratios(p)
    assert r[0] == (1.0, 1.02, 0.99, 1.01) and round(r[1][3] * 101, 6) == 104


def test_synthetic_paths_start_at_entry_and_are_reproducible():
    pool = [MC.to_ratios(p) for p in PATHS]
    a = MC.synthetic_path(pool, 120, random.Random(7))
    b = MC.synthetic_path(pool, 120, random.Random(7))
    assert a == b and len(a) == 120 and a[0]["o"] == 100.0
    assert all(x["l"] <= min(x["o"], x["c"]) and x["h"] >= max(x["o"], x["c"]) for x in a)


def test_blocks_keep_momentum():
    up = [[{"o": 100 + i, "h": 100.5 + i, "l": 99.8 + i, "c": 101 + i} for i in range(60)] for _ in range(6)]
    pool = [MC.to_ratios(p) for p in up]
    path = MC.synthetic_path(pool, 60, random.Random(1), block=10)
    assert all(path[i + 1]["c"] > path[i]["c"] for i in range(59))


def test_verdict_weighs_payoff_not_just_win_rate():
    assert MC.verdict(40.0, 33.3) == "Leans favourable"         # 2:1 payoff at 40 % winners
    assert MC.verdict(55.0, 66.7) == "Leans unfavourable"       # many small wins, big losses
    assert MC.verdict(50.0, 52.0) == "Close to break-even"
    s = MC.summarise([{"reason": "LADDER_LOCK", "pnlPct": 10.0, "minute": 20},
                      {"reason": "SL_HIT", "pnlPct": -5.0, "minute": 3},
                      {"reason": "SL_HIT", "pnlPct": -5.0, "minute": 4}], stop_pct=5.0)
    assert s["avgR"] == 0.0 and s["winRatePct"] == 33.3 and s["breakevenWinRatePct"] == 33.3


def test_run_is_deterministic_and_has_a_real_history(pinned):  # noqa: F811
    a = MC.run(PATHS, generator="index-intel", replays=200, seed=19)
    b = MC.run(PATHS, generator="index-intel", replays=200, seed=19)
    assert a == b and a["simulated"]["paths"] == 200 and a["history"]["paths"] == 5
    assert a["stopPct"] == 8.0
