"""Real-money exits price off the broker, not the flaky replica feed.

2026-08-20. arya's upstream drops the connection every ~2-3 seconds, so a token
that receives no tick between reconnects keeps whatever it last held. The exit
loop read arya first, and a stale HIGH price does not stay cosmetic: it sets
the peak, the peak picks the ladder rung, and the rung writes a stop.

  HINDALCO26AUG1020CE  entry 12.90  peak 18.85 (never traded)  rung 4 -> stop 18.06
  broker LTP at that moment: 11.90 — the stop was ABOVE the market.

A stop above the market sells on the next honest tick. SENSEX2682077600CE did
exactly that: opened and booked "SL_HIT" one second later for -Rs 475.

The broker's position payload is already fetched at the top of the same tick
and carries an ltp per leg, so preferring it costs nothing.
"""
from __future__ import annotations

import io

SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()


def _decide(broker_ltp):
    """The rule as written in exit_monitor: a leg the broker does not quote is
    not evaluated at all. Returns the price to act on, or None to defer."""
    b = float(broker_ltp or 0)
    return b if b > 0 else None


def test_broker_price_is_what_the_engine_acts_on():
    assert _decide(8.60) == 8.60


def test_no_broker_quote_defers_instead_of_falling_back():
    # This is the fix. Preferring the broker was not enough: a position opened
    # seconds ago is not in the broker payload yet, so a fallback handed the
    # decision back to the replica feed for exactly the legs most likely to be
    # mispriced. IEX26AUG122.5CE entered at 1.87 booked TARGET_HIT at 11.65
    # thirty-four seconds later — +Rs 42,468 that never existed.
    assert _decide(0) is None
    assert _decide(None) is None


def test_a_zero_is_never_treated_as_a_price():
    # ASHOKLEY came back 0.00; "the market is at zero" stops out everything.
    assert _decide(0) is None


def test_exit_loop_defers_when_the_broker_has_no_leg():
    i = SRC.index("async def exit_monitor(")
    body = SRC[i:]
    j = body.index("_b_row = held.get(sym) or {}")
    frag = body[j:j + 2200]
    assert '_b_ltp = float(_b_row.get("ltp") or 0)' in frag
    assert "if _b_ltp <= 0:" in frag
    assert "continue" in frag, "a leg with no broker quote must be skipped"
    assert "ltp = _b_ltp" in frag


def test_the_replica_feed_can_no_longer_set_the_exit_price():
    j = SRC.index("_b_row = held.get(sym) or {}")
    after = SRC[j:j + 2500]
    assert "ltp = float(_tick_px.get(sym)" not in after, (
        "the replica feed is setting the exit price again")
    assert "ltp = float(q.get(\"ltp\")" not in after, (
        "a REST quote fallback is setting the exit price again")


def test_the_ladder_still_refuses_a_stop_at_or_above_the_market():
    # The last line of defence that caught the poisoned rung. It must survive
    # any future edit to the price source.
    assert "LADDER_RUNG_REFUSED_ABOVE_MARKET" in SRC
    assert "if _rung is not None and _rung[0] >= ltp:" in SRC
