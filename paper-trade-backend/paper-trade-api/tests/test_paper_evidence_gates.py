"""Paper-only evidence gates for bounce-news (2026-09-30).

Three gates were added to the paper auto-trader from a 30-day cut of booked
outcomes: refuse a CE when NIFTY is flat-to-up (won 29% over 215 trades),
refuse entries 12h-13h IST (38-40% win, -186k), and refuse in trending regimes
(TRENDING_UP won 16% at -1,620/trade). A control account skips all three so
each can be judged on real exits across the three near-identical paper books.

These tests do not execute a tick — the loop sits behind sessions, quotes and
DB writes. They lock the four properties that, if lost, would make the gates
either harmful or unmeasurable, and they lock them against the SOURCE, which
is exactly how the two regressions this codebase has already had would show up.
"""
from __future__ import annotations

import inspect
import os

from app.services import auto_trader as AT
from app.services import entry


def _gate_block() -> str:
    src = inspect.getsource(AT)
    start = src.index("PAPER-ONLY EVIDENCE GATES (2026-09-30) ──")
    end = src.index('"duplicate_in_tick"', start)
    return src[start:end]


def test_gates_sit_after_every_preexisting_gate():
    """THE ATTRIBUTION TRAP. `_tag_gate` keeps only the FIRST gate per symbol.
    If any of these ran before `below_threshold` or `underlying_already_open`,
    every low-conviction CE on a flat day would be attributed to the new gate,
    and the gate report the shadow analysis relies on would be silently
    rewritten. Order in the source IS the order of evaluation."""
    src = inspect.getsource(AT)
    i_thr = src.index('_tag_gate(s, "below_threshold")')
    i_und = src.index('_tag_gate(s, "underlying_already_open")')
    i_ce = src.index('_tag_gate(s, "ce_on_flat_index")')
    i_mid = src.index('_tag_gate(s, "midday_window")')
    i_reg = src.index('_tag_gate(s, "regime_trending")')
    i_cef = src.index('_tag_gate(s, "ce_conviction_floor")')
    i_dup = src.index('"duplicate_in_tick"')
    assert i_thr < i_und < i_ce < i_mid < i_reg < i_cef < i_dup, (
        "an evidence gate moved ahead of a pre-existing gate — this rewrites "
        "gate attribution in shadow_trades")


def test_gates_are_scoped_to_bounce_news_and_skip_the_control_account():
    """index-trend buys CE into a rising NIFTY BY DESIGN. A segment-wide CE
    gate would delete that generator's whole premise, so the scope is the
    generator the evidence came from — and the control account must bypass
    all three or there is no A/B."""
    block = _gate_block()
    assert 'if _gen == "bounce-news" and not _gates_exempt:' in block
    # Every refusal in the block must be inside that guard: no `_tag_gate`
    # may appear before it.
    guard_at = block.index('if _gen == "bounce-news" and not _gates_exempt:')
    assert "_tag_gate(" not in block[:guard_at]


def test_ce_gate_fails_open_without_an_index_quote():
    """A feed hiccup must never silently switch the book's entry policy. The
    CE condition has to require a real NIFTY number, not treat None as 0."""
    block = _gate_block()
    assert "_nifty_chg is not None" in block
    assert "_nifty_chg >= CE_NEEDS_NIFTY_BELOW_PCT" in block


def test_live_gate_runner_carries_none_of_this():
    """Paper relaxations and paper refusals have both reached real money here
    before through shared code. None of these names may appear in the live
    gate runner."""
    live_src = inspect.getsource(entry.run_live_gates)
    for name in ("ce_on_flat_index", "midday_window", "regime_trending",
                 "ce_conviction_floor",
                 "PAPER_GATE_EXEMPT_UIDS", "_gates_exempt"):
        assert name not in live_src, f"{name} leaked into run_live_gates"


def test_defaults_match_the_evidence():
    """The numbers the gates ship with are the ones the 30-day cut supports.
    Env overrides are allowed (the test suite runs under local.env), so each
    assertion accepts either the default or an explicit setting."""
    if not os.getenv("ITB_PAPER_CE_NEEDS_NIFTY_BELOW_PCT"):
        assert AT.CE_NEEDS_NIFTY_BELOW_PCT == 0.0
    if not os.getenv("ITB_PAPER_NO_ENTRY_HOURS"):
        assert AT.PAPER_NO_ENTRY_HOURS == {12, 13}
    if not os.getenv("ITB_PAPER_REGIME_REFUSE"):
        assert AT.PAPER_REGIME_REFUSE == {"TRENDING_UP", "TRENDING_DOWN"}
    # UNKNOWN is a classifier failure, never a refusal reason.
    assert "UNKNOWN" not in AT.PAPER_REGIME_REFUSE


def test_news_age_is_recorded_on_the_trade():
    """Idea 6 is a MEASUREMENT today, not a gate: the age of the freshest
    driver must ride from the signal into paper_trades.meta_json, or the
    "were we late?" question stays unanswerable."""
    src = inspect.getsource(entry)
    assert '"newsAgeMin": candidate.get("newsAgeMin")' in src


def test_ce_conviction_floor_ships_off():
    """No CE floor the data supports exists yet — the CE bands are not
    monotonic (55-60 wins 43%, 60+ wins 26%). It must not arm by default."""
    if not os.getenv("ITB_PAPER_CE_MIN_CONVICTION"):
        assert AT.CE_MIN_CONVICTION is None
