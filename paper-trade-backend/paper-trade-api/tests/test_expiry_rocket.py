"""Expiry-day rocket strategy (2026-10-06) — the rules that must hold.

Operator's sizing: Rs 1,000 per trade in WHOLE LOTS, max 5 trades a day, enter
at 3x yesterday's close, sell everything at 2x, flat by 15:10, paper only.
"""
from __future__ import annotations

import inspect
from datetime import datetime

from app.services import expiry_rocket as R
from app.services import monitor as M


def _c(**kw):
    base = {"symbol": "51340_NFO", "trading_sym": "NIFTY06OCT2622700CE",
            "underlying": "NIFTY", "side": "CE", "strike": 22700.0,
            "ltp": 9.0, "prev_close": 3.0, "lot": 65, "mult": 3.0,
            "spot_dist_pct": 0.4}
    base.update(kw)
    return base


# ── Sizing: lots, not units ──────────────────────────────────────────────────

def test_rs50_option_is_not_twenty_lots():
    """The operator's example. Rs 1,000 at Rs 50 is 20 SHARES; one NIFTY lot is
    65 shares = Rs 3,250, so zero lots fit and the trade must be refused."""
    assert R.lots_for(50.0, 65, 1000) == 0
    assert R.evaluate(_c(ltp=50.0, prev_close=10.0)) == "lot_over_budget"


def test_budget_caps_premium_by_lot():
    assert R.lots_for(15.38, 65, 1000) == 1          # NIFTY cap ≈ Rs 15.38
    assert R.lots_for(15.40, 65, 1000) == 0
    assert R.lots_for(50.0, 20, 1000) == 1           # SENSEX lot 20 → Rs 50
    assert R.lots_for(2.0, 65, 1000) == 7            # cheap enough for several lots


# ── Trigger ──────────────────────────────────────────────────────────────────

def test_trigger_needs_the_multiple():
    assert R.evaluate(_c(ltp=8.9, prev_close=3.0)) == "below_trigger"
    assert R.evaluate(_c(ltp=9.0, prev_close=3.0)) is None


def test_one_tick_is_not_a_rocket():
    """0.05 → 0.15 is "3x" and a single tick on no size. The rewrite refuses it
    one step earlier: a 5-paise ticket is below MIN_PREV_CLOSE (10% hold rate)."""
    assert R.evaluate(_c(ltp=0.15, prev_close=0.05)) == "ticket_too_cheap"
    assert R.evaluate(_c(ltp=0.93, prev_close=0.31)) == "below_min_entry"


def test_a_gap_at_the_open_is_not_catchable():
    """119 of 345 historical rockets had already opened >=5x."""
    assert R.evaluate(_c(ltp=9.0, prev_close=3.0, open=9.5)) == "gapped_at_open"
    assert R.evaluate(_c(ltp=9.0, prev_close=3.0, open=3.2)) is None


# ── Selection ────────────────────────────────────────────────────────────────

def test_pick_respects_slots_and_one_per_underlying_side():
    cands = [_c(symbol=f"T{i}", mult=3 + i, spot_dist_pct=0.2) for i in range(6)]
    got = R.pick(cands, slots=5, open_keys=set(), traded_syms=set())
    assert len(got) == 1, "five NIFTY CEs at once would be one bet sized five times"
    mixed = cands + [_c(symbol="P1", side="PE", mult=4)]
    assert len(R.pick(mixed, slots=5, open_keys=set(), traded_syms=set())) == 2


def test_pick_never_retakes_a_contract_or_an_open_side():
    cands = [_c(symbol="A"), _c(symbol="B", side="PE")]
    assert R.pick(cands, slots=5, open_keys={("NIFTY", "CE")}, traded_syms={"B"}) == []


def test_ranking_prefers_near_the_money():
    near = _c(symbol="near", mult=3.5, spot_dist_pct=0.2)
    far = _c(symbol="far", mult=3.6, spot_dist_pct=2.5)
    assert R.score(near) > R.score(far)


def test_daily_cap_is_five():
    import os
    if not os.getenv("ITB_ROCKET_MAX_TRADES_DAY"):
        assert R.MAX_TRADES_DAY == 5


# ── Safety ───────────────────────────────────────────────────────────────────

def test_paper_only_no_live_path():
    """No import of any live path. Checked on code, not prose: the docstring
    legitimately names live_sleeve/trader.py when explaining the 15:30 caveat."""
    import re
    src = inspect.getsource(R)
    assert not re.search(r"^\s*(from|import)\s+\S*live", src, re.M)
    assert "place_live" not in src
    assert "paper_broker.open_position" in src


def test_monitor_never_adopts_rocket_positions():
    """Adoption would apply the profile stop + breakeven/trail/ladder and close
    a rocket on its first wiggle, long before 2x."""
    assert R.GENERATOR in M.SELF_MANAGED_GENERATORS
    src = inspect.getsource(M.auto_register_positions)
    assert "_self_syms" in src and "SELF_MANAGED_GENERATORS" in src


