#!/usr/bin/env python3
"""Replay alternative exit geometry against the real intrabar path of trades
we actually held.

WHY THIS EXISTS. Every exit question this book has asked — is an 8% stop better
than 15%, does partial booking help, does the ladder pay — has been answered
either from daily bars (which cannot see the path within a minute) or from the
2022 backtest (real 1-min bars, but a different market and no live generators).
For the trades this system actually took, the intrabar path was never kept, so
"would a 6% stop have survived the dip?" had no answer at all.

`tick_candles` now records 1-minute bars for the contracts the book holds, so
the question is answerable going forward. This script is the thing that asks it.

WHAT IT DOES NOT DO. It does not extrapolate. It replays the trades it has bars
for, prints how many that is out of how many closed, and stops. Coverage began
on 2026-09-29 and cannot be backfilled — a token that was never streamed has no
path, and no amount of interpolation invents one. Treat a small N as a small N:
this book has already been burned by tuning gates on a handful of rows.

  THE TIMESTAMP CONVENTION — the trap that already cost one bug.

  The feed encodes IST WALL-CLOCK as if it were UTC. A bar at 09:15 IST is
  stored as the epoch that reads back as 09:15 UTC. `paper_trades.entry_time`
  is also IST wall-clock. So both sides agree once the bar epoch is read as
  UTC and then relabelled IST — and converting "properly" with a timezone
  library shifts bars by 5h30m, which silently puts every bar outside every
  holding window and reports 0% coverage (or worse, replays the wrong bars).
  `_bar_ist()` below is the single place that conversion happens.

Usage:
    ops/replay_exits.py --days 30
    ops/replay_exits.py --days 30 --sl 6 --target 40 --generator mcx-momentum
    ops/replay_exits.py --days 30 --sweep-sl 4,6,8,10,15
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

API = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "paper-trade-backend", "paper-trade-api"))
sys.path.insert(0, API)
# The DB config resolves its paths relative to the working directory, so running
# this from ops/ or from the repo root would otherwise fall back to a default
# 'root'@'localhost' and fail with access denied.
os.chdir(API)

from app.database.client import query  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))

_SPAN_NOTE = """
WHY --min-span EXISTS, AND WHY IT DEFAULTS HIGH.

A trade's bars frequently stop well before the trade did: the arya feed drops
its connection every few seconds, subscriptions roll at expiry, and a contract
only streams while something subscribes it. Measured 2026-09-29 over 277 MCX
trades, the median bar span covered 64.6% of the holding window and 42% of
trades covered less than half.

That is not a harmless gap — it biases the answer in one direction. A truncated
path gives the simulated stop FEWER minutes in which to be hit, and ends the
trade at a mark from the middle of the hold rather than at the real exit. Both
effects flatter the simulation, and they flatter a TIGHT stop most, because a
tight stop's whole cost is the dips it catches late in a trade.

