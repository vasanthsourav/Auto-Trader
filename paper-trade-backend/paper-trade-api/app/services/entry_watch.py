"""Entry watch — alert when a HEALTHY system is not trading. Paper book.

Why (2026-11-17): every existing alarm asks "is the stack up?". None asks "is
it doing anything?". Two silences went unnoticed for weeks:

  * bounce-news, the news-driven core, took ZERO trades from 18-Sep onwards.
    It kept producing 400-960 candidates a day; the gate stack refused every
    one. The backend was healthy the whole time, so nothing fired.
  * The book took no trade at all after 13-Oct (the stack was crash-looping —
    the heartbeat saw that, but only as a desktop notification).

Two checks, both through ops_alert (log + ntfy + desktop):

  check_no_entries  10:30 and 13:30 IST — no paper entry yet today on a day the
                    market traded. Says how many candidates were seen and which
                    gates refused them, so the alert points at the cause.
  check_silent      15:40 IST — a generator that traded in the last 30 days but
                    in none of the book's last SILENT_DAYS trading days.

"Did the market trade today" is read from the exchange, not a calendar: NIFTY's
last-trade time must be today. A holiday therefore stays quiet without a
holiday list to maintain.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import structlog

from app.database import client as db

log = structlog.get_logger("entry-watch")

IST = timezone(timedelta(hours=5, minutes=30))
SILENT_DAYS = int(os.getenv("ITB_ENTRY_WATCH_SILENT_DAYS", "3"))
LOOKBACK_DAYS = int(os.getenv("ITB_ENTRY_WATCH_LOOKBACK_DAYS", "30"))
# Event-driven generators trade only on expiry days; their silence is normal.
EVENT_GENERATORS = frozenset({"expiry-rocket", "cas-settle"})

_IST_DAY = "DATE(CONVERT_TZ({col},'+00:00','+05:30'))"


# ── Pure logic — tested ──────────────────────────────────────────────────────

def parse_ltt(text: str | None) -> datetime | None:
    """Samco lTT, e.g. '07 Oct 2026, 10:14:40 AM' (IST) -> aware datetime."""
    if not text:
        return None
    try:
        return datetime.strptime(text.strip(), "%d %b %Y, %I:%M:%S %p").replace(tzinfo=IST)
    except ValueError:
        return None


def silent_generators(rows: list[tuple[str, str]], book_days: list[str],
                      silent_days: int = SILENT_DAYS,
                      ignore: frozenset[str] = EVENT_GENERATORS) -> dict[str, str]:
    """rows: (generator, day) for every trading day a generator traded in the
    lookback. book_days: the book's trading days, newest first. Returns
    {generator: last day it traded} for those absent from the last
    `silent_days` book days. Needs at least `silent_days` book days to judge."""
    if len(book_days) < silent_days:
        return {}
    recent = set(book_days[:silent_days])
    last: dict[str, str] = {}
    active: set[str] = set()
    for gen, day in rows:
        if not gen or gen in ignore:
            continue
        last[gen] = max(last.get(gen, ""), day)
        if day in recent:
            active.add(gen)
    return {g: d for g, d in sorted(last.items()) if g not in active}


# ── IO ───────────────────────────────────────────────────────────────────────

async def market_traded_today(now: datetime | None = None) -> bool | None:
    """True if NIFTY's last trade is today; None if it cannot be read."""
    from .cas_settlement import _cas_quote
    now = now or datetime.now(IST)
    try:
        q = await _cas_quote("-21")
    except Exception as e:  # noqa: BLE001
        log.warning("entry_watch_quote_failed", err=str(e)[:120])
        return None
    ltt = parse_ltt(q.get("lTT"))
    return None if ltt is None else ltt.date() == now.date()


async def _entries_today(day: str) -> int:
    row = await db.query_one(
        f"""SELECT
              (SELECT COUNT(*) FROM paper_positions WHERE {_IST_DAY.format(col='entry_time')}=:d)
            + (SELECT COUNT(*) FROM paper_trades WHERE {_IST_DAY.format(col='entry_time')}=:d) AS n""",
        {"d": day})
    return int((row or {}).get("n") or 0)


async def _refusals_today(day: str) -> tuple[int, list[tuple[str, int]]]:
    total = await db.query_one("SELECT COUNT(*) AS n FROM shadow_trades WHERE day=:d", {"d": day})
    gates = await db.query(
        "SELECT COALESCE(gate,'(none)') AS g, COUNT(*) AS n FROM shadow_trades WHERE day=:d "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 5", {"d": day})
    return int((total or {}).get("n") or 0), [(r["g"], int(r["n"])) for r in gates]


async def check_no_entries(label: str) -> bool:
    """Page if the book has not entered anything today. Returns True if paged."""
    from . import ops_alert
    now = datetime.now(IST)
    day = now.date().isoformat()
    if await _entries_today(day) > 0:
        return False
    traded = await market_traded_today(now)
    if traded is False:
        log.info("entry_watch_market_closed", day=day)
        return False
    seen, gates = await _refusals_today(day)
    gate_txt = ", ".join(f"{g} {n}" for g, n in gates) or "none"
    if seen == 0:
        msg = (f"No paper entry by {label} IST and NO candidates recorded today — the "
               f"signal pipeline itself may be dead (check /tmp/ptapi.log).")
    else:
        msg = (f"No paper entry by {label} IST. {seen} candidates seen today; top refusals: "
               f"{gate_txt}.")
    if traded is None:
        msg += " (Could not confirm the market traded today.)"
    await ops_alert.alert("no_entries", f"Green Book: no entries by {label}", msg, priority="high")
    return True


async def check_silent() -> dict[str, str]:
    """Page about generators that stopped trading. Returns {generator: last day}."""
    from . import ops_alert
    since = (datetime.now(IST).date() - timedelta(days=LOOKBACK_DAYS)).isoformat()
    day_expr = _IST_DAY.format(col="entry_time")
    rows = await db.query(
        f"SELECT DISTINCT generator, {day_expr} AS d FROM paper_trades "
        f"WHERE {day_expr} >= :s AND generator IS NOT NULL", {"s": since})
    pairs = [(r["generator"], str(r["d"])) for r in rows]
    book_days = sorted({d for _, d in pairs}, reverse=True)
    silent = silent_generators(pairs, book_days)
    if silent:
        lst = "; ".join(f"{g} (last {d})" for g, d in silent.items())
        await ops_alert.alert(
            "generator_silent", "Green Book: generator stopped trading",
            f"No trade in the book's last {SILENT_DAYS} trading days from: {lst}. "
            f"Usually a gate refusing everything — check the shadow gate report.",
            priority="high")
    return silent
