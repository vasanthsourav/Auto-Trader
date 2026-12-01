"""
Canonical P&L — the ONE place money is added up. (2026-07-03)

Why this module exists
----------------------
"Total P&L" and "Today's P&L" disagreed on the dashboard (U −₹16 vs
U +₹16,843) because unrealised P&L was computed independently in five
places — corpus goal-progress, day-peak lock, day-profit lock, day-loss
lock, and the ninety scoreboard — each with its own idea of which tables
count. When the spread book was added, some aggregators learned about it
and others silently didn't. The same class of bug had already happened
once before (Today's P&L ignoring carried positions).

The permanent fix: every open book is registered HERE, once, and every
consumer asks here. Adding a future book (live positions, a new product
type) means adding one entry to _OPEN_BOOKS — all tiles, locks and
scoreboards pick it up in the same breath, and they can never disagree
again because they no longer have independent definitions.

Definitions (used product-wide):
  open_unrealised(uid)  = Σ unrealised across EVERY open book
  realised_today(uid)   = corpus_accounts.realised_pnl_today
                          (maintained by corpus.apply_realised_pnl, which
                          every book's close path already calls)
  day_total(uid)        = realised_today + open_unrealised
"""

from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("pnl")

# Every table that can hold OPEN exposure. One row per book — this list
# is the single point of extension when a new book is introduced.
_OPEN_BOOKS: list[tuple[str, str]] = [
    # (table, description — for humans reading this file)
    ("paper_positions", "single-leg options / futures / equity paper book"),
    ("spread_positions", "defined-risk credit-spread book"),
]

# Every table that records CLOSED trades. Win-rate / trade-count stats
# must count ALL of these (2026-07-03: the Win Rate tile said "2 of 2"
# while the Closed tab showed 4 — spreads weren't counted anywhere that
# aggregated outcomes). Same rule as _OPEN_BOOKS: extend HERE only.
#   (table, extra WHERE clause or None)
_CLOSED_BOOKS: list[tuple[str, str | None]] = [
    ("paper_trades", None),
    ("spread_positions", "status = 'CLOSED'"),
]

# Book-scoped closed specs (2026-07-15) — live real-money parity. The live sleeve
# is its OWN book (live_positions, keyed on closed_at not exit_time), so it opts
# into the SAME canonical aggregation (track record / performance / curves)
# without polluting paper totals. (table, extra WHERE, time_col).
#   book="paper" (default, unchanged) | "live" | "all"
def _closed_book_specs(book: str = "paper") -> list[tuple[str, str | None, str]]:
    paper = [("paper_trades", None, "exit_time"),
             ("spread_positions", "status = 'CLOSED'", "exit_time")]
    live = [("live_positions", "status = 'CLOSED'", "closed_at")]
    if book == "live":
        return live
    if book == "all":
        return paper + live
    return paper


async def closed_pnls(uid: str, since_utc: str | None = None,
                      book: str = "paper") -> list[float]:
    """P&L of every closed trade in the selected book — the canonical input
    for win-rate / count / expectancy stats. ``since_utc`` filters on the book's
    close-time column. ``book`` = paper (default) | live | all."""
    user_id = await users_data.ensure_user(uid)
    out: list[float] = []
    for table, extra, time_col in _closed_book_specs(book):
        where = f"user_id = :u{' AND ' + extra if extra else ''}"
        if since_utc:
            where += f" AND {time_col} >= :start"
        rows = await db.query(
            f"SELECT pnl FROM {table} WHERE {where}",
            {"u": user_id, **({"start": since_utc} if since_utc else {})})
        out.extend(float(r["pnl"]) for r in rows if r.get("pnl") is not None)
    return out


