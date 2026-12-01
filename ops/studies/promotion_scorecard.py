"""Promotion scorecard — is a generator good enough for real money? READ-ONLY.

The bar (gap 7 of the 17-Nov diagnosis) is stated here so "when do we go live"
is answered by numbers, not by a good week:

  * at least MIN_SESSIONS trading sessions and MIN_TRADES trades in the window
  * positive expectancy in R AFTER charges (paper pnl is already net)
  * at least 3 of the last 4 ISO weeks positive in R
  * results judged on the paper book with ENGINE exits only — the real book's
    exits are mostly manual (real-book-exits-are-manual), so it cannot vouch
    for a generator.

R = pnl / (qty x per-unit risk): every trade in the same unit, so a few
oversized trades cannot carry or sink a generator (the fixed-risk sizing of
2026-11-17 makes R ~= rupees / 2,000 going forward). Per-unit risk is the
trade's own stored stop when it sits below entry (paper_trades.sl), else 8% of
entry — the stored sl is the stop AT CLOSE, so a ratcheted one (>= entry) says
nothing about the risk taken. Do NOT assume today's package stop for history:
bounce-news carried 8% to its last trade (18-Sep); assuming its newer 5% stop
inflated its R 1.6x (+456R on a book that lost money).
STALE_SQUAREOFF and excluded_from_learning rows are infrastructure, not
strategy, and are excluded.

    cd paper-trade-backend/paper-trade-api
    PYTHONPATH=. .venv/bin/python ../../ops/studies/promotion_scorecard.py [--days 45] [--uid AB10001]

Writes ~/.greenbook/scorecard-<date>.md and prints the same.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

API = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                   "paper-trade-backend", "paper-trade-api"))
sys.path.insert(0, API)

from app.database import client as db  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
MIN_SESSIONS = int(os.getenv("ITB_PROMO_MIN_SESSIONS", "20"))
MIN_TRADES = int(os.getenv("ITB_PROMO_MIN_TRADES", "30"))
WEEKS_NEEDED = 3            # of the last 4
DEFAULT_STOP_PCT = 8.0


def r_multiple(pnl: float, qty: float, entry: float, sl: float | None = None) -> float | None:
    per_unit = (entry - sl) if (sl and 0 < sl < entry) else entry * DEFAULT_STOP_PCT / 100
    risk = qty * per_unit
    return pnl / risk if risk > 0 else None


def verdict(rs: list[tuple[date, float]], today: date) -> dict:
    """rs: (session date, R) per trade. Pure — tested."""
    sessions = sorted({d for d, _ in rs})
    total = sum(r for _, r in rs)
    exp = total / len(rs) if rs else 0.0
    by_week: dict[tuple[int, int], float] = defaultdict(float)
    for d, r in rs:
        y, w, _ = d.isocalendar()
        by_week[(y, w)] += r
    last4 = []
    for k in range(4):
        y, w, _ = (today - timedelta(weeks=k)).isocalendar()
        last4.append(by_week.get((y, w)))
    weeks_pos = sum(1 for v in last4 if v is not None and v > 0)
    peak = dd = run = 0.0
    for _, r in sorted(rs):
        run += r
        peak = max(peak, run)
        dd = min(dd, run - peak)
    checks = {
        f"sessions >= {MIN_SESSIONS}": len(sessions) >= MIN_SESSIONS,
        f"trades >= {MIN_TRADES}": len(rs) >= MIN_TRADES,
        "expectancy > 0R": exp > 0,
        f"{WEEKS_NEEDED}/4 recent weeks positive": weeks_pos >= WEEKS_NEEDED,
    }
    return {"trades": len(rs), "sessions": len(sessions), "win": (100 * sum(1 for _, r in rs if r > 0) / len(rs)) if rs else 0.0,
            "expectancy": exp, "total": total, "weeks_pos": weeks_pos, "max_dd": dd,
            "checks": checks, "pass": all(checks.values())}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=45)
    ap.add_argument("--uid", help="one paper account (default: all, pooled)")
    a = ap.parse_args()
    today = datetime.now(IST).date()
    since = (today - timedelta(days=a.days)).isoformat()
    sql = ("SELECT t.generator, t.qty, t.entry_price, t.pnl, t.sl, "
           "DATE(CONVERT_TZ(t.entry_time,'+00:00','+05:30')) AS d "
           "FROM paper_trades t JOIN users u ON u.id = t.user_id "
           "WHERE t.entry_time >= :s AND t.exit_reason <> 'STALE_SQUAREOFF' "
           "AND COALESCE(t.excluded_from_learning,0)=0 AND t.side='BUY' "
           "AND t.entry_price > 0 AND t.qty > 0 AND t.generator IS NOT NULL")
    params = {"s": since}
    if a.uid:
        sql += " AND u.samco_uid = :u"
        params["u"] = a.uid
    rows = await db.query(sql, params)
    per: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for r in rows:
        rm = r_multiple(float(r["pnl"] or 0), float(r["qty"]), float(r["entry_price"]),
                        float(r["sl"]) if r.get("sl") is not None else None)
        if rm is not None:
            per[r["generator"]].append((r["d"], rm))
    scope = a.uid or "all paper accounts (pooled — the 3 books share signals, so treat as ~1 sample)"
    lines = [f"# Promotion scorecard {today}", "",
             f"Window: last {a.days} days · {scope}", "",
             "| generator | trades | sessions | win% | exp R | total R | wks+ (of 4) | max DD R | verdict |",
             "|---|---|---|---|---|---|---|---|---|"]
    for gen in sorted(per, key=lambda g: -sum(r for _, r in per[g])):
        v = verdict(per[gen], today)
        failed = [k for k, ok in v["checks"].items() if not ok]
        lines.append(f"| {gen} | {v['trades']} | {v['sessions']} | {v['win']:.1f} | {v['expectancy']:+.2f} | "
                     f"{v['total']:+.1f} | {v['weeks_pos']} | {v['max_dd']:.1f} | "
                     f"{'PASS' if v['pass'] else 'FAIL: ' + '; '.join(failed)} |")
    lines += ["", f"Bar: >= {MIN_SESSIONS} sessions, >= {MIN_TRADES} trades, expectancy > 0R after charges, "
              f"{WEEKS_NEEDED} of the last 4 weeks positive. A PASS makes a generator ELIGIBLE "
              "for a small, engine-exits-only live trial — it does not switch anything on."]
    text = "\n".join(lines)
    out = os.path.expanduser(f"~/.greenbook/scorecard-{today}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        f.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
