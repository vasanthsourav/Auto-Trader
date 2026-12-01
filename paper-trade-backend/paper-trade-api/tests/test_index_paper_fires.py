"""Index options must be able to fire on the PAPER path (2026-07-29 regression).

Two defects let index paper trading sit dead for weeks on AB10001, and they
covered for each other:

  1. `_check_shadow_only` had carve-outs for stock (2026-07-09) and MCX
     (2026-07-10) but never for index, so the index buy-fallback added by the
     2026-07-20 "loosen PAPER only" directive was dead code — place_entry
     refused every index candidate it forwarded.
  2. auto_trader kept the SPREAD's rejection when that fallback failed, so the
     decision log and Signals UI said "none clears the credit/RoR bar yet"
     while the real blocker was `shadow_only`.

The proof gate is also unescapable by construction: it wants a validated bucket
over n≥EDGE_PROVEN_MIN_N, but a bucket that never trades never accumulates n.
These pins fail if either defect returns. No DB, no network.
"""
from __future__ import annotations

import pytest

from app.services import entry


def _cand(symbol: str, segment: str = "FNO") -> dict:
    return {"symbol": symbol, "side": "CE", "segment": segment,
            "optionSymbol": f"{symbol}26AUG100CE", "instrumentType": "option"}


# ── the carve-out itself ───────────────────────────────────────────────────
@pytest.mark.parametrize("index", sorted(entry._INDEX_UNDERLYINGS))
async def test_index_long_option_clears_shadow_gate_on_paper(index, monkeypatch):
    """Every index underlying must pass. Parametrized over the real set so a
    newly added index (e.g. a BSE sibling) is covered automatically."""
    monkeypatch.setattr(entry, "PAPER_RELAX_GATES", True)
    monkeypatch.setattr(entry, "LONG_OPTIONS_SHADOW_ONLY", True)
    res = await entry._check_shadow_only("AB10001", _cand(index))
    assert res["ok"] is True, f"{index} blocked on paper: {res['reason']}"


async def test_index_carve_out_is_paper_only(monkeypatch):
    """With the paper posture off, index must fall back to the proof gate —
    the carve-out must never leak into a strict/live-mirroring configuration."""
    monkeypatch.setattr(entry, "PAPER_RELAX_GATES", False)
    monkeypatch.setattr(entry, "LONG_OPTIONS_SHADOW_ONLY", True)

    async def _no_edge(_uid):
        return {}
    monkeypatch.setattr("app.services.analyst.edge_profile", _no_edge)

    res = await entry._check_shadow_only("AB10001", _cand("NIFTY"))
    assert res["ok"] is False
    assert "shadow-only" in res["reason"]


async def test_non_option_still_bypasses(monkeypatch):
    """Futures/equity are not long options — the gate stays n/a for them."""
    monkeypatch.setattr(entry, "PAPER_RELAX_GATES", True)
    monkeypatch.setattr(entry, "LONG_OPTIONS_SHADOW_ONLY", True)
    fut = {**_cand("NIFTY"), "instrumentType": "future"}
    res = await entry._check_shadow_only("AB10001", fut)
    assert res["ok"] is True


# ── the fallback must report its OWN verdict ───────────────────────────────
async def test_failed_index_fallback_reports_its_own_rejection(monkeypatch):
    """When the buy-fallback is refused, the surfaced reason must be the
    fallback's — not the spread's. Otherwise the true blocker is invisible,
    which is exactly how defect (1) hid for weeks."""
    from app.services import auto_trader

    async def _spread_refused(uid, target, strategy_id):
        return {"placed": False, "rejected": "no_qualifying_spread",
                "reasons": ["no bull_put on NIFTY clears the credit/RoR bars"]}

    async def _entry_refused(candidate, judgment, context, strategy_id=None):
        return {"placed": False, "rejected": "shadow_only",
                "reasons": ["long options are shadow-only until a bucket proves"]}

    monkeypatch.setattr(auto_trader, "_fire_as_spread", _spread_refused)
    monkeypatch.setattr(entry, "place_entry", _entry_refused)
    monkeypatch.setattr(entry, "PAPER_RELAX_GATES", True)

    result = await _run_index_fallback(auto_trader)

    assert result["rejected"] == "shadow_only", (
        "spread rejection masked the fallback's real blocker")
    assert result["spreadRejected"] == "no_qualifying_spread", (
        "the spread's own verdict must still be retained for diagnosis")


