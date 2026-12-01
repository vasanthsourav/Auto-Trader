"""Exit stress test: how an exit configuration behaves over thousands of
realistic price paths, through the REAL exit code (exit_replay → monitor).

Why: an exit change (stop width, ladder, proportional lock) used to need weeks
of paper A/B before anyone knew whether it helped. This answers the question in
seconds — as a simulation from recorded paths, never a prediction.

How:
  * Pool: recorded 1-minute option paths, each normalised to entry = 100 and
    turned into per-bar ratios to the previous close (open, high, low, close).
  * One synthetic path: built from BLOCKS of consecutive bars (default 10
    minutes) drawn from random source paths at a similar minutes-since-entry.
    Blocks keep short-term momentum; drawing single bars independently would
    destroy trend persistence and unfairly penalise trend-riding exits.
  * Each path runs through exit_replay.replay (the monitor's own decision code).
  * History: the same configuration on every real path in the pool — what
    actually happened, not a simulation.
  * Verdict: the win rate against the break-even win rate implied by the
    average win and average loss (a 2:1 payoff needs only 33 % winners), so a
    low-win-rate, high-payoff exit is not mislabelled as a loser.

Deterministic: same pool, same settings, same seed → same numbers.
"""
from __future__ import annotations

import random
from collections import Counter
from typing import Any

from . import exit_replay

Bar = dict[str, float]


def to_ratios(path: list[Bar]) -> list[tuple[float, float, float, float]]:
    """Per-bar (o, h, l, c) as ratios to the previous bar's close (bar 0: to its open)."""
    out = []
    prev = float(path[0]["o"])
    for b in path:
        if prev <= 0:
            break
        out.append((b["o"] / prev, b["h"] / prev, b["l"] / prev, b["c"] / prev))
        prev = float(b["c"])
    return out


def synthetic_path(pool: list[list[tuple[float, float, float, float]]], n_bars: int,
                   rng: random.Random, block: int = 10, jitter: int = 2) -> list[Bar]:
    """One path of n_bars, entry 100, stitched from blocks of real bars."""
    bars: list[Bar] = []
    price = 100.0
    m = 0
    while m < n_bars:
        for _ in range(50):                      # find a source long enough at this offset
            src = pool[rng.randrange(len(pool))]
            start = max(0, min(len(src) - 1, m + rng.randint(-jitter, jitter)))
            if start < len(src):
                break
        take = src[start:start + block]
        if not take:
            take = src[-block:]
        for (o, h, l, c) in take:
            if m >= n_bars:
                break
            bo, bh, bl, bc = price * o, price * h, price * l, price * c
            if m == 0:
                bo = 100.0                       # every path starts at the entry
            bars.append({"m": m, "o": round(bo, 4), "h": round(max(bh, bo, bc), 4),
                         "l": round(min(bl, bo, bc), 4), "c": round(bc, 4)})
            price = bc
            m += 1
    return bars


def _r(result: dict[str, Any], stop_pct: float) -> float:
    return (result["pnlPct"] / stop_pct) if stop_pct else 0.0


def summarise(results: list[dict[str, Any]], stop_pct: float) -> dict[str, Any]:
    n = len(results)
    rs = [_r(r, stop_pct) for r in results]
    wins = [x for x in rs if x > 0]
    losses = [-x for x in rs if x < 0]
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    win_rate = 100.0 * len(wins) / n if n else 0.0
    breakeven = 100.0 * avg_loss / (avg_win + avg_loss) if (avg_win + avg_loss) else None
    return {
        "paths": n,
        "exits": dict(Counter(r["reason"] for r in results).most_common()),
        "avgR": round(sum(rs) / n, 3) if n else None,
        "winRatePct": round(win_rate, 1),
        "breakevenWinRatePct": None if breakeven is None else round(breakeven, 1),
        "avgWinR": round(avg_win, 3), "avgLossR": round(avg_loss, 3),
        "medianHoldMin": sorted(r["minute"] for r in results)[n // 2] if n else None,
        "verdict": verdict(win_rate, breakeven),
    }


def verdict(win_rate: float, breakeven: float | None) -> str:
    if breakeven is None:
        return "no winners or no losers — cannot judge"
    gap = win_rate - breakeven
    if abs(gap) < 5:
        return "Close to break-even"
    if gap >= 15:
        return "Strongly favourable"
    if gap > 0:
        return "Leans favourable"
    if gap <= -15:
        return "Strongly unfavourable"
    return "Leans unfavourable"


def run(pool_paths: list[list[Bar]], *, generator: str, replays: int = 2000,
        seed: int = 19, block: int = 10, horizon: int = 150) -> dict[str, Any]:
    """Stress-test the current exit settings for `generator` on `pool_paths`."""
    pool = [r for r in (to_ratios(p) for p in pool_paths) if len(r) >= 20]
    if len(pool) < 5:
        raise ValueError(f"need at least 5 recorded paths of 20+ bars, got {len(pool)}")
    stop_pct = exit_replay.exit_config(generator)["slPct"] * 100
    rng = random.Random(seed)
    sims = [exit_replay.replay(synthetic_path(pool, horizon, rng, block), generator=generator)
            for _ in range(replays)]
    hist = [exit_replay.replay([dict(b, m=i) for i, b in enumerate(p[:horizon])], generator=generator)
            for p in pool_paths if len(p) >= 20]
    return {"generator": generator, "seed": seed, "block": block, "horizon": horizon,
            "stopPct": round(stop_pct, 2),
            "simulated": summarise(sims, stop_pct), "history": summarise(hist, stop_pct)}