async def closed_pnl_by_day(uid: str, book: str = "paper") -> list[dict[str, Any]]:
    """Realised P&L bucketed by close DATE (UTC) across the selected book —
    the canonical input for an equity curve and the daily track record. This
    lives here (not in a page service) for the same reason as closed_pnls:
    trades are never counted or summed outside this module, so the curve can
    never drift from the win-rate tile. ``book`` = paper (default) | live | all."""
    user_id = await users_data.ensure_user(uid)
    agg: dict[str, dict[str, Any]] = {}
    for table, extra, time_col in _closed_book_specs(book):
        where = f"user_id = :u{' AND ' + extra if extra else ''} AND {time_col} IS NOT NULL"
        rows = await db.query(
            f"SELECT DATE({time_col}) d, pnl FROM {table} WHERE {where}", {"u": user_id})
        for r in rows:
            if r.get("pnl") is None:
                continue
            d = str(r["d"])
            b = agg.setdefault(d, {"date": d, "pnl": 0.0, "trades": 0,
                                   "wins": 0, "losses": 0})
            p = float(r["pnl"])
            b["pnl"] = round(b["pnl"] + p, 2)
            b["trades"] += 1
            b["wins"] += 1 if p > 0 else 0
            b["losses"] += 1 if p < 0 else 0
    return [agg[d] for d in sorted(agg)]


def _sane_unrealised(u: float, floor: float | None, *, sym: str, uid: str) -> float:
    """Mark-sanity clamp (2026-07-13). A single bad LTP must not produce a
    physically-impossible loss: a long option can lose at most the premium paid,
    a defined-risk spread at most its max_loss. A mark implying MORE loss than
    `floor` is a broken quote (e.g. a mispriced iron-condor leg once showed
    −₹58,641 on positions that could only lose −₹1,432, tripping the day-loss
    lock). Reject it — clamp to the floor and ALARM — rather than trust it. A 1%
    tolerance avoids clamping ordinary rounding noise."""
    if floor is None or floor >= 0:
        return u
    if u < floor * 1.01:
        log.warning("MARK_SANITY_CLAMP", uid=uid, symbol=sym,
                    rawUnrealised=round(u, 2), clampedTo=round(floor, 2),
                    msg="implausible unrealised mark rejected — bad quote suspected")
        return floor
    return u


async def open_unrealised(uid: str) -> float:
    """Unrealised P&L across every open book. THE number every 'unrealised' on
    the platform must show — with a per-position mark-sanity clamp so a broken
    quote can't corrupt day_total / the day locks."""
    user_id = await users_data.ensure_user(uid)
    total = 0.0
    for table, _ in _OPEN_BOOKS:
        if table == "paper_positions":
            for r in await db.query(
                "SELECT symbol, side, qty, entry_price, unrealised FROM paper_positions "
                "WHERE user_id=:u AND status='OPEN'", {"u": user_id}):
                u = float(r["unrealised"] or 0)
                # Only long BUYs are bounded by premium; short/futures are not.
                floor = (-(float(r["entry_price"] or 0) * float(r["qty"] or 0))
                         if (r["side"] or "").upper() == "BUY" else None)
                total += _sane_unrealised(u, floor, sym=str(r["symbol"]), uid=uid)
        elif table == "spread_positions":
            for r in await db.query(
                "SELECT spread_key, unrealised, max_loss FROM spread_positions "
                "WHERE user_id=:u AND status='OPEN'", {"u": user_id}):
                u = float(r["unrealised"] or 0)
                ml = abs(float(r["max_loss"] or 0)) or None
                total += _sane_unrealised(u, (-ml if ml else None),
                                          sym=str(r["spread_key"]), uid=uid)
        else:  # any future book — plain sum (extend the clamp above when added)
            row = await db.query_one(
                f"SELECT COALESCE(SUM(unrealised), 0) s FROM {table} "
                f"WHERE user_id = :u AND status = 'OPEN'", {"u": user_id})
            total += float(row["s"]) if row else 0.0
    return round(total, 2)


async def realised_today(uid: str) -> float:
    """Today's booked P&L. corpus_accounts is the ledger — every book's
    close path funnels through corpus.apply_realised_pnl, so this is
    already book-complete by construction."""
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT realised_pnl_today FROM corpus_accounts WHERE user_id = :u",
        {"u": user_id})
    return round(float(row["realised_pnl_today"]) if row else 0.0, 2)


async def day_total(uid: str) -> float:
    """Combined day P&L — what the day locks trip on and what 'Today's
    P&L' shows. One definition, everywhere."""
    return round(await realised_today(uid) + await open_unrealised(uid), 2)


async def snapshot(uid: str) -> dict[str, Any]:
    """All three in one call for endpoints that want the full picture."""
    r = await realised_today(uid)
    u = await open_unrealised(uid)
    return {"realisedToday": r, "openUnrealised": u,
            "dayTotal": round(r + u, 2)}
