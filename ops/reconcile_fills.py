#!/usr/bin/env python3
"""Reconcile ADOPTED live positions against the broker's real fills.

WHY
---
Positions opened by hand at the broker are pulled into `live_positions` by the
reconciler, but they carry **no `ord_num`** — nothing was placed by us. Without
an order number the fill-price lookup cannot run (`fill_price_lookup_failed`,
thousands of lines a day), so entry and exit prices are taken from the LTP at
the moment we noticed, NOT from the broker's actual fill.

That is why the dashboard's day P&L disagrees with the Samco app. On
2026-08-11, AB10001:

    ours    T1 42.35 -> 47.35 = +Rs 603.00     broker  42.35 -> 46.55 = +Rs 546
    ours    T2 41.80 -> 46.20 = +Rs 525.14     broker  41.25 -> 46.25 = +Rs 650

The error is per-trade and signed randomly, so it does not cancel out.

MATCHING
--------
The order book carries NO symbol and NO timestamp — probed 2026-08-11, the
service rejects `sym`, `tsym`, `dispSym`, `symbol`, `ordTim`, `excTim`,
`ordDtTm`, `tradingSymbol`, and blocks introspection. So matching is on
(tranTyp, tQty, nearest flPrc), consuming each broker order at most once.
Quantities are distinctive enough for this to be unambiguous in practice, and
anything that cannot be matched confidently is REPORTED, never guessed.

Dry-run by default. Pass --apply to write corrected prices and P&L.

    .venv/bin/python ops/reconcile_fills.py            # show what would change
    .venv/bin/python ops/reconcile_fills.py --apply    # write it
"""
from __future__ import annotations

import asyncio
import pathlib
import sys

API = pathlib.Path(__file__).resolve().parent.parent / "paper-trade-backend" / "paper-trade-api"
sys.path.insert(0, str(API))
# The app resolves its config relative to the CWD — run from the API dir or the
# DB credentials fall back to a bare `root` and the connection is refused.
import os
os.chdir(API)

APPLY = "--apply" in sys.argv
TOL = 0.25          # fraction: a candidate fill must be within 25% of our price


async def main() -> int:
    from app.database import client as db
    from app.services import samco3 as _s3, samco_auth

    uids = [r["samco_uid"] for r in await db.query(
        "SELECT DISTINCT u.samco_uid FROM live_positions p JOIN users u ON u.id=p.user_id "
        "WHERE DATE(p.opened_at)=CURDATE() AND p.ord_num IS NULL")]
    if not uids:
        print("no adopted positions today — nothing to reconcile")
        return 0

    total_delta = 0.0
    for uid in uids:
        sid = await samco_auth.get_token_for(uid)
        _s3.set_session(uid, sid, await samco_auth.get_order_token_for(uid))
        ob = await _s3.order_book()
        orders = [o for o in ((ob.get("res") or {}).get("orderBookList") or [])
                  if o.get("ordSts") == "Executed"]
        used: set[str] = set()

        def take(side: str, qty: int, near: float):
            """Nearest executed fill on `side` for `qty`, each order used once."""
            best, bestd = None, None
            for o in orders:
                if o.get("ordNum") in used or o.get("tranTyp") != side:
                    continue
                try:
                    if int(float(o.get("tQty") or 0)) != int(qty):
                        continue
                    px = float(o.get("flPrc") or 0)
                except (TypeError, ValueError):
                    continue
                if px <= 0 or not near:
                    continue
                d = abs(px - near) / near
                if d <= TOL and (bestd is None or d < bestd):
                    best, bestd = o, d
            if best:
                used.add(best["ordNum"])
            return best

        rows = await db.query(
            """SELECT p.id, p.display, p.qty, p.entry_price ep, p.exit_price xp,
                      p.pnl, p.status
               FROM live_positions p JOIN users u ON u.id=p.user_id
               WHERE u.samco_uid=:u AND DATE(p.opened_at)=CURDATE()
                 AND p.ord_num IS NULL ORDER BY p.opened_at""", {"u": uid})

        print(f"\n=== {uid}: {len(rows)} adopted position(s), "
              f"{len(orders)} executed broker orders ===")
        for r in rows:
            qty = int(r["qty"] or 0)
            ours_e = float(r["ep"] or 0)
            ours_x = float(r["xp"] or 0) if r["xp"] is not None else None
            b_in = take("BUY", qty, ours_e)
            b_out = take("SELL", qty, ours_x) if ours_x else None
            real_e = float(b_in["flPrc"]) if b_in else None
            real_x = float(b_out["flPrc"]) if b_out else None

            if real_e is None and real_x is None:
                print(f"  {r['display']:<26} NO MATCH — left untouched")
                continue

            new_e = real_e if real_e is not None else ours_e
            new_x = real_x if real_x is not None else ours_x
            old_pnl = float(r["pnl"] or 0)
            new_pnl = ((new_x - new_e) * qty) if (new_x and new_e) else old_pnl
            delta = new_pnl - old_pnl
            total_delta += delta if r["status"] == "CLOSED" else 0.0

            print(f"  {str(r['display'])[:26]:<26} qty={qty}")
            print(f"     entry {ours_e:>8.2f} -> {new_e:>8.2f}"
                  f"    exit {str(ours_x):>8} -> {str(new_x):>8}")
            print(f"     pnl   {old_pnl:>8.2f} -> {new_pnl:>8.2f}   delta {delta:+.2f}"
                  f"   ord_in={b_in and b_in['ordNum']} ord_out={b_out and b_out['ordNum']}")

            if APPLY:
                await db.execute(
                    "UPDATE live_positions SET entry_price=:e, exit_price=:x, pnl=:p, "
                    "ord_num=COALESCE(ord_num,:o) WHERE id=:i",
                    {"e": new_e, "x": new_x, "p": new_pnl,
                     "o": (b_in or {}).get("ordNum"), "i": r["id"]})

    print(f"\n  net P&L correction on CLOSED rows: Rs {total_delta:+,.2f}")
    print("  DRY RUN — nothing written. Re-run with --apply to write."
          if not APPLY else "  APPLIED.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
