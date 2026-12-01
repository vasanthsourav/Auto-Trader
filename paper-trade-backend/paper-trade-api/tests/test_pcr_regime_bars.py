"""Regime-aware PCR staleness bars (2026-07-30).

PCR = put OI / call OI, so it FALLS as call open interest builds — which is what
a rally does. The old flat 0.7 floor therefore marked CE signals "fighting
positioning" precisely when the market was rising.

Measured on 2026-07-30 (the day per-reason stale logging landed): **762 of ~1,039
stale skips, 73%, were this single rule**, and the stock book barely traded while
NIFTY ran +1.2%. Staleness is fatal, not advisory — a stale signal is clamped to
convictionPct 45 against a 50 threshold, so it can never fire.

In a confirmed uptrend a low PCR AGREES with the trend, so CE gets a relaxed
floor; the strict floor still applies in range/mixed/volatile tape where a low
PCR really is a bearish tell. Mirrored for PE in a downtrend.
"""
from __future__ import annotations

import pytest

from app.services import signals as sig


def stale_reasons(side: str, pcr: float, regime: str | None) -> list[str]:
    return sig._reality_check(
        signal={"symbol": "TESTSYM", "side": side},
        ctx={"pcr": pcr},                 # no ltp/prevClose/maxPain → PCR only
        regime=regime,
    )["reasons"]


# ── the real numbers that were being discarded ────────────────────────────
@pytest.mark.parametrize("pcr", [0.50, 0.53, 0.56, 0.57, 0.60, 0.61, 0.68])
def test_observed_pcrs_no_longer_kill_ce_in_an_uptrend(pcr):
    """Every PCR value that actually appeared in the 762 skips on 2026-07-30.
    In TRENDING_UP they must now survive."""
    assert stale_reasons("CE", pcr, "TRENDING_UP") == [], f"PCR {pcr} still stale"


@pytest.mark.parametrize("pcr", [0.50, 0.61, 0.68])
def test_the_same_pcrs_are_still_stale_in_a_non_trending_tape(pcr):
    """The rule is relaxed by TREND, not deleted. Range/mixed/volatile keep the
    strict 0.7 floor — a low PCR there really is bearish positioning."""
    for regime in ("RANGE", "MIXED", "VOLATILE", "UNKNOWN", None):
        assert stale_reasons("CE", pcr, regime), f"PCR {pcr} should be stale in {regime}"


def test_genuinely_extreme_pcr_still_blocks_even_with_the_trend():
    """The relaxed floor is 0.45, not zero — a truly one-sided book still stops
    a CE regardless of trend."""
    assert stale_reasons("CE", 0.30, "TRENDING_UP")
    assert stale_reasons("CE", 0.44, "TRENDING_UP")


def test_relaxed_floor_boundary():
    assert stale_reasons("CE", 0.46, "TRENDING_UP") == []
    assert stale_reasons("CE", 0.45, "TRENDING_UP") == []      # not < floor
    assert stale_reasons("CE", 0.4499, "TRENDING_UP") != []


# ── the mirrored PE case ──────────────────────────────────────────────────
def test_pe_relaxes_in_a_downtrend():
    assert stale_reasons("PE", 1.8, "TRENDING_DOWN") == []
    assert stale_reasons("PE", 1.8, "RANGE") != []             # strict 1.5 ceiling


def test_pe_extreme_still_blocks_in_a_downtrend():
    assert stale_reasons("PE", 2.5, "TRENDING_DOWN")


def test_ce_is_not_relaxed_by_a_downtrend_and_vice_versa():
    """Only the trend that AGREES with the side relaxes its bar."""
    assert stale_reasons("CE", 0.50, "TRENDING_DOWN")          # still strict
    assert stale_reasons("PE", 1.8, "TRENDING_UP")             # still strict


# ── safety ────────────────────────────────────────────────────────────────
def test_unknown_regime_falls_back_to_the_strict_bars():
    """If the regime read fails, behaviour is exactly what it was before."""
    ce, pe = sig._pcr_bars(None)
    assert (ce, pe) == (sig.PCR_CE_FLOOR, sig.PCR_PE_CEIL)


def test_healthy_pcr_never_stale():
    for regime in ("TRENDING_UP", "TRENDING_DOWN", "RANGE", None):
        assert stale_reasons("CE", 1.10, regime) == []
        assert stale_reasons("PE", 1.10, regime) == []


def test_reason_text_names_the_bar_in_force():
    """The message must say WHICH floor applied — the old text gave no way to
    tell a strict rejection from a relaxed one."""
    msg = stale_reasons("CE", 0.30, "TRENDING_UP")[0]
    assert "0.45" in msg
    msg2 = stale_reasons("CE", 0.60, "RANGE")[0]
    assert "0.70" in msg2
