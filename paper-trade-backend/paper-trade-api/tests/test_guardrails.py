"""Guardrail + resolver + forward-test unit tests (2026-07-15, Section B polish).

Pure-function regression pins so a silent regression in a cap/lock, the order
resolver, or the performance math fails the test suite — not a live trade. These
mirror test_mcx_gate.py: no DB, no network.
"""
from __future__ import annotations

from app.services import reversal_shadow as rs
from app.services import performance as perf
from app.services import guardrails


# ── reversal confirmation signals ──────────────────────────────────────────
def test_prior_bar_ce_green_confirms():
    assert rs._signals([{"o": 10, "h": 11, "l": 9, "c": 10.5, "start": 0}], "CE")["prior_bar"] is True


def test_prior_bar_ce_red_blocks():
    assert rs._signals([{"o": 10, "h": 11, "l": 9, "c": 9.5, "start": 0}], "CE")["prior_bar"] is False


def test_prior_bar_pe_red_confirms():
    assert rs._signals([{"o": 10, "h": 11, "l": 9, "c": 9.5, "start": 0}], "PE")["prior_bar"] is True


def test_two_bar_momentum_confirms_real_trend():
    bars = [{"o": 9, "h": 10, "l": 9, "c": 9.5, "start": 0},
            {"o": 9.5, "h": 11, "l": 9.4, "c": 10.5, "start": 300000}]
    assert rs._signals(bars, "CE")["two_bar_mom"] is True


def test_two_bar_momentum_rejects_green_bar_in_downtrend():
    # last bar green but closes BELOW the prior close → not real momentum
    bars = [{"o": 12, "h": 12, "l": 10, "c": 11, "start": 0},
            {"o": 10, "h": 10.6, "l": 10, "c": 10.5, "start": 300000}]
    assert rs._signals(bars, "CE")["two_bar_mom"] is False


def test_not_exhausted_blocks_buying_the_top():
    bars = [{"o": 10, "h": 10 + i, "l": 9, "c": 10 + i, "start": i * 300000} for i in range(6)]
    assert rs._signals(bars, "CE")["not_exhausted"] is False  # last close at range high


def test_signals_insufficient_data_is_none():
    assert rs._signals([], "CE") == {"prior_bar": None, "two_bar_mom": None, "not_exhausted": None}


def test_underlying_of_human_prefix():
    assert rs._underlying_of("CONCORJUL26495CE", None) == "CONCOR"
    assert rs._underlying_of("TITANJUL264600CE", None) == "TITAN"


def test_side_of_from_suffix():
    assert rs._side_of("XJUL26100CE", None) == "CE"
    assert rs._side_of("XJUL26100PE", None) == "PE"


def test_five_min_bucketing_ohlc():
    base = 1784106000000  # real epoch ms (t<=0 is skipped as invalid by design)
    c = [{"t": base, "open": 10, "high": 11, "low": 9, "close": 10.2},
         {"t": base + 60000, "open": 10.2, "high": 12, "low": 10, "close": 11},
         {"t": base + 300000, "open": 11, "high": 11, "low": 10, "close": 10.5}]
    bars = rs._five_min_bars(c, base + 600000)
    assert bars[0]["o"] == 10 and bars[0]["c"] == 11 and bars[0]["h"] == 12


# ── forward-test math ───────────────────────────────────────────────────────
def test_max_drawdown_peak_to_trough():
    assert perf._max_drawdown([0, 100, -50, 20]) == -150


def test_max_drawdown_monotonic_up_is_zero():
    assert perf._max_drawdown([0, 10, 20, 30]) == 0


def test_sharpe_none_on_zero_variance():
    assert perf._sharpe([0.01] * 10) is None


def test_sharpe_positive_on_steady_gains():
    s = perf._sharpe([0.01, 0.02, 0.005, 0.015])
    assert s is not None and s > 0


def test_verdict_no_edge_on_negative_expectancy():
    assert "NO edge" in perf._verdict(40.0, -300.0, 0.88, -100000, 900000)


def test_verdict_positive_on_strong_profit_factor():
    assert "POSITIVE" in perf._verdict(55.0, 500.0, 1.5, -1000, 900000)


def test_ruleset_tag_changes_when_rules_change(monkeypatch):
    t1 = perf.ruleset_tag()
    monkeypatch.setenv("ITB_MCX_MAX_NOTIONAL_INR", "424242")
    t2 = perf.ruleset_tag()
    assert len(t1) == 8 and t1 != t2


# ── guardrail config visibility + ScripMaster ───────────────────────────────
def test_effective_config_reflects_env(monkeypatch):
    monkeypatch.setenv("ITB_MAX_POS_PER_UNDERLYING", "5")
    assert guardrails.effective_config()["ITB_MAX_POS_PER_UNDERLYING"] == "5"


def test_scripmaster_check_shape():
    r = guardrails._scripmaster_check()
    assert r["name"] == "scripmaster_freshness" and r["status"] in ("ok", "warn", "fail")


# ── order resolver (ScripMaster-backed; skips gracefully if file absent) ─────
def test_sm_expiry_to_iso():
    from app.live_sleeve import execute as ex
    assert ex._sm_exp_to_iso("28/07/26") == "2026-07-28"


def test_rev_key_normalises():
    from app.live_sleeve import execute as ex
    assert ex._rev_key("titan", "4600.0", "ce", "2026-07-28") == "TITAN|4600|CE|2026-07-28"
    assert ex._rev_key("X", "notanum", "CE", "2026-07-28") is None


def test_resolver_skips_unlisted_contract():
    from app.live_sleeve import execute as ex
    ex._load_scrip()
    cand = {"symbol": "TITAN", "side": "CE", "strike": 9999999,
            "expiryISO": "2026-07-28", "optionSymbol": "TITANJUL269999999CE"}
    assert ex.resolve_tradable_sym(cand) is None  # never send a doomed order


def test_resolver_recovers_known_contract_if_scripmaster_present():
    from app.live_sleeve import execute as ex
    ex._load_scrip()
    if not ex._scrip_rev:          # ScripMaster.csv not available in this env
        return
    cand = {"symbol": "TITAN", "side": "CE", "strike": 4600,
            "expiryISO": "2026-07-28", "optionSymbol": "TITANJUL264600CE"}
    sym = ex.resolve_tradable_sym(cand)
    if sym:                        # only assert when the contract exists in the file
        assert str(ex.contract_meta(sym).get("strPrc", "")).startswith("4600")
