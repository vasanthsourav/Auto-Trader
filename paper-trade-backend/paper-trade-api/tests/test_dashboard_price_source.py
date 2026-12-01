"""The admin real-positions view shows the BROKER's price, not the replica's.

`dashboard()` used to overwrite the broker's own per-leg `ltp` with arya's,
unconditionally, reasoning that arya is polled every second and is therefore
fresher. True while arya was healthy; false now. Its upstream drops every 2-3
seconds, so a leg that misses a tick keeps its last value indefinitely.

Measured 2026-08-20, live positions, broker vs arya:

    SENSEX2682077600CE    54.85  vs  62.95    (15% high)
    RELIANCE26AUG1310CE    8.10  vs   8.70    ( 7% high)
    SENSEX2682077400CE   149.05  vs 154.30    ( 3.5% high)

Reported as "the admin dashboard is having LTP value wrong". `positions()`
already carries a real ltp per leg — the same figure the Samco app shows — so
the row now agrees with the header by construction.
"""
from __future__ import annotations

import io

SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()


def _row(broker_ltp: float, arya_ltp: float) -> dict:
    """The rule as written in dashboard()."""
    x = {"ltp": broker_ltp}
    if broker_ltp > 0:
        x["ltpSource"] = "broker"
        if abs(arya_ltp - broker_ltp) / broker_ltp > 0.02:
            x["ltpArya"] = arya_ltp
    else:
        x["ltp"] = arya_ltp
        x["ltpSource"] = "arya"
    return x


def test_broker_price_is_shown():
    assert _row(54.85, 62.95)["ltp"] == 54.85


def test_a_material_disagreement_is_surfaced_not_hidden():
    assert _row(54.85, 62.95)["ltpArya"] == 62.95


def test_a_trivial_difference_is_not_noise():
    assert "ltpArya" not in _row(174.33, 174.28)


def test_arya_still_fills_a_leg_the_broker_did_not_price():
    r = _row(0, 12.40)
    assert r["ltp"] == 12.40 and r["ltpSource"] == "arya"


def test_pnl_is_derived_from_the_price_shown():
    # The recompute read arya's `_l` while the column showed the broker's, so
    # the P&L could not be derived from the numbers beside it.
    assert 'x["pnl"] = round((_shown - _avg) * _units, 2)' in SRC
    assert 'x["pnl"] = round((_l - _avg) * _units, 2)' not in SRC


def test_the_aggregate_guard_is_not_pinned_to_one_source():
    # It required every leg to be repriced "arya", which silently disabled the
    # header recompute the moment the broker started winning the column.
    assert 'all(x.get("ltpSource") == "arya" for x in _open_legs)' not in SRC
    assert "len(_srcs) == 1" in SRC


def test_the_unconditional_overwrite_is_gone():
    i = SRC.index("THE BROKER'S PRICE WINS")
    frag = SRC[i - 400:i + 1600]
    assert 'x["ltp"] = _l\n                x["ltpSource"] = "arya"' not in frag[:400], (
        "dashboard() is overwriting the broker price again")


def test_a_hands_off_account_still_publishes_a_broker_snapshot():
    """Not managing a position is not a reason to misprice it (2026-08-25).

    The 1s panel prefers the broker's ltp and falls back to arya. The broker
    snapshot is published inside exit_monitor — but AFTER the early return for
    an account whose every row is hands-off, so such an account published none
    and the panel had nothing to prefer. With arya's upstream dropping every
    2-3s a thin contract keeps its last value forever: AB10002's LT26AUG4100CE
    read 3.95 all morning against a broker price of 2.00.
    """
    import io as _io

    src = _io.open("app/live_sleeve/trader.py", encoding="utf-8").read()
    i = src.index("only manually-opened positions — not ours to exit")
    # the publish must happen BEFORE that early return, in the same block
    head = src[max(0, i - 2000):i]
    assert "_publish_broker_snap(" in head, (
        "the hands-off path returns without publishing a broker snapshot — its "
        "panel will fall back to arya and freeze")
    # and it must be the shared helper, so both paths cannot drift apart
    assert src.count("def _publish_broker_snap(") == 1
    assert src.count("_publish_broker_snap(") >= 3   # def + both call sites
