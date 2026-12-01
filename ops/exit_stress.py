#!/usr/bin/env python3
"""Stress-test the exit settings on thousands of realistic option paths.

  python3 ops/exit_stress.py --archives ~/.greenbook/expiry-candles-*.json
  python3 ops/exit_stress.py --archives ... --gen bounce-news --env ITB_PROP_LOCK_ACTIVATE_PCT=0
  python3 ops/exit_stress.py --paths tests/fixtures/exit_paths.json

Every --env KEY=VALUE is applied before the engine loads, so two runs with
different values compare two exit configurations on the SAME paths and seed.
A simulation from recorded paths, not a prediction.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

API = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "paper-trade-backend", "paper-trade-api")


def load_archives(patterns: list[str], min_premium: float = 15.0,
                  starts=("09:30", "10:00", "11:00", "12:00", "13:00"), length: int = 150) -> list[list[dict]]:
    """Recorded day files {token: [{t, o, h, l, c}]} → normalised paths (entry = 100)."""
    paths = []
    for pat in patterns:
        for f in sorted(glob.glob(os.path.expanduser(pat))):
            data = json.load(open(f))
            for tok, bars in data.items():
                if tok.startswith("-"):                   # index series, not options
                    continue
                for s in starts:
                    seg = [b for b in bars if b["t"] >= s][:length]
                    if len(seg) < 60 or seg[0]["o"] < min_premium:
                        continue
                    e = seg[0]["o"]
                    paths.append([{"m": i, "o": b["o"] / e * 100, "h": b["h"] / e * 100,
                                   "l": b["l"] / e * 100, "c": b["c"] / e * 100} for i, b in enumerate(seg)])
    return paths


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--archives", nargs="*", default=[])
    ap.add_argument("--paths", help="a JSON file {paths: {name: [bars]}} (e.g. the test fixtures)")
    ap.add_argument("--gen", default="bounce-news,mcx-momentum,index-intel")
    ap.add_argument("--replays", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=19)
    ap.add_argument("--block", type=int, default=10)
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    for kv in a.env:
        k, _, v = kv.partition("=")
        os.environ[k] = v
    sys.path.insert(0, API)
    os.chdir(API)
    from app.services import exit_montecarlo as MC

    pool = load_archives(a.archives) if a.archives else []
    if a.paths:
        pool += list(json.load(open(a.paths))["paths"].values())
    if not pool:
        print("no paths: pass --archives or --paths", file=sys.stderr)
        return 2
    out = [MC.run(pool, generator=g.strip(), replays=a.replays, seed=a.seed, block=a.block)
           for g in a.gen.split(",") if g.strip()]
    if a.json:
        print(json.dumps(out, indent=1))
        return 0
    print(f"{len(pool)} recorded paths · {a.replays} replays · {a.block}-minute blocks · seed {a.seed}"
          + (f" · {' '.join(a.env)}" if a.env else ""))
    for r in out:
        s, h = r["simulated"], r["history"]
        print(f"\n{r['generator']}  (stop {r['stopPct']}%)")
        for label, x in (("simulated", s), ("history  ", h)):
            print(f"  {label} avg R {x['avgR']:+.3f} · win {x['winRatePct']}% vs break-even "
                  f"{x['breakevenWinRatePct']}% · hold {x['medianHoldMin']}m · {x['verdict']}")
        print("  exits:", ", ".join(f"{k} {v}" for k, v in s["exits"].items()))
    print("\nA simulation from recorded paths, not a prediction.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
