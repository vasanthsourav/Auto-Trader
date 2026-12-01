"""Tests for app.services.pnl — the CANONICAL money-math module.

Every rupee on the platform is summed here and nowhere else, so these
tests pin the aggregation contract: multi-book roll-up, per-day bucketing,
win counting, and rounding. The DB is mocked — we assert the arithmetic,
not the SQL round-trip.
"""
from __future__ import annotations

import pytest

from app.services import pnl


@pytest.fixture(autouse=True)
def _fake_user(monkeypatch):
    """Every pnl fn resolves uid -> internal user_id first."""
    async def _ensure(_uid):
        return 1
    monkeypatch.setattr(pnl.users_data, "ensure_user", _ensure)


@pytest.fixture(autouse=True)
def _no_real_db(monkeypatch):
    """Make an unmocked query FAIL instead of reading the live book.

    The docstring above promises "the DB is mocked", but nothing enforced it.
    When `open_unrealised` was refactored from one SUM per book into per-row
    reads (to apply the mark-sanity clamp), the two tests that patched only
    `query_one` stopped intercepting anything — and instead of failing as
    unmocked, they connected to the REAL MySQL and summed the live trading
    book. One asserted 30.5 and got -2894.2: not a wrong arithmetic contract,
    an assertion against production P&L that changes every time a position
    moves.

    A money-math unit test silently reading live data is worse than a failing
    one. It is unreproducible, it drifts with the market, and its failure says
    nothing about the code. So the default is now an explicit error naming the
    call that escaped.
    """
    async def _blocked(sql, params=None):      # noqa: ANN001
        raise AssertionError(
            "test_pnl hit the REAL database — this suite must mock every read. "
            f"Unmocked SQL: {' '.join(str(sql).split())[:120]}")
    monkeypatch.setattr(pnl.db, "query", _blocked)
    monkeypatch.setattr(pnl.db, "query_one", _blocked)


def _mock_query(monkeypatch, by_table: dict[str, list[dict]]):
    """Route db.query by which table name appears in the SQL."""
    async def _q(sql, params=None):
        for table, rows in by_table.items():
            if table in sql:
                return rows
        return []
    monkeypatch.setattr(pnl.db, "query", _q)


async def test_closed_pnls_rolls_up_every_book(monkeypatch):
    # two paper trades + one closed spread -> one flat list, all books summed
    _mock_query(monkeypatch, {
        "paper_trades": [{"pnl": 100.0}, {"pnl": -40.0}],
        "spread_positions": [{"pnl": 25.5}],
    })
    out = await pnl.closed_pnls("U1")
    assert sorted(out) == [-40.0, 25.5, 100.0]


async def test_closed_pnls_skips_null_pnl(monkeypatch):
    # a still-settling row with NULL pnl must not become 0.0 and skew stats
    _mock_query(monkeypatch, {
        "paper_trades": [{"pnl": 12.0}, {"pnl": None}],
    })
    out = await pnl.closed_pnls("U1")
    assert out == [12.0]


async def test_closed_pnl_by_day_buckets_sums_and_counts_wins(monkeypatch):
    _mock_query(monkeypatch, {
        "paper_trades": [
            {"d": "2026-07-01", "pnl": 100.0},
            {"d": "2026-07-01", "pnl": -30.0},
            {"d": "2026-07-02", "pnl": 50.0},
        ],
    })
    out = await pnl.closed_pnl_by_day("U1")
    by_date = {r["date"]: r for r in out}

    assert by_date["2026-07-01"]["pnl"] == 70.0
    assert by_date["2026-07-01"]["trades"] == 2
    assert by_date["2026-07-01"]["wins"] == 1        # only the +100 wins

    assert by_date["2026-07-02"]["pnl"] == 50.0
    assert by_date["2026-07-02"]["wins"] == 1


async def test_closed_pnl_by_day_counts_losses(monkeypatch):
    # the calendar/heatmap win-rate depends on losses being counted per day
    _mock_query(monkeypatch, {
        "paper_trades": [
            {"d": "2026-07-01", "pnl": 100.0},
            {"d": "2026-07-01", "pnl": -30.0},
            {"d": "2026-07-01", "pnl": -10.0},
        ],
    })
    out = await pnl.closed_pnl_by_day("U1")
    d = out[0]
    assert d["trades"] == 3
    assert d["wins"] == 1
    assert d["losses"] == 2


async def test_closed_pnl_by_day_is_sorted_by_date(monkeypatch):
    _mock_query(monkeypatch, {
        "paper_trades": [
            {"d": "2026-07-03", "pnl": 1.0},
            {"d": "2026-07-01", "pnl": 1.0},
            {"d": "2026-07-02", "pnl": 1.0},
        ],
    })
    out = await pnl.closed_pnl_by_day("U1")
    assert [r["date"] for r in out] == ["2026-07-01", "2026-07-02", "2026-07-03"]


async def test_open_unrealised_sums_open_books(monkeypatch):
    """Both open books roll into the one number every 'unrealised' must show."""
    _mock_query(monkeypatch, {
        "paper_positions": [
            {"symbol": "NIFTY24000CE", "side": "BUY", "qty": 50,
             "entry_price": 100.0, "unrealised": 15.25},
        ],
        "spread_positions": [
            {"spread_key": "NIFTY-IC-1", "unrealised": 10.0, "max_loss": -1000.0},
        ],
    })
    assert await pnl.open_unrealised("U1") == 25.25


async def test_open_unrealised_clamps_an_impossible_mark(monkeypatch):
    """A long option cannot lose more than the premium paid — 50 x Rs 100 =
    Rs 5,000. A -58,641 mark is a broken quote, and trusting one exactly like
    it tripped the day-loss lock on positions that could only lose -Rs 1,432.
    This clamp is WHY the per-row read replaced the plain SUM, so it is the
    part of the contract worth pinning."""
    _mock_query(monkeypatch, {
        "paper_positions": [
            {"symbol": "NIFTY24000CE", "side": "BUY", "qty": 50,
             "entry_price": 100.0, "unrealised": -58641.0},
        ],
    })
    assert await pnl.open_unrealised("U1") == -5000.0


async def test_open_unrealised_does_not_clamp_a_short(monkeypatch):
    """Premium bounds a LONG only. A short leg's loss is open-ended, so the
    floor must stay None or the clamp would quietly cap real losses."""
    _mock_query(monkeypatch, {
        "paper_positions": [
            {"symbol": "NIFTY24000CE", "side": "SELL", "qty": 50,
             "entry_price": 100.0, "unrealised": -58641.0},
        ],
    })
    assert await pnl.open_unrealised("U1") == -58641.0


async def test_day_total_is_realised_plus_unrealised(monkeypatch):
    async def _q1(sql, params=None):
        assert "realised_pnl_today" in sql, f"unexpected query_one: {sql[:80]}"
        return {"realised_pnl_today": 200.0}
    monkeypatch.setattr(pnl.db, "query_one", _q1)
    _mock_query(monkeypatch, {
        "paper_positions": [
            {"symbol": "NIFTY24000CE", "side": "BUY", "qty": 10,
             "entry_price": 50.0, "unrealised": 55.0},
        ],
    })
    # 200 booked + 55 still open — the day locks trip on the SUM, so a test
    # that zeroed the unrealised leg could not have caught it being dropped.
    assert await pnl.day_total("U1") == 255.0
