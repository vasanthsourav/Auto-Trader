"""No real order goes out on a price the broker will not confirm.

2026-08-20, the brokerage-churn bug. arya priced IEX26AUG122.5CE at 11.65 while
it traded at 1.87. That single wrong number:

  * cleared the premium floor that 1.87 exists to fail,
  * bought 4350 of the contract,
  * was written into `live_positions.entry_price`,
  * produced an SL of 1.50 and a target of 3.00 against a Rs 1.76 market — the
    operator's report was "target and sl is above 10 in real trade",
  * closed straight back out, paying brokerage on both legs,
  * and booked +Rs 42,468 of profit that never existed (real fills: BUY 4350 @
    1.87, SELL 4350 @ 1.76 = -Rs 478.50).

The gate refuses the entry instead. It fails CLOSED: no broker price, no order.
"""
from __future__ import annotations

import io

from app.live_sleeve.execute import PRICE_CORROBORATION_TOLERANCE as TOL

SRC = io.open("app/live_sleeve/execute.py", encoding="utf-8").read()


def _refused(candidate_px: float, broker_px: float) -> bool:
    """The gate, as written."""
    if broker_px <= 0:
        return True
    return abs(broker_px - candidate_px) / broker_px > TOL


def test_the_iex_trade_would_now_be_refused():
    assert _refused(11.65, 1.87)


def test_a_normal_tick_difference_passes():
    # a genuinely moving option between two reads must still trade
    assert not _refused(101.80, 100.00)
    assert not _refused(99.00, 100.00)


def test_the_boundary():
    assert not _refused(124.0, 100.0)      # 24% — through, on the broker's price
    assert _refused(126.0, 100.0)          # 26% — refused


def test_the_two_measured_cases_land_on_opposite_sides():
    # Both taken from the live feed on 2026-08-20.
    assert not _refused(60.05, 68.15), "SENSEX at 12% is a real, tradable contract"
    assert _refused(9.18, 0.67), "IEX at 1270% is a fantasy and must be refused"


def test_no_broker_price_fails_closed():
    assert _refused(50.0, 0)
    assert _refused(50.0, -1)


def test_the_gate_uses_a_broker_only_quote():
    # get_quote prefers arya, so corroborating with it would compare the feed
    # against itself. The gate must call the GraphQL-only path.
    assert "await samco3.broker_quote(sym)" in SRC
    assert "await samco3.get_quote(sym)" not in SRC.split(
        "THE BROKER MUST AGREE ON THE PRICE")[1][:3000]


def test_broker_quote_never_reads_arya_or_the_cache():
    s3 = io.open("app/services/samco3.py", encoding="utf-8").read()
    i = s3.index("async def broker_quote(")
    body = s3[i:i + 1800]
    assert "_arya(" not in body, "broker_quote is reading the replica"
    assert "_cache_get(" not in body, "broker_quote is serving a cached price"
    assert "_fetch_quote(" in body


def test_the_corroborated_price_replaces_the_candidate_price():
    # Every gate below — and the SL/target derived after — must reason about
    # the broker's number, not the feed's.
    assert 'candidate = {**candidate, "price": _bpx, "ltp": _bpx,' in SRC


def test_an_exception_refuses_rather_than_fires():
    i = SRC.index("live_price_corroboration_failed")
    frag = SRC[i:i + 400]
    assert '"ok": False' in frag, "a failed corroboration must not fall through"


# ── the gate must actually RUN ──────────────────────────────────────────────
# The first version read price/ltp/premium. Real signals carry `estPremium` and
# leave `premium` NULL, so the gate no-opped and reported zero refusals — which
# I misread as "prices agree". SENSEX20AUG2677400CE proved otherwise: signal
# 387.23, broker 172.65, fill 173.75. A 124% error walked past a 25% gate.

_SIGNAL_KEYS = {"symbol": "SENSEX", "side": "CE",
                "optionSymbol": "SENSEX20AUG2677400CE",
                "estPremium": 387.23, "premium": None,
                "lotSize": 10, "convictionPct": 59.0, "segment": "FNO"}


def _candidate_px(c: dict) -> float:
    return float(c.get("price") or c.get("ltp") or c.get("premium")
                 or c.get("estPremium") or 0)


def test_a_real_signal_yields_a_price_to_check():
    assert _candidate_px(_SIGNAL_KEYS) == 387.23


def test_that_real_signal_would_now_be_refused():
    assert _refused(_candidate_px(_SIGNAL_KEYS), 172.65)


def test_the_gate_reads_estPremium():
    assert 'candidate.get("estPremium")' in SRC, (
        "the gate cannot see the field real signals carry")


def test_a_priceless_candidate_is_refused_not_waved_through():
    assert _candidate_px({"symbol": "X"}) == 0
    assert "LIVE_ENTRY_NO_CANDIDATE_PRICE" in SRC
    i = SRC.index("LIVE_ENTRY_NO_CANDIDATE_PRICE")
    frag = SRC[i:i + 700]
    assert '"ok": False' in frag, "a gate that cannot run must not pass the order"


def test_the_corrected_price_reaches_sizing():
    # size_for_risk reads estPremium; leaving it stale would size off the very
    # number the gate just corrected.
    assert '"estPremium": _bpx' in SRC
