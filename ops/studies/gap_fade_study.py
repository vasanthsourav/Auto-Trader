#!/usr/bin/env python3
"""Does fading the NIFTY-50 opening gap have an edge?

THE QUESTION. `github.com/arshadakl/intraday-trading-bot` implements a rule the
book does not have: rank NIFTY-50 by pre-open gap, and on a GAP-UP day SHORT the
strongest gappers, on a GAP-DOWN day LONG the weakest. Our ORB strategy trades
the NIFTY future and has no stock-selection logic at all, so the *selection*
idea is the part worth testing. The repo itself ships no evidence: its
backtester computes `exit_price - entry_price` with no brokerage, no STT and no
slippage, and its headline "70% win rate" is a README badge, not a measurement.

WHAT THIS TESTS, AND WHAT IT CANNOT. Samco's historical chart API is down
(`cd:-1 Internal Server Error`, the same outage as 2026-08-05), so there are no
3-minute bars and the repo's entry trigger — a 3-min candle closing outside the
09:15-09:18 range — cannot be simulated. This study therefore answers the prior
question, which is the one that decides whether the rest matters:

    hold the direction from OPEN to CLOSE — is there an edge in the SELECTION?

If fading the gap has no directional edge, no entry trigger rescues it. If it
does, the trigger is worth building once the chart API returns.

TWO HONEST WEAKNESSES, STATED UP FRONT:

  * The repo ranks by **pre-open IEP** at ~09:10. We have daily bars, so we rank
    by the **09:15 open** gap. These are not the same, and for a fade they
    differ in the direction that matters: pre-open extremes revert more than
    09:15 extremes. A null result here therefore does NOT kill the repo's rule —
    only this weaker approximation of it.
  * Open-to-close holding is an UPPER BOUND on the direction, not a tradeable
    result. There is no stop, so it silently tolerates drawdowns a real account
    could not; and no target, so it never books early. Read it as "was the
    direction right", nothing more.

THE CONTROL MATTERS MORE THAN THE HEADLINE. A random 4-stock pick from the same
50 on the same days, traded the same direction, is run alongside. If gap-rank
does not beat random, the selection rule has no edge even if the direction does
— the edge would just be "short stocks on gap-up days".

Data: `quote_data.nse_history_day` (daily OHLC by ISIN) + `index_history_day`
(-21 NIFTY, string-typed fields). See the samco-history-mongo notes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import statistics as st
from collections import defaultdict

import pymongo

HERE = os.path.dirname(os.path.abspath(__file__))
MONGO = os.getenv("ITB_HISTORY_MONGO", "mongodb://127.0.0.1:10020/")
NIFTY_TOKEN = "-21"

# The backtest reads Mongo directly and needs nothing else from the API — except
# the charge model, which must be the SAME one the live shadow book applies.
import sys  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(
    HERE, "..", "..", "paper-trade-backend", "paper-trade-api")))

# Charges are modelled because the repo's own backtester does not model them at
# all, and on a 1% target the round trip is a double-digit percentage of the
# move. Being wrong about costs is how a flat strategy looks profitable.
#
# IMPORTED, NOT COPIED (2026-09-29). The live shadow book applies the same
# function, and on an edge this thin — charges are 55% of gross — a private copy
# drifting by a basis point would silently move the verdict. One definition.
from app.services.gap_fade_shadow import charges  # noqa: E402


def _clean(d: dict) -> bool:
    """Reject malformed bars: low must bound the body, high must cap it."""
    try:
        o, h, l, c = float(d["open"]), float(d["high"]), float(d["low"]), float(d["close"])
    except (KeyError, TypeError, ValueError):
        return False
    return o > 0 and l <= min(o, c) and max(o, c) <= h


def load_index(db) -> dict[dt.date, dict]:
    """NIFTY daily bars. Numeric fields are STRINGS in this collection."""
    out = {}
    for d in db["index_history_day"].find({"symbol": NIFTY_TOKEN}):
        if not _clean(d):
            continue
        out[d["time"].date()] = {"open": float(d["open"]), "close": float(d["close"])}
    return out


def load_stocks(db, isins: dict[str, str], since: dt.datetime) -> dict[str, dict[dt.date, dict]]:
    """Per-stock daily bars, keyed by ticker then date.

    Fetched per-ISIN with an equality filter and sorted in Python: these
    collections have no index on symbol/time and a server-side sort hangs.
    """
    out: dict[str, dict[dt.date, dict]] = {}
    col = db["nse_history_day"]
    for name, isin in isins.items():
        rows = {}
        for d in col.find({"symbol": isin, "time": {"$gte": since}}):
            if _clean(d):
                rows[d["time"].date()] = {
                    "open": float(d["open"]), "high": float(d["high"]),
                    "low": float(d["low"]), "close": float(d["close"]),
                }
        out[name] = rows
    return out


def trade_pnl(entry: float, exit_px: float, direction: str, notional: float):
    """(net Rs after charges, gross Rs, qty) for one intraday equity trade."""
    qty = int(notional // entry)
    if qty <= 0:
        return 0.0, 0.0, 0
    if direction == "LONG":
        gross = (exit_px - entry) * qty
        buy_v, sell_v = entry * qty, exit_px * qty
    else:
        gross = (entry - exit_px) * qty
        buy_v, sell_v = exit_px * qty, entry * qty
    return gross - charges(buy_v, sell_v), gross, qty


def summarise(rows: list[float]) -> dict:
    if not rows:
        return {"n": 0}
    wins = [r for r in rows if r > 0]
    losses = [r for r in rows if r < 0]
    aw = st.mean(wins) if wins else 0.0
    al = st.mean(losses) if losses else 0.0
    return {
        "n": len(rows), "net": sum(rows),
        "win_pct": len(wins) / len(rows) * 100,
        "avg_win": aw, "avg_loss": al,
        "rr": (abs(aw / al) if al else 0.0),
        "avg": st.mean(rows),
    }


def line(tag: str, s: dict) -> str:
    if not s.get("n"):
        return f"  {tag:<26} n=0"
    return (f"  {tag:<26} n={s['n']:<5} net={s['net']:>+11,.0f}  "
            f"win={s['win_pct']:>5.1f}%  avgW={s['avg_win']:>+8,.0f}  "
            f"avgL={s['avg_loss']:>+8,.0f}  R:R={s['rr']:>4.2f}  "
            f"avg/trade={s['avg']:>+8,.0f}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--notional", type=float, default=40000.0,
                    help="Rs deployed per trade (default = the Rs 40k account)")
    ap.add_argument("--per-side", type=int, default=4, help="stocks taken per side")
    ap.add_argument("--gap-threshold", type=float, default=0.2,
                    help="index gap %% that classifies GAP_UP / GAP_DOWN")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    random.seed(args.seed)
    isins = json.load(open(os.path.join(HERE, "nifty50_isins.json")))
    db = pymongo.MongoClient(MONGO, serverSelectionTimeoutMS=8000)["quote_data"]

    idx = load_index(db)
    if not idx:
        print("no NIFTY index history — check the Mongo host")
        return 1
    last = max(idx)
    since = dt.datetime.combine(last - dt.timedelta(days=int(args.months * 30.5)),
                                dt.time())
    print(f"history ends {last}; window = last {args.months} months from {since.date()}\n")

    stocks = load_stocks(db, isins, since)
    got = sum(1 for v in stocks.values() if v)
    print(f"stocks with data: {got}/{len(isins)}")

    sessions = sorted(d for d in idx if d >= since.date())
    # Previous session's CLOSE is the gap reference — never a `prev_close`
    # field, whose meaning in this store is unverified.
    prev_of = {}
    all_days = sorted(idx)
    for i, d in enumerate(all_days):
        if i:
            prev_of[d] = all_days[i - 1]

    legs: dict[str, list[float]] = defaultdict(list)
    ctrl: dict[str, list[float]] = defaultdict(list)
    daily_net: list[tuple[dt.date, float]] = []
    gap_days = {"GAP_UP": 0, "GAP_DOWN": 0, "FLAT": 0}
    gross_total = 0.0

    for day in sessions:
        pd_ = prev_of.get(day)
        if not pd_ or pd_ not in idx:
            continue
        gap = (idx[day]["open"] - idx[pd_]["close"]) / idx[pd_]["close"] * 100
        if gap > args.gap_threshold:
            kind = "GAP_UP"
        elif gap < -args.gap_threshold:
            kind = "GAP_DOWN"
        else:
            kind = "FLAT"
        gap_days[kind] += 1

        # Rank the stocks that traded on BOTH days by their own open gap.
        ranked = []
        for name, rows in stocks.items():
            a, b = rows.get(day), rows.get(pd_)
            if not a or not b or b["close"] <= 0:
                continue
            ranked.append((((a["open"] - b["close"]) / b["close"]) * 100, name, a))
        if len(ranked) < args.per_side * 2:
            continue
        ranked.sort(key=lambda x: -x[0])
        top = ranked[:args.per_side]            # biggest gap UP
        bot = ranked[-args.per_side:]           # biggest gap DOWN

        if kind == "GAP_UP":
            picks = [(r, "SHORT") for r in top]
        elif kind == "GAP_DOWN":
            picks = [(r, "LONG") for r in bot]
        else:
            half = max(1, args.per_side // 2)
            picks = [(r, "SHORT") for r in top[:half]] + [(r, "LONG") for r in bot[-half:]]

        day_net = 0.0
        for (_g, _name, bar), side in picks:
            net, gross, qty = trade_pnl(bar["open"], bar["close"],
                                        "LONG" if side == "LONG" else "SHORT",
                                        args.notional)
            if not qty:
                continue
            legs[f"{kind}/{side}"].append(net)
            legs["ALL"].append(net)
            day_net += net
            gross_total += gross
        daily_net.append((day, day_net))

        # CONTROL — same day, same count, same direction, random stocks.
        pool = [r for r in ranked]
        for _ in range(len(picks)):
            _g, _n, bar = random.choice(pool)
            side = picks[0][1]
            net, _gr, qty = trade_pnl(bar["open"], bar["close"], side, args.notional)
            if qty:
                ctrl[f"{kind}/{side}"].append(net)
                ctrl["ALL"].append(net)

    print(f"sessions: {len(daily_net)}  "
          f"(GAP_UP {gap_days['GAP_UP']} · GAP_DOWN {gap_days['GAP_DOWN']} · FLAT {gap_days['FLAT']})")
    print(f"per trade: Rs {args.notional:,.0f} notional, {args.per_side} stocks/side, "
          f"open->close, no stop, no target\n")

    print("GAP-RANKED SELECTION (the repo's rule)")
    for k in sorted(legs):
        if k != "ALL":
            print(line(k, summarise(legs[k])))
    print(line("ALL", summarise(legs["ALL"])))
    a = summarise(legs["ALL"])
    if a.get("n"):
        print(f"  gross before charges: {gross_total:>+,.0f}  "
              f"charges: {gross_total - a['net']:>,.0f}")

    print("\nCONTROL — RANDOM stocks, same days, same direction")
    for k in sorted(ctrl):
        if k != "ALL":
            print(line(k, summarise(ctrl[k])))
    print(line("ALL", summarise(ctrl["ALL"])))

    ca = summarise(ctrl["ALL"])
    if a.get("n") and ca.get("n"):
        edge = a["avg"] - ca["avg"]
        print(f"\nSELECTION EDGE (gap-ranked - random), per trade: Rs {edge:>+,.0f}")
        print("  <= 0 means the ranking adds nothing; any direction edge is just")
        print("  'trade this side on this kind of day', not stock selection.")

    if daily_net:
        eq, run = [], 0.0
        for _d, v in daily_net:
            run += v
            eq.append(run)
        peak, maxdd, dd_at = eq[0], 0.0, daily_net[0][0]
        for (d_, _v), v in zip(daily_net, eq):
            peak = max(peak, v)
            if v - peak < maxdd:
                maxdd, dd_at = v - peak, d_
        wins = sum(1 for _d, v in daily_net if v > 0)
        print(f"\nDAY-LEVEL: {wins}/{len(daily_net)} green ({wins/len(daily_net)*100:.1f}%)  "
              f"final {eq[-1]:>+,.0f}  worst drawdown {maxdd:>+,.0f} (trough {dd_at})")

        # PER YEAR — the view that decides deployability. A strategy whose
        # five-year total is positive but whose most recent year is negative is
        # a decayed edge being averaged back to life by old data.
        per_year: dict[int, list[float]] = defaultdict(list)
        for d_, v in daily_net:
            per_year[d_.year].append(v)
        print("\nPER YEAR (net Rs after charges)")
        for y in sorted(per_year):
            vals = per_year[y]
            g = sum(1 for v in vals if v > 0)
            print(f"  {y}   days={len(vals):>4}  net={sum(vals):>+11,.0f}  "
                  f"green={g/len(vals)*100:>5.1f}%  avg/day={st.mean(vals):>+8,.0f}")

    print("\nREAD THIS AS: an upper bound on holding the direction, on a weaker")
    print("signal than the repo uses (09:15 open gap, not pre-open IEP). It is")
    print("NOT a tradeable P&L: no stop means drawdowns a real account could")
    print("not sit through. The 3-min entry trigger needs Samco's chart API,")
    print("which is currently returning Internal Server Error.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
