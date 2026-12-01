#!/usr/bin/env python3
"""How often does a near-worthless stock option "rocket" on its expiry day?

THE QUESTION (operator, 2026-10-06): DIXON's call went 0.05 -> 532 on the
September expiry. Can a strategy catch moves like that automatically?

A single 10,000x winner is survivorship: every expiry day thousands of
contracts sit at 0.05-1.00 and almost all of them expire at zero. Whether a
strategy exists depends on the BASE RATE and on what the losers cost, so this
measures both from daily bars:

  universe   stock-option contracts whose PREVIOUS close was <= MAX_PREV
             (a "lottery ticket" going into its last day), expiry day only
  rocket     expiry-day HIGH >= N x previous close
  EV         buy one lot at the expiry-day OPEN, sell at a TARGET multiple if
             the day's high reaches it, otherwise at the CLOSE — minus full
             charges. The target fill is optimistic: a daily bar cannot say
             whether there was size at that price.

Daily bars cannot show WHEN in the day the move came or whether the open was
already after it, so every EV here is an upper bound. Index weeklies are
excluded: they expire weekly with different dynamics and would swamp the count.

Input: the JSON written by the Mongo pull (last two bars per contract, 2025).
"""
from __future__ import annotations

import collections
import json
import os
import re
import statistics as st
import sys

API = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                   "paper-trade-backend", "paper-trade-api"))
sys.path.insert(0, API)
from app.services.gap_fade_shadow import charges  # noqa: E402  one cost model

MAX_PREV = 1.00
INDEX = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX")
SYM = re.compile(r"^([A-Z&-]+?)(\d{2})([A-Z]{3})([\d.]+)(CE|PE)$")


def f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def main(path: str, lot_default: int = 500) -> int:
    rows = json.load(open(path))
    lots = {}
    try:  # real lot sizes from ScripMaster, when available
        import csv
        for r in csv.DictReader(open(os.path.join(API, "..", "..", "ScripMaster.csv"))):
            if r.get("exchange") == "NFO":
                lots.setdefault(r["name"], int(float(r.get("lotSize") or 0) or lot_default))
    except Exception:  # noqa: BLE001
        pass

    tickets = []
    for r in rows:
        m = SYM.match(r["s"])
        if not m or m.group(1) in INDEX or not r.get("prev"):
            continue
        prev_c = f(r["prev"]["c"])
        L = r["last"]
        o, h, c, v = f(L["o"]), f(L["h"]), f(L["c"]), f(L["v"])
        if not (0 < prev_c <= MAX_PREV) or o <= 0 or v <= 0:
            continue
        tickets.append({"und": m.group(1), "sym": r["s"], "day": L["t"][:10],
                        "prev": prev_c, "o": o, "h": h, "c": c,
                        "lot": lots.get(m.group(1), lot_default)})

    n = len(tickets)
    days = collections.Counter(t["day"] for t in tickets)
    exp_days = [d for d, k in days.items() if k >= 50]          # real expiry days only
    tickets = [t for t in tickets if t["day"] in exp_days]
    n = len(tickets)
    print(f"lottery tickets (prev close <= Rs {MAX_PREV:.2f}, traded on expiry day): {n:,}")
    print(f"expiry days: {len(exp_days)}  ({min(exp_days)} .. {max(exp_days)})\n")

    print("HOW OFTEN — expiry-day high vs previous close")
    for mult in (5, 10, 20, 50, 100):
        k = sum(1 for t in tickets if t["h"] >= mult * t["prev"])
        dd = len({t["day"] for t in tickets if t["h"] >= mult * t["prev"]})
        print(f"  >= {mult:>3}x   {k:>6,} contracts  ({k / n * 100:5.2f}%)   "
              f"on {dd}/{len(exp_days)} expiry days")
    closes = sum(1 for t in tickets if t["c"] >= 10 * t["prev"])
    print(f"  CLOSED >= 10x:  {closes:,} ({closes / n * 100:.2f}%) — the rest gave it back or never moved\n")

    print("EV per lot — buy at OPEN, sell at TARGET if hit else at CLOSE, full charges")
    print(f"  {'target':>7} {'net/lot':>9} {'win%':>6} {'total net':>12} {'gross':>11} {'charges':>10}")
    for tgt in (3, 5, 10, 20, None):
        nets, grosses, chg = [], [], 0.0
        for t in tickets:
            exit_px = (tgt * t["o"]) if (tgt and t["h"] >= tgt * t["o"]) else t["c"]
            q = t["lot"]
            g = (exit_px - t["o"]) * q
            ch = charges(t["o"] * q, exit_px * q)
            nets.append(g - ch); grosses.append(g); chg += ch
        label = f"{tgt}x" if tgt else "close"
        print(f"  {label:>7} {st.mean(nets):>+9,.0f} {sum(x > 0 for x in nets) / n * 100:>5.1f}% "
              f"{sum(nets):>+12,.0f} {sum(grosses):>+11,.0f} {chg:>10,.0f}")

    print("\nBIGGEST 10 (expiry-day high / previous close)")
    for t in sorted(tickets, key=lambda t: -t["h"] / t["prev"])[:10]:
        print(f"  {t['day']} {t['sym']:<24} prev {t['prev']:>5.2f}  open {t['o']:>7.2f}  "
              f"high {t['h']:>8.2f}  close {t['c']:>8.2f}   {t['h'] / t['prev']:>7,.0f}x")
    opened_late = sum(1 for t in tickets if t["h"] >= 20 * t["prev"] and t["o"] >= 5 * t["prev"])
    rk = sum(1 for t in tickets if t["h"] >= 20 * t["prev"])
    print(f"\nof {rk} >=20x rockets, {opened_late} had ALREADY opened >=5x — the jump was "
          f"overnight/at the open, not catchable intraday")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