Run unfiltered on that first sample, every stop width from 4% to 15% "beat"
the real book by 595k-1,067k rupees and tighter was monotonically better. That
is the artefact talking, not the geometry. Requiring the bars to span most of
the hold is what makes the comparison honest; the price is a smaller N, which
is the correct thing to pay.
"""


def _bar_ist(bucket_ms: int) -> datetime:
    """Bar epoch -> the IST wall-clock it actually represents.

    Read as UTC, then RELABELLED as IST without shifting the clock. See the
    module docstring: the feed stores IST wall-clock in a UTC-shaped field, so
    an honest conversion here is the wrong answer."""
    naive = datetime.fromtimestamp(float(bucket_ms) / 1000.0, timezone.utc)
    return naive.replace(tzinfo=IST)


def _trade_ist(t: datetime) -> datetime:
    """paper_trades timestamps are IST wall-clock, stored naive."""
    return t if t.tzinfo else t.replace(tzinfo=IST)


async def _load_trades(days: int, generator: str | None, limit: int):
    """Closed trades whose symbol is already a feed token.

    Only token-shaped symbols (`580781_MFO`, `-21_CE`) can be joined to
    tick_candles without re-resolving, and re-resolution is both the known
    rate-limit bottleneck and impossible for expired contracts. Everything else
    is counted as uncovered rather than guessed at."""
    sql = r"""
        SELECT id, symbol, generator, side, qty, entry_price, exit_price,
               entry_time, exit_time, exit_reason, pnl, peak_ltp
          FROM paper_trades
         WHERE exit_time IS NOT NULL
           AND entry_price > 0
           AND entry_time >= :since
           AND symbol REGEXP '^-?[0-9]+_[A-Z]{2,4}$'
    """
    params: dict = {"since": (datetime.now(IST) - timedelta(days=days)).strftime("%Y-%m-%d")}
    if generator:
        sql += " AND generator = :g"
        params["g"] = generator
    sql += " ORDER BY id DESC LIMIT :lim"
    params["lim"] = limit
    return await query(sql, params)


async def _bars_for(token: str, t0: datetime, t1: datetime):
    """1-minute bars covering a holding window, oldest first."""
    rows = await query(
        "SELECT bucket_ms, o, h, l, c FROM tick_candles "
        "WHERE token = :t ORDER BY bucket_ms", {"t": token})
    out = []
    for r in rows:
        ts = _bar_ist(int(r["bucket_ms"]))
        if t0 <= ts <= t1:
            out.append({"t": ts, "o": float(r["o"]), "h": float(r["h"]),
                        "l": float(r["l"]), "c": float(r["c"])})
    return out


def replay(bars, entry: float, sl_pct: float, target_pct: float,
           trail_activate_pct: float | None, trail_buffer_pct: float | None,
           actual_exit: float | None = None,
           lock_activate_pct: float | None = None,
           lock_frac: float | None = None):
    """Walk the path and return (exit_price, reason, peak_pct).

    Long-only, which is what this book trades: every paper option position is a
    BUY. Within a bar the STOP is checked before the TARGET — if a single
    minute spans both, assume the bad one. That is pessimistic by construction
    and deliberately so: an optimistic replay is how a backtest talks you into
    a stop that does not hold in the real path.

    PROPORTIONAL LOCK (`lock_activate_pct` / `lock_frac`) is the candidate fix
    for the measured defect: protection currently ARMS in the +3-13% band and
    then locks at entry+1%, so 359 trades that reached real profit exited at
    +Rs 101 to +Rs 388. Instead of a fixed floor, keep `lock_frac` of the
    excursion actually achieved — a trade that peaks +8% with frac 0.5 locks
    +4%, one that peaks +4% locks +2%. It ratchets and never lowers a stop.
    """
    stop = entry * (1 - sl_pct / 100.0)
    target = entry * (1 + target_pct / 100.0)
    peak = entry
    trailing = False
    for b in bars:
        peak = max(peak, b["h"])
        if b["l"] <= stop:
            return stop, "SL_HIT", (peak / entry - 1) * 100
        if b["h"] >= target:
            return target, "TARGET_HIT", (peak / entry - 1) * 100
        gain = (peak / entry - 1) * 100
        # Trail: once the peak clears the activation, ratchet the stop up to
        # buffer% below the peak. Never lowers an existing stop.
        if trail_activate_pct is not None and trail_buffer_pct is not None:
            if gain >= trail_activate_pct:
                trailing = True
            if trailing:
                stop = max(stop, peak * (1 - trail_buffer_pct / 100.0))
        if (lock_activate_pct is not None and lock_frac is not None
                and gain >= lock_activate_pct):
            stop = max(stop, entry * (1 + (gain * lock_frac) / 100.0))
    # NEITHER FIRED ⇒ THIS GEOMETRY CHANGED NOTHING, so book the trade's REAL
    # exit and let its delta be exactly zero. Booking `bars[-1].c` instead
    # credited the alternative with a mid-hold mark it never traded on, which
    # is the single biggest way to fake an edge here: most trades never touch a
    # stop or target, so a wrong TIME_EXIT price moves almost every row.
    if actual_exit:
        return actual_exit, "TIME_EXIT", (peak / entry - 1) * 100
    return (bars[-1]["c"] if bars else entry), "TIME_EXIT", (peak / entry - 1) * 100


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--generator")
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--sl", type=float, default=8.0)
    ap.add_argument("--target", type=float, default=50.0)
    ap.add_argument("--trail-activate", type=float, default=None)
    ap.add_argument("--trail-buffer", type=float, default=None)
    ap.add_argument("--sweep-sl", help="comma-separated stop widths to compare")
    ap.add_argument("--lock-activate", type=float, default=None,
                    help="peak %% at which the proportional lock arms")
    ap.add_argument("--lock-frac", type=float, default=None,
                    help="fraction of the achieved excursion to lock (0.5 = half)")
    ap.add_argument("--min-span", type=float, default=0.8,
                    help="minimum fraction of the holding window the bars must "
                         "span (default 0.8). See _SPAN_NOTE.")
    args = ap.parse_args()

    trades = await _load_trades(args.days, args.generator, args.limit)
    if not trades:
        print(f"No closed token-symbol trades in the last {args.days} days.")
        return 0

    # Build the replayable set once; every sweep variant reuses it.
    replayable, no_bars, thin = [], 0, 0
    for t in trades:
        t0 = _trade_ist(t["entry_time"])
        t1 = _trade_ist(t["exit_time"])
        bars = await _bars_for(t["symbol"], t0, t1)
        if len(bars) < 2:
            no_bars += 1
            continue
        hold_min = (t1 - t0).total_seconds() / 60.0
        span_min = (bars[-1]["t"] - bars[0]["t"]).total_seconds() / 60.0
        if hold_min > 0 and (span_min / hold_min) < args.min_span:
            thin += 1
            continue
        replayable.append((t, bars))

    print(f"\nclosed trades scanned : {len(trades)}")
    print(f"no intrabar path      : {no_bars}")
    print(f"path too gappy        : {thin}  (bars span < {args.min_span:.0%} of the hold)")
    print(f"replayable            : {len(replayable)}")
    if not replayable:
        print("\nNothing to replay at this span threshold. tick_candles covers")
        print("HELD contracts from 2026-09-29 onward and cannot be backfilled.")
        print("Lower --min-span to see more trades, but read _SPAN_NOTE first.")
        return 0
    cov = len(replayable) / len(trades) * 100
    print(f"coverage              : {cov:.1f}%  <- every number below is THIS subset only\n")

    widths = ([float(x) for x in args.sweep_sl.split(",")] if args.sweep_sl
              else [args.sl])

    # COMPARE LIKE WITH LIKE. The simulation is gross by construction (a price
    # difference times qty), so it must be measured against the trade's GROSS
    # outcome, not its booked `pnl`. Measured 2026-09-29, booked trails gross by
    # Rs 46 on a 10-lot and Rs 96 on a 100-lot — pure charges. Differencing
    # against booked handed every variant that spread as free edge.
    actual_gross = sum((float(t["exit_price"] or 0) - float(t["entry_price"])) * int(t["qty"] or 0)
                       for t, _ in replayable)
    actual_booked = sum(float(t["pnl"] or 0) for t, _ in replayable)

    # HELPED / HURT IS THE POINT. A variant's net delta can be positive while
    # it wrecks a third of the book, and the 2026-09-23 model that recommended
    # lowering the ladder trigger reported `hurt = 0` on EVERY row — which is
    # how it was caught: a change to exit geometry that never costs a single
    # trade anything is not a finding, it is a bug in the model. An empty hurt
    # column below means distrust the row, not celebrate it.
    print(f"{'stop':>6} {'sim gross':>12} {'vs act':>11} "
          f"{'help':>5} {'hurt':>5} {'+sum':>10} {'-sum':>10} "
          f"{'SL':>4} {'TGT':>4} {'TIME':>5}")
    print("-" * 86)
    for w in widths:
        total = 0.0
        helped = hurt = 0
        h_sum = u_sum = 0.0
        reasons: dict[str, int] = defaultdict(int)
        for t, bars in replayable:
            entry = float(t["entry_price"])
            qty = int(t["qty"] or 0)
            act_px = float(t["exit_price"] or 0) or None
            px, reason, _peak = replay(bars, entry, w, args.target,
                                       args.trail_activate, args.trail_buffer,
                                       actual_exit=act_px,
                                       lock_activate_pct=args.lock_activate,
                                       lock_frac=args.lock_frac)
            sim = (px - entry) * qty
            act = ((act_px - entry) * qty) if act_px else 0.0
            total += sim
            reasons[reason] += 1
            d = sim - act
            if d > 1:
                helped += 1; h_sum += d
            elif d < -1:
                hurt += 1; u_sum += d
        print(f"{w:>5.0f}% {total:>+12,.0f} {total - actual_gross:>+11,.0f} "
              f"{helped:>5} {hurt:>5} {h_sum:>+10,.0f} {u_sum:>+10,.0f} "
              f"{reasons['SL_HIT']:>4} {reasons['TARGET_HIT']:>4} "
              f"{reasons['TIME_EXIT']:>5}")

    print(f"\nactual on the same {len(replayable)} trades: "
          f"gross {actual_gross:>,.0f} | booked {actual_booked:>,.0f} "
          f"(charges {actual_gross - actual_booked:>,.0f})")
    print("\nNOTE: simulated fills are exact at the stop/target price — no")
    print("slippage, and gross of charges on BOTH sides. Real SL_HIT has")
    print("realised worse than its setting, so treat any edge as an UPPER bound;")
    print("a variant that trades MORE also pays more charges than shown.")

    by_gen: dict[str, list] = defaultdict(list)
    for t, _ in replayable:
        by_gen[t["generator"] or "?"].append(float(t["pnl"] or 0))
    if len(by_gen) > 1:
        print("\nreplayable trades by generator:")
        for g, v in sorted(by_gen.items(), key=lambda kv: -len(kv[1])):
            print(f"  {g:<20} n={len(v):<5} actual {sum(v):>+12,.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
