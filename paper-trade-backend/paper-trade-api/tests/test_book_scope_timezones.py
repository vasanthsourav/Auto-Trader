"""The two books store timestamps in DIFFERENT timezones. Pin it.

`paper_trades` stores UTC; `live_positions` stores IST (`closed_at=NOW()` on an
IST-configured MySQL). Both come back naive, so a caller cannot tell them apart
— and every caller reasonably assumed UTC. On the live book that puts the close
5.5 hours in the FUTURE, so `_check_same_symbol_cooldown` computed "closed -270
min ago" and, since -270 < 30, the cooldown NEVER elapsed: one close locked that
contract out of real trading for the rest of the session. 22 real re-entries
refused in 20 minutes on AB10001, logged as a cooldown working as designed.

book_scope owns the fix because it is the only layer that still knows which
table a value came from.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.services import book_scope

IST = timezone(timedelta(hours=5, minutes=30))


def test_a_live_timestamp_is_read_as_ist():
    naive = datetime(2026, 8, 25, 9, 19, 22)          # what live_positions returns
    got = book_scope._aware(naive, "live")
    assert got.tzinfo is not None
    assert got.utcoffset() == timedelta(hours=5, minutes=30)
    assert got == datetime(2026, 8, 25, 9, 19, 22, tzinfo=IST)


def test_a_paper_timestamp_is_read_as_utc():
    naive = datetime(2026, 8, 25, 4, 50, 31)          # what paper_trades returns
    got = book_scope._aware(naive, "paper")
    assert got.utcoffset() == timedelta(0)


def test_a_live_close_is_never_in_the_future():
    """The actual defect, in the units the cooldown uses.

    A contract closed an hour ago must read as ~60 minutes old on BOTH books.
    Read as UTC, the live one read as -270 and the cooldown never expired.
    """
    now_ist = datetime(2026, 8, 25, 10, 19, 22, tzinfo=IST)
    closed_naive_ist = datetime(2026, 8, 25, 9, 19, 22)        # 60 min earlier, IST
    age_min = (now_ist - book_scope._aware(closed_naive_ist, "live")).total_seconds() / 60
    assert 59 <= age_min <= 61, f"live close read as {age_min:.0f} min old"
    assert age_min > 0, "a past close must never read as being in the future"


def test_an_aware_value_is_left_alone():
    already = datetime(2026, 8, 25, 9, 19, 22, tzinfo=timezone.utc)
    assert book_scope._aware(already, "live") is already
    assert book_scope._aware(None, "live") is None


def test_both_readers_go_through_it():
    """A new query that forgets _aware reintroduces the bug silently."""
    import io

    src = io.open("app/services/book_scope.py", encoding="utf-8").read()
    for fn in ("async def last_close(", "async def recent_closes("):
        i = src.index(fn)
        body = src[i:i + 1400]
        assert "_aware(" in body, f"{fn} returns a naive datetime"
