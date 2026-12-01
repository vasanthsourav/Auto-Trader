"""Closing-auction settlement (2026-10-07) — the rules that must hold.

The case it exists for: 6-Oct NIFTY 22700 CE. Index frozen at 22,717.7 during
the auction, auction close 22,776.1, option ~28-31 before the print, settled at
intrinsic 76.1.
"""
from __future__ import annotations

import inspect
import re

from app.services import cas_settlement as C
from app.services import monitor as M
from app.services import paper_broker as PB


def _c(strike, side="CE", ask=None, lot=65):
    return {"symbol": f"{int(strike)}{side}", "trading_sym": f"NIFTY06OCT26{int(strike)}{side}",
            "underlying": "NIFTY", "side": side, "strike": float(strike), "lot": lot,
            "exchange": "NFO", "ask": ask}


def test_settlement_value_is_intrinsic_at_the_close():
    assert round(C.settlement_value("CE", 22700, 22776.1), 2) == 76.1
    assert C.settlement_value("CE", 22800, 22776.1) == 0.0
    assert round(C.settlement_value("PE", 22800, 22776.1), 2) == 23.9


def test_the_6_oct_trade_passes():
    """Ask ~30 against a settlement value of 76.1 at the indicative close."""
    reason, value, ratio = C.evaluate(_c(22700, ask=30.0), 22776.1)
    assert reason is None and round(value, 1) == 76.1 and ratio > 2.5


def test_fairly_priced_option_is_refused():
    assert C.evaluate(_c(22700, ask=70.0), 22776.1)[0] == "edge_below_mult"


def test_no_ask_means_no_trade():
    """A stale LTP is not a price anyone can buy at."""
    assert C.evaluate(_c(22700, ask=None), 22776.1)[0] == "no_ask"


def test_out_of_the_money_at_indicative_is_refused():
    assert C.evaluate(_c(22800, ask=2.0), 22776.1)[0] == "otm_at_indicative"


def test_tiny_absolute_edge_is_refused():
    """1.5 vs 1.0 is 1.5x but half a point on a 22,776 index — noise."""
    assert C.evaluate(_c(22774.6, ask=1.0), 22776.1)[0] == "edge_below_min"


def test_depth_reads_itm_at_indicative_nearest_first():
    cs = [_c(k, s) for k in (22600, 22650, 22700, 22750, 22800, 22850, 22900) for s in ("CE", "PE")]
    got = C.depth_strikes(cs, 22776.1, per_side=3)
    assert [c["strike"] for c in got if c["side"] == "CE"] == [22750, 22700, 22650]
    assert [c["strike"] for c in got if c["side"] == "PE"] == [22800, 22850, 22900]


def test_entry_gate_is_data_not_clock():
    """Tradable only after indClsPrc > 0 on consecutive ticks; an empty tick resets."""
    s: dict[str, int] = {}
    assert C.update_streak(s, "NIFTY", 0.0) == 0
    assert C.update_streak(s, "NIFTY", 22776.1) == 1
    assert C.update_streak(s, "NIFTY", 22770.0) == 2
    assert C.update_streak(s, "NIFTY", 0.0) == 0


def test_entries_stop_at_f_and_o_close():
    assert C._secs(C.ENTRY_END) <= C._secs("15:30:00")
    assert C._secs(C.SETTLE_AT) > C._secs("15:30:00")
    assert C._secs(C.RECORD_START) <= C._secs("15:15:00"), "must see the freeze begin"


def test_self_managed_never_adopted_or_swept():
    assert C.GENERATOR in PB.SELF_MANAGED_GENERATORS
    assert C.GENERATOR in M.SELF_MANAGED_GENERATORS


def test_exit_reason_is_whitelisted():
    """An unlisted label fails the close and the loop retries forever."""
    assert "EXPIRY_SETTLED" in PB.ALLOWED_EXIT_REASONS
    assert '"EXPIRY_SETTLED"' in inspect.getsource(C.settle)


def test_paper_only_no_live_path():
    src = inspect.getsource(C)
    assert not re.search(r"^\s*(from|import)\s+\S*live", src, re.M)
    assert "paper_broker.open_position" in src


def test_card_segment_attracts_no_signals():
    assert C.STRATEGY_SEGMENT not in ("FNO", "MCX", "EQUITY", "EQ", "EXPIRY")


def test_paper_leg_cannot_cost_the_recording():
    src = inspect.getsource(C.tick)
    assert src.index("_record_underlying") < src.index("_trade(")
    assert "cas_trade_failed" in src