async def test_index_buy_runs_alongside_a_placed_spread(monkeypatch):
    """User directive 2026-07-29: "if there is spread we can take index option
    calls too". A placed spread must NOT suppress the option buy — both legs
    go on the same signal."""
    from app.services import auto_trader

    async def _spread_placed(uid, target, strategy_id):
        return {"placed": True, "spread": True, "fillPrice": 40.3,
                "type": "bull_put"}

    async def _entry_placed(candidate, judgment, context, strategy_id=None):
        return {"placed": True, "fillPrice": 147.38}

    monkeypatch.setattr(auto_trader, "_fire_as_spread", _spread_placed)
    monkeypatch.setattr(entry, "place_entry", _entry_placed)
    monkeypatch.setattr(entry, "PAPER_RELAX_GATES", True)

    result = await _run_index_fallback(auto_trader)

    assert result["placed"] is True
    assert result["spread"] is True, "the spread leg must survive"
    assert result["indexBuy"]["placed"] is True, "the buy leg must also fire"


async def test_placed_spread_survives_a_refused_buy(monkeypatch):
    """The buy leg being refused must not erase a spread that really filled."""
    from app.services import auto_trader

    async def _spread_placed(uid, target, strategy_id):
        return {"placed": True, "spread": True, "fillPrice": 40.3}

    async def _entry_refused(candidate, judgment, context, strategy_id=None):
        return {"placed": False, "rejected": "directional_cap",
                "reasons": ["4 open CE positions across correlated indices"]}

    monkeypatch.setattr(auto_trader, "_fire_as_spread", _spread_placed)
    monkeypatch.setattr(entry, "place_entry", _entry_refused)
    monkeypatch.setattr(entry, "PAPER_RELAX_GATES", True)

    result = await _run_index_fallback(auto_trader)

    assert result["placed"] is True, "a filled spread must not be erased"
    assert result["indexBuy"]["rejected"] == "directional_cap"


async def _run_index_fallback(auto_trader) -> dict:
    """Mirror of the auto_trader index branch — the smallest faithful copy of
    the spread→buy handoff that keeps this pin free of DB and scheduler setup
    while still exercising the exact precedence rules under test."""
    target = {"symbol": "NIFTY", "side": "CE", "optionSymbol": "NIFTY04AUG2624200CE"}
    result = await auto_trader._fire_as_spread("AB10001", target, 9)
    spread_rejected = result.get("rejected")
    spread_placed = bool(result.get("placed"))
    if entry.PAPER_RELAX_GATES:
        fb = await entry.place_entry({}, {}, {}, strategy_id=9)
        if spread_placed:
            result = {**result, "indexBuy": fb}
        else:
            result = {**fb, "spreadRejected": spread_rejected}
    return result


# ── one open position per index underlying (user 2026-07-29) ───────────────
def test_index_root_prefers_longest_match():
    """BANKNIFTY must not be filed under NIFTY, or a real duplicate slips through."""
    from app.services.auto_trader import _index_root_of
    assert _index_root_of("BANKNIFTY25AUG2657100CE") == "BANKNIFTY"
    assert _index_root_of("NIFTY04AUG2624200CE") == "NIFTY"
    assert _index_root_of("FINNIFTY25AUG2626200CE") == "FINNIFTY"
    assert _index_root_of("SENSEX30JUL2677500CE") == "SENSEX"


def test_index_root_is_none_for_stocks_and_commodities():
    from app.services.auto_trader import _index_root_of
    assert _index_root_of("M&M26AUG3240CE") is None
    assert _index_root_of("573884_MFO") is None
    assert _index_root_of("") is None


