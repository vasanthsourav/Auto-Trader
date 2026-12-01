"""Fixed-risk paper sizing (2026-11-17, gap 5) — every trade risks ~the same ₹."""
from __future__ import annotations

import inspect

from app.services import entry as E
from app.services import exit_experiment as X


def test_lots_make_the_stop_loss_close_to_the_budget():
    # NIFTY-like: lot 65, premium 120, 8% stop -> 624/lot; Rs 2,000 -> 3 lots (1,872)
    assert E.fixed_risk_lots(2000, 65, 120.0, 0.08) == 3
    # bounce-news stock option: lot 500, premium 12, 5% stop -> 300/lot -> 7 lots (2,100)
    assert E.fixed_risk_lots(2000, 500, 12.0, 0.05) == 7


def test_mcx_tail_is_cut_to_the_budget():
    """The 30k-risk MCX trades came from 10 lots on big contracts."""
    lots = E.fixed_risk_lots(2000, 100, 166.0, 0.08)          # 1,328/lot
    assert lots == 2 and lots * 100 * 166.0 * 0.08 < 3000


def test_one_lot_is_the_floor():
    assert E.fixed_risk_lots(2000, 30, 1500.0, 0.08) == 1      # 3,600 for one lot
    assert E.fixed_risk_lots(0, 65, 100.0, 0.08) == 1
    assert E.fixed_risk_lots(2000, 0, 100.0, 0.08) == 1


def test_stop_follows_the_generator_package():
    if X.active():
        assert X.stop_pct_for("bounce-news") == X._PACKAGE_SL_BY_GEN["bounce-news"]
        assert X.stop_pct_for("mcx-momentum") == X.SL_PCT
    assert X.stop_pct_for("orb-equity") is None, "equity is not governed by the options package"


def test_lot_count_layers_stand_down_when_fixed_risk_is_on():
    src = inspect.getsource(E.place_entry)
    assert "if _mandate and not _fixed_risk" in src
    assert "_underlying in _INDEX_SET and not _fixed_risk" in src
    # the override must not be reset after fixed-risk set it
    assert "_row_lot_override: int | None = _fixed_lot" in src
    # trims still follow the fixed-risk base
    assert src.index("paper_fixed_risk_sized") < src.index("regime_sized")
    assert src.index("paper_fixed_risk_sized") < src.index("mcx_notional_capped")


def test_quantity_is_resnapped_to_whole_lots_after_the_trims():
    """Trims divide by candidate['lotSize']; fixed risk sized with the contract
    master's lot. The re-snap must sit after the last trim."""
    src = inspect.getsource(E.place_entry)
    snap = src.index("effective_qty = max(1, effective_qty // _fixed_lot) * _fixed_lot")
    assert snap > src.index("drawdown_throttled")
    assert snap < src.index("paper_lot_mandate")


def test_dust_premium_cannot_explode_the_lot_count():
    """17-Nov 19:34: 582948_MFO at ₹0.10 sized to 2,500 lots on three accounts."""
    assert E.fixed_risk_lots(2000, 100, 0.10, 0.08, max_lots=20) == 20
    assert E.fixed_risk_lots(2000, 100, 0.10, 0.08) <= E.PAPER_FIXED_RISK_MAX_LOTS


def test_premium_floor_rechecked_on_the_refreshed_price():
    src = inspect.getsource(E.place_entry)
    chk = src.index('_premium_floor_check(_seg_kind, {**candidate, "premium": _prem3}')
    assert chk < src.index("_lots3 = fixed_risk_lots(")
    assert E._premium_floor_check("mcx", {"premium": 0.10}, book="paper")["ok"] is False