def test_exits_follow_the_settlement_clock():
    """The rewrite replaced the 15:10 hard exit: stock tickets leave by the 15:30
    close, index tickets ride to settlement after it, entries stop by 15:30."""
    assert R._hm(R.STOCK_EXIT) <= R._hm("15:30")
    assert R._hm(R.INDEX_SETTLE) >= R._hm("15:30")
    assert R._hm(R.ENTRY_END) <= R._hm("15:30")


def test_finds_a_real_expiry_in_scripmaster():
    """Discovery reads ScripMaster's expiryDate. Today's file must contain at
    least one weekly index expiry in the coming week, or the strategy would
    silently never run."""
    import os
    import pytest
    from datetime import timedelta
    if not os.path.exists(R._SCRIPMASTER):
        pytest.skip("ScripMaster.csv is downloaded daily, never committed")
    R._contracts_cache.update(day=None, rows=[])
    found = {}
    for k in range(8):
        # Relative to today: a fixed date breaks once ScripMaster rolls past it.
        d = datetime.now(R.IST).replace(hour=11, minute=0) + timedelta(days=k)
        R._contracts_cache.update(day=None, rows=[])
        rows = R.contracts_expiring_today(d)
        if rows:
            found[d.date().isoformat()] = sorted({r["underlying"] for r in rows})[:4]
    R._contracts_cache.update(day=None, rows=[])
    assert found, "no option expiry found in the next 8 days — check ScripMaster"
    any_index = any(u in R.INDEX_SPOT for us in found.values() for u in us)
    assert any_index, f"expiries found but no index weekly: {found}"


# ── Quote budget (monthly expiry: 215 stocks, 35k contracts) ─────────────────

def test_flat_stocks_are_never_chain_scanned():
    contracts = [
        {"underlying": "NIFTY", "spot_token": "-21"},
        {"underlying": "DIXON", "spot_token": "D"},
        {"underlying": "TCS", "spot_token": "T"},
        {"underlying": "KEI", "spot_token": "K"},
    ]
    chg = {"-21": 0.6, "D": 4.5, "T": 0.6, "K": -2.4}
    got = R.select_movers(contracts, chg, stock_min=2.0, index_min=0.5)
    assert "TCS" not in got, "a flat stock cannot be carrying a rocket"
    assert got[0] == "NIFTY", "a moving index goes first"
    assert got[1:] == ["DIXON", "KEI"], "strongest mover first, down moves count"
    flat_index = R.select_movers(contracts, {**chg, "-21": 0.1}, stock_min=2.0, index_min=0.5)
    assert "NIFTY" not in flat_index, "the rewrite gates indices too (0.5%)"


def test_unknown_stock_move_is_skipped_not_assumed():
    got = R.select_movers([{"underlying": "X", "spot_token": "x"}], {}, stock_min=2.0)
    assert got == []


def test_quote_cap_is_set():
    import os
    if not os.getenv("ITB_ROCKET_MAX_OPTION_QUOTES"):
        assert R.MAX_OPTION_QUOTES == 600
    assert "near[:MAX_OPTION_QUOTES]" in inspect.getsource(R.scan)


# ── Strategy card (2026-10-07): the dashboard row is the control surface ─────

def test_sizing_defaults_to_env_without_a_row():
    assert R.sizing(None) == (R.BUDGET_INR, R.TICKET_MAX_INR, R.DAY_RISK_INR)


def test_sizing_reads_the_card():
    """Per-trade and Cap on the card are what the rocket spends — an edit there
    that changed nothing would be a setting that lies."""
    budget, ticket_max, day = R.sizing({"allocation_value": 2500, "total_budget_inr": 8000})
    assert budget == 2500 and day == 8000
    assert ticket_max == 2500 * R.TICKET_MAX_INR / R.BUDGET_INR   # headroom scales with it


def test_zero_cap_on_card_means_zero_not_default():
    assert R.sizing({"allocation_value": 1000, "total_budget_inr": 0})[2] == 0


def test_card_segment_can_never_attract_auto_trader_signals():
    """auto_trader routes by segment; FNO/MCX/EQUITY rows would pull bounce,
    commodity or ORB signals into the rocket's budget."""
    assert R.STRATEGY_SEGMENT not in ("FNO", "MCX", "EQUITY", "EQ")


def test_entries_are_attributed_and_exits_ignore_the_card():
    """strategy_id is what the card's P&L rolls up from. manage() must not read
    the card: OFF stops new tickets, never the exit of an open one."""
    assert "strategy_id=strategy_id" in inspect.getsource(R._enter)
    assert "strategy_for" in inspect.getsource(R.scan)
    src = inspect.getsource(R.manage)
    assert "strategy_for" not in src and "strategies" not in src.split('"""', 2)[2]