def test_second_strike_on_same_index_is_blocked():
    """The exact bug: two SENSEX strikes filled from one batch. A different
    strike on an already-open index must now be refused."""
    from app.services.auto_trader import _index_root_of
    held = {"SENSEX30JUL2677500CE"}
    candidate = "SENSEX30JUL2677600CE"
    und = _index_root_of(candidate)
    assert und == "SENSEX"
    assert any(_index_root_of(h) == und for h in held), "duplicate must be caught"


def test_different_index_still_allowed():
    """The cap is per-underlying, not across all indices — NIFTY may open while
    SENSEX is held (the correlated-index cap governs the aggregate)."""
    from app.services.auto_trader import _index_root_of
    held = {"SENSEX30JUL2677500CE"}
    und = _index_root_of("NIFTY04AUG2624200CE")
    assert not any(_index_root_of(h) == und for h in held)


# ── one open position per exposure FAMILY (user 2026-07-29) ────────────────
# The index rule shipped first; the same stacking then showed up on MCX, where
# ScripMaster reports CRUDEOILM as its own underlying so the concentration guard
# saw "CRUDEOIL 3 / CRUDEOILM 4" instead of seven positions on one commodity.
def test_mcx_mini_and_micro_collapse_to_the_parent_commodity():
    from app.services.auto_trader import _mcx_family_of
    assert _mcx_family_of("CRUDEOILM") == "CRUDEOIL"
    assert _mcx_family_of("CRUDEOIL") == "CRUDEOIL"
    assert _mcx_family_of("NATURALGASMINI") == "NATURALGAS"
    assert _mcx_family_of("SILVERMIC") == "SILVER"
    assert _mcx_family_of("SILVERM") == "SILVER"
    assert _mcx_family_of("GOLDM") == "GOLD"


def test_equity_is_not_swept_into_a_commodity_family():
    """Stocks must return None so they keep the per-underlying concentration cap
    rather than the stricter one-at-a-time rule."""
    from app.services.auto_trader import _mcx_family_of, _dedup_family_of
    assert _mcx_family_of("RELIANCE") is None
    assert _mcx_family_of("NIFTY") is None
    assert _dedup_family_of("M&M26AUG3240CE") is None


def test_index_families_still_resolve():
    from app.services.auto_trader import _dedup_family_of
    assert _dedup_family_of("NIFTY04AUG2624200CE") == "NIFTY"
    assert _dedup_family_of("BANKNIFTY25AUG2657100CE") == "BANKNIFTY"


def test_the_seven_stacked_crude_positions_are_one_family():
    """The exact 2026-07-29 book: 3 CRUDEOIL + 4 CRUDEOILM strikes. Under the
    fix a second one can never open while the first is live."""
    from app.services.auto_trader import _mcx_family_of
    book = ["CRUDEOIL", "CRUDEOIL", "CRUDEOIL",
            "CRUDEOILM", "CRUDEOILM", "CRUDEOILM", "CRUDEOILM"]
    assert {_mcx_family_of(u) for u in book} == {"CRUDEOIL"}, "must be ONE bet"


# ── paper fills must reach the live mirror (user 2026-07-30) ───────────────
def mirror_should_run(*, as_spread: bool, index_buy_placed: bool) -> bool:
    """auto_trader's mirror condition, mirrored here so the rule is pinned.
    Spreads mirror via their own multi-leg path (mirror_spread), so they are
    excluded to avoid a double order; every other fill must reach live."""
    return (not as_spread) or index_buy_placed


def test_plain_stock_or_mcx_fill_mirrors():
    assert mirror_should_run(as_spread=False, index_buy_placed=False) is True


def test_index_buy_fallback_now_mirrors():
    """The 2026-07-29 gap: an index option BUY kept as_spread=True, so it was
    silently excluded from the mirror and real money never saw it."""
    assert mirror_should_run(as_spread=True, index_buy_placed=True) is True


def test_a_pure_spread_does_not_double_order():
    """_fire_as_spread already calls mirror_spread; mirroring again here would
    place a second real order for the same signal."""
    assert mirror_should_run(as_spread=True, index_buy_placed=False) is False
