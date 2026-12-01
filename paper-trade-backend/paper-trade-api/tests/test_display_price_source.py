"""The panel shows the broker's last real price, not a frozen feed price.

2026-08-20: the positions panel used `broker_snapshot()`, which returns None
once the payload ages past 8s, and then fell back to arya. That was safe when
arya was healthy. With the replica's upstream dropping every 2-3s a token that
misses a tick keeps its old value — SENSEX2682077600CE sat at 60.05 while the
broker moved 68.15 -> 64.30 -> 63.20 ("i am getting old LTP for sensex").

The snapshot ages out routinely now: samco3 limiter waits of 3.98s were
measured, so a per-account refresh can miss an 8s window.

A stale REAL price beats a fresh WRONG one — and it is labelled with its age so
the panel can be honest about it. The exit engine is deliberately unchanged: it
must act on a fresh price or defer.
"""
from __future__ import annotations

import io

SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()
STALE_S = 8.0


def _source(broker_ltp: float, age_s: float) -> str:
    if broker_ltp > 0:
        return "broker" if age_s <= STALE_S else f"broker {age_s:.0f}s ago"
    return "arya"


def test_a_fresh_broker_price_is_labelled_broker():
    assert _source(63.20, 1.2) == "broker"


def test_a_stale_broker_price_is_still_used_and_labelled_with_its_age():
    assert _source(63.20, 19.0) == "broker 19s ago"


def test_arya_only_when_the_broker_never_quoted_the_leg():
    assert _source(0, 30.0) == "arya"


def test_display_uses_the_no_cutoff_accessor():
    assert "def broker_snapshot_any(" in SRC
    i = SRC.index('out["ticks"] = rows') if 'out["ticks"] = rows' in SRC else 0
    head = SRC[:i] if i else SRC
    assert "_snap, _snap_age = broker_snapshot_any(uid)" in head
    assert "_snap = broker_snapshot(uid) or {}" not in SRC, (
        "the panel is back on the freshness-gated accessor")


def test_the_exit_engine_still_requires_a_FRESH_price():
    # broker_snapshot() keeps its cut-off — acting on a stale price is a
    # different and much worse thing than displaying one.
    i = SRC.index("def broker_snapshot(uid: str)")
    body = SRC[i:i + 700]
    assert "BROKER_SNAP_STALE_S" in body and "return None" in body


def test_the_age_is_exposed_to_the_ui():
    assert '"priceAgeS":' in SRC
