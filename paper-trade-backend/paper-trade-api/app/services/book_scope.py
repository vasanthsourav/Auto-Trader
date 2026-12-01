"""One book, one set of tables — so a risk rule can answer about REAL money.

WHY THIS EXISTS
---------------
Audited 2026-08-10. The entry gates in `entry.py` were written against the paper
book and query `paper_trades` / `paper_positions` **exclusively**. They were also
never called from the live path at all, so ~15 learned risk rules simply did not
apply to real money.

The trap is that wiring those gates into `execute.place_live` as-is does NOT fix
it — it makes it worse. Run against the real 13:13 NIFTY PE entry taken on
10-Aug, seven of them returned PASS with reasons like *"NIFTY no stop-out
today"* and *"NIFTY has 0 trade(s) so far"*, while the LIVE book had stopped out
of NIFTY twice that morning and held 4 NIFTY trades. A gate that answers
confidently about the wrong book is more dangerous than no gate, because the log
reads as though the check passed.

So the book became a parameter. Every function here takes `book` and reads the
tables that book actually lives in:

    paper -> paper_trades (closed) + paper_positions (open)
    live  -> live_positions (BOTH, discriminated by `status`)

SHAPE MISMATCHES THIS PAPERS OVER
---------------------------------
* Paper splits closed/open across two tables; live keeps both in one.
* Paper's time columns are `entry_time` / `exit_time`; live's are
  `opened_at` / `closed_at`.
* AND THEY ARE IN DIFFERENT TIMEZONES. `paper_trades` stores UTC; `live_positions`
  stores IST (`closed_at=NOW()` against an IST-configured MySQL). Both come back
  from the driver as NAIVE datetimes, so they are indistinguishable to a caller —
  which is exactly how the same-symbol cooldown broke on real money (see
  `_aware` below). Every datetime this module returns is therefore TZ-AWARE.
* Paper stores the contract in `symbol`; live stores a TOKEN in `sym` and the
  readable contract in `display`. Callers match on an underlying prefix
  ("NIFTY%"), which only works against the readable form — hence `_sym_col`.

KNOWN LIMITATION, DELIBERATELY NOT FIXED HERE
---------------------------------------------
`paper_trades.symbol` is itself mixed: 914 rows readable ("NIFTY..."), 517 rows
token-form ("573469_MFO"). A `LIKE 'NATURALGAS%'` prefix match cannot see the
token rows, so on the paper book the anti-whipsaw rule is blind to exactly the
MCX case its own docstring describes. That is a REAL pre-existing bug, but
fixing it changes paper behaviour, and paper is the reference book generating
the learning data. It is reported separately rather than smuggled into this
refactor, which is additive on the live side only.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import re

import structlog

log = structlog.get_logger("book-scope")

IST = ZoneInfo("Asia/Kolkata")

# Prefer the RESOLVED underlying, fall back to the old prefix match. The
# backfill could not resolve 161 rows — expired MCX contracts that ScripMaster
# no longer carries — and these gates only ever look at TODAY, so the fallback
# costs nothing while guaranteeing no row silently stops matching.
_UNDL_MATCH = ("(underlying = :u_sym OR (underlying IS NULL "
               "AND symbol LIKE CONCAT(:u_sym, '%')))")

PAPER = "paper"
LIVE = "live"


def _is_live(book: str | None) -> bool:
    return (book or PAPER).lower() == LIVE


def _aware(dt: datetime | None, book: str | None) -> datetime | None:
    """Attach the timezone the STORING TABLE actually used.

    THE BUG THIS EXISTS TO KILL (2026-08-25). Both books hand back naive
    datetimes, and every caller did the reasonable thing — `if tzinfo is None:
    replace(tzinfo=utc)`. That is right for paper and 5.5 hours wrong for live,
    which puts every live close in the FUTURE. The same-symbol cooldown then
    computed "closed -270 min ago", and -270 < 30, so the cooldown never
    elapsed: on the live book a contract closed once was locked out for the rest
    of the session. It refused 22 real re-entries in 20 minutes on AB10001 and
    read, in the log, exactly like a cooldown working as designed. The
    falling-knife guard shares the arithmetic and over-blocks the same way.

    Fixed HERE rather than at the call sites because this module is the only
    place that knows which table the value came from — a caller holding a naive
    datetime has already lost the information it would need.
    """
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=IST if _is_live(book) else timezone.utc)


def _sym_col(book: str | None) -> str:
    """The column holding the READABLE contract name.

    Live keeps a numeric token in `sym` and the human contract in `display`;
    every caller here prefix-matches an underlying, which only ever matches the
    readable form.
    """
    return "display" if _is_live(book) else "symbol"


async def stopouts_today(user_id: int, underlying: str, book: str) -> int:
    """Count of positions in `underlying` that hit their STOP today."""
    from app.database import client as db
    today = datetime.now(IST).date().isoformat()
    if _is_live(book):
        sql = ("SELECT COUNT(*) AS n FROM live_positions "
               "WHERE user_id = :u AND status = 'CLOSED' AND exit_reason = 'SL_HIT' "
               "AND DATE(closed_at) = :d AND display LIKE CONCAT(:u_sym, '%')")
    else:
        sql = ("SELECT COUNT(*) AS n FROM paper_trades "
               "WHERE user_id = :u AND DATE(exit_time) = :d AND exit_reason = 'SL_HIT' "
               "AND " + _UNDL_MATCH)
    r = await db.query_one(sql, {"u": user_id, "d": today, "u_sym": underlying})
    return int((r or {}).get("n") or 0)


async def traded_today(user_id: int, underlying: str, book: str) -> int:
    """How many times `underlying` has been traded today (closed + still open)."""
    from app.database import client as db
    today = datetime.now(IST).date().isoformat()
    if _is_live(book):
        r = await db.query_one(
            "SELECT COUNT(*) AS n FROM live_positions "
            "WHERE user_id = :u AND display LIKE CONCAT(:u_sym, '%') "
            "AND (DATE(closed_at) = :d OR (status = 'OPEN' AND DATE(opened_at) = :d))",
            {"u": user_id, "d": today, "u_sym": underlying})
        return int((r or {}).get("n") or 0)
    closed = await db.query_one(
        "SELECT COUNT(*) AS n FROM paper_trades "
        "WHERE user_id = :u AND DATE(exit_time) = :d AND " + _UNDL_MATCH,
        {"u": user_id, "d": today, "u_sym": underlying})
    opened = await db.query_one(
        "SELECT COUNT(*) AS n FROM paper_positions "
        "WHERE user_id = :u AND status = 'OPEN' AND " + _UNDL_MATCH,
        {"u": user_id, "u_sym": underlying})
    return int((closed or {}).get("n") or 0) + int((opened or {}).get("n") or 0)


async def open_positions(uid: str, book: str) -> list[dict[str, Any]]:
    """Open positions, normalised to a `symbol` key holding the readable contract.

    Callers test `symbol.endswith("CE"/"PE")`, so the readable form is the only
    one that works — a token like `574052_MFO` ends in neither.
    """
    if _is_live(book):
        from app.live_sleeve import book as live_book
        rows = await live_book.open_live_positions(uid)
        return [{**r, "symbol": r.get("display") or r.get("sym")} for r in (rows or [])]
    from app.repositories import positions as positions_data
    return await positions_data.list_open(uid)


async def side_exits_today(user_id: int, side: str, book: str,
                           limit: int = 3) -> list[str]:
    """Most recent exit reasons today for contracts on `side` (CE/PE)."""
    from app.database import client as db
    col = _sym_col(book)
    if _is_live(book):
        sql = (f"SELECT exit_reason FROM live_positions "
               f"WHERE user_id = :u AND status = 'CLOSED' AND DATE(closed_at) = CURDATE() "
               f"AND {col} LIKE :s ORDER BY closed_at DESC LIMIT {int(limit)}")
    else:
        sql = (f"SELECT exit_reason FROM paper_trades "
               f"WHERE user_id = :u AND DATE(exit_time) = CURDATE() "
               f"AND {col} LIKE :s ORDER BY exit_time DESC LIMIT {int(limit)}")
    rows = await db.query(sql, {"u": user_id, "s": f"%{side}"})
    return [str((r or {}).get("exit_reason") or "") for r in (rows or [])]


async def last_close(user_id: int, symbol: str, book: str) -> datetime | None:
    """When this exact contract was last closed, or None."""
    from app.database import client as db
    if _is_live(book):
        # The caller's symbol may be either form, so match against both.
        r = await db.query_one(
            "SELECT closed_at AS t FROM live_positions "
            "WHERE user_id = :u AND status = 'CLOSED' AND (sym = :s OR display = :s) "
            "AND closed_at IS NOT NULL ORDER BY closed_at DESC LIMIT 1",
            {"u": user_id, "s": symbol})
    else:
        r = await db.query_one(
            "SELECT exit_time AS t FROM paper_trades "
            "WHERE user_id = :u AND symbol = :s AND exit_time IS NOT NULL "
            "ORDER BY exit_time DESC LIMIT 1",
            {"u": user_id, "s": symbol})
    return _aware((r or {}).get("t"), book)


async def recent_closes(user_id: int, symbol: str, book: str,
                        limit: int = 2) -> list[dict[str, Any]]:
    """The last `limit` closes of this contract as {pnl, exit_time}."""
    from app.database import client as db
    if _is_live(book):
        sql = ("SELECT pnl, closed_at AS exit_time FROM live_positions "
               "WHERE user_id = :u AND (sym = :s OR display = :s) AND closed_at IS NOT NULL "
               f"ORDER BY closed_at DESC LIMIT {int(limit)}")
    else:
        sql = ("SELECT pnl, exit_time FROM paper_trades "
               "WHERE user_id = :u AND symbol = :s AND exit_time IS NOT NULL "
               f"ORDER BY exit_time DESC LIMIT {int(limit)}")
    rows = list(await db.query(sql, {"u": user_id, "s": symbol}) or [])
    return [{**r, "exit_time": _aware(r.get("exit_time"), book)} for r in rows]


async def net_delta_exposure(user_id: int, book: str) -> float:
    """Signed rupee exposure of open long options: CE positive, PE negative."""
    from app.database import client as db
    if _is_live(book):
        # live_positions has no `ltp` column — entry_price is the only basis.
        sql = ("SELECT COALESCE(SUM(CASE "
               "  WHEN display LIKE '%CE' THEN entry_price * qty "
               "  WHEN display LIKE '%PE' THEN -entry_price * qty "
               "  ELSE 0 END), 0) AS net "
               "FROM live_positions WHERE user_id = :u AND status = 'OPEN'")
    else:
        sql = ("SELECT COALESCE(SUM(CASE "
               "  WHEN symbol LIKE '%CE' THEN COALESCE(ltp, entry_price) * qty "
               "  WHEN symbol LIKE '%PE' THEN -COALESCE(ltp, entry_price) * qty "
               "  ELSE 0 END), 0) AS net "
               "FROM paper_positions WHERE user_id = :u AND status = 'OPEN'")
    r = await db.query_one(sql, {"u": user_id})
    return float((r or {}).get("net") or 0.0)


def resolve_underlying(symbol: str | None) -> str | None:
    """The underlying behind a stored contract symbol, for BOTH storage forms.

    `paper_trades.symbol` is not one thing. NFO rows hold a readable contract
    ("NIFTY2681124650PE", 870/870 rows); MCX rows hold a numeric TOKEN
    ("573467_MFO", 518/562). Every history gate matches with
    `symbol LIKE 'UNDERLYING%'`, which cannot match a token — so on the paper
    book the anti-whipsaw rule was blind to exactly the MCX case its own
    docstring describes ("shorting NATURALGAS into a bounce, over and over").

    Tokens resolve through ScripMaster (`573467_MFO` -> CRUDEOIL), readable
    symbols by taking the leading alphabetic run.
    """
    s = (symbol or "").strip().upper()
    if not s:
        return None
    if s[0].isdigit():                      # token form: 573467_MFO
        try:
            from app.live_sleeve import execute as _ex
            return ((_ex.contract_meta(s) or {}).get("sn") or "").upper() or None
        except Exception:  # noqa: BLE001 — ScripMaster miss must not break a write
            return None
    # Readable contract with a lettered expiry (2026-11-19). The leading-letters
    # rule below swallowed the month of every MONTHLY stock option —
    # ASIANPAINTNOV262580PE -> "ASIANPAINTNOV" — and cut names with & or -
    # (M&M -> "M", BAJAJ-AUTO -> "BAJAJ"). The per-underlying cap compares this
    # column to the candidate's underlying, never matched, and let AB10002 enter
    # ASIANPAINT 17 times in one morning.
    m = _READABLE_CONTRACT.match(s)
    if m:
        return m.group(1)
    out = []
    for ch in s:                            # readable: NIFTY2681124650PE -> NIFTY
        if ch.isalpha():
            out.append(ch)
        else:
            break
    return "".join(out) or None


_MONTHS = "JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC"
# NAME + (DD MON YY | MON YY) + (strike CE/PE | FUT).  NAME may hold & and -.
_READABLE_CONTRACT = re.compile(
    rf"^([A-Z][A-Z&\-]*?)(?:\d{{2}}(?:{_MONTHS})\d{{2}}|(?:{_MONTHS})\d{{2}})"
    rf"(?:\d+(?:\.\d+)?(?:CE|PE)|FUT)$")
