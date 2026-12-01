#!/usr/bin/env python3
"""Resolve NIFTY-50 tickers -> ISIN, cached to nifty50_isins.json.

`quote_data.nse_history_day` keys its daily bars by **ISIN**
(`INE002A01018`), not by ticker, and ScripMaster.csv carries no ISIN column.
Samco's symbolSearch does return it on the `eq` leg, so resolve once and cache —
the search endpoint is rate-limited and this never needs re-running.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys

API = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "..", "paper-trade-backend", "paper-trade-api"))
sys.path.insert(0, API)
os.chdir(API)

import structlog  # noqa: E402

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))

from app.services import samco3, samco_auth  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


async def main() -> int:
    names = json.load(open(os.path.join(HERE, "nifty50_names.json")))
    tok = None
    for uid in ("AB10001", "AB10003", "AB10002"):
        tok = await samco_auth.get_token_for(uid)
        if tok:
            samco3.set_session(uid, tok)
            break
    if not tok:
        print("no bound Samco session — cannot resolve")
        return 1

    out: dict[str, str] = {}
    missing: list[str] = []
    for n in names:
        try:
            rows = await samco3.search_symbol(n, segment="Equity")
        except Exception as e:  # noqa: BLE001
            print(f"  {n}: search failed {str(e)[:70]}")
            missing.append(n)
            continue
        isin = ""
        for row in rows or []:
            # Match on `sn` (short name, e.g. "LT") or `tsym` ("LT-EQ") — NOT
            # `sym`, which is the numeric token ("11483_NSE"). Exact match only:
            # a fuzzy match here silently swaps one company's price history for
            # another's, and nothing downstream would catch it.
            if str(row.get("sn", "")).upper() == n.upper() or \
               str(row.get("tsym", "")).upper() in (n.upper(), f"{n.upper()}-EQ"):
                isin = str(row.get("isin") or "")
                if isin:
                    break
        if isin:
            out[n] = isin
        else:
            missing.append(n)
        await asyncio.sleep(0.12)      # stay well under the 10 req/s limiter

    json.dump(out, open(os.path.join(HERE, "nifty50_isins.json"), "w"), indent=1, sort_keys=True)
    print(f"resolved {len(out)}/{len(names)}")
    if missing:
        print("MISSING:", ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
