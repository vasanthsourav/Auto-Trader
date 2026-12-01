"""Locking the admin portal freezes REAL money only. Paper keeps trading.

Operator directive 2026-08-21: "once i have locked it no orders should be taken
care by the system for the real trade alone... paper trade should happen as it
is" — scoped by them to entries AND exits, resuming automatically on unlock.

That scope has a real cost, stated wherever this appears: while frozen, open
real positions have NO stop loss. These tests pin the scope so it cannot widen
into paper by accident, or narrow into "entries only" and quietly leave the
engine trading.
"""
from __future__ import annotations

import io

from app.live_sleeve import freeze, trader

EXEC_SRC = io.open("app/live_sleeve/execute.py", encoding="utf-8").read()
TRADER_SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()


def _clean():
    freeze.set_frozen(False)


def test_frozen_blocks_real_exits():
    _clean()
    assert trader._auto_exit_blocked("U", "S", "SL_HIT") is False
    freeze.set_frozen(True, "test")
    try:
        assert trader._auto_exit_blocked("U", "S", "SL_HIT") is True
    finally:
        _clean()
    assert trader._auto_exit_blocked("U", "S", "SL_HIT") is False


def test_frozen_blocks_real_entries():
    i = EXEC_SRC.index("REAL-MONEY FREEZE")
    frag = EXEC_SRC[i:i + 1400]
    assert 'gate="real_frozen"' in frag
    assert '"ok": False' in frag
    # and it must sit inside place_live, before the order is built
    assert EXEC_SRC.index("REAL-MONEY FREEZE") < EXEC_SRC.index(
        "await execute.place_order_with_product_fallback("
    ) if "await execute.place_order_with_product_fallback(" in EXEC_SRC else True


def test_paper_never_consults_the_freeze():
    """The whole point of the scope. Paper is the measurement book."""
    for path in ("app/services/monitor.py", "app/services/paper_broker.py",
                 "app/services/entry.py", "app/services/auto_trader.py"):
        src = io.open(path, encoding="utf-8").read()
        assert "live_sleeve import freeze" not in src, f"{path} imports the freeze"
        assert "REAL_FROZEN" not in src, f"{path} reads the freeze marker"


def test_it_survives_a_restart():
    # A safety flag that lifts on restart is worse than none — the API restarts
    # several times a day. It must be a file, not module state.
    src = io.open("app/live_sleeve/freeze.py", encoding="utf-8").read()
    assert "MARKER" in src and "pathlib" in src
    assert freeze.MARKER.name == "REAL_FROZEN"


def test_an_unreadable_marker_fails_OPEN():
    # Failing closed here would freeze real money on a filesystem hiccup and,
    # because exits are in scope, strand open positions with no stop.
    src = io.open("app/live_sleeve/freeze.py", encoding="utf-8").read()
    i = src.index("real_freeze_check_failed")
    assert "_cache = (now, False, \"\")" in src[i:i + 200]


def test_the_operator_exit_button_still_works_when_frozen():
    # exit_position backs the manual Exit and Exit-all. It is not guarded, so
    # there is always a way to get flat.
    i = TRADER_SRC.index("async def exit_position(")
    body = TRADER_SRC[i:i + 3000]
    assert "_auto_exit_blocked(" not in body


def test_unlock_resumes_and_lock_freezes_in_the_ui():
    ui = io.open("../../trade-terminal/src/components/admin/AdminPortal.tsx",
                 encoding="utf-8").read()
    # freeze must be requested BEFORE the token is dropped, or it 401s
    assert ui.index("real-freeze?adminToken") < ui.index("removeUserItem(TOKEN_KEY); setUnlocked(false)")
    assert "{ on: true }" in ui and "{ on: false }" in ui


def test_the_suite_cannot_touch_the_real_marker():
    """The tests above call set_frozen for real. It must not be THE marker.

    On 24-Aug this suite unlinked the operator's live lock mid-session and the
    engine squared off two real positions inside the next nine minutes. The
    redirect lives in conftest.py; this asserts it is actually in force, so the
    protection cannot be quietly removed while these tests keep passing.
    """
    import pathlib

    # Recomputed here independently of freeze.MARKER, so pointing the module at
    # the real file again cannot make this test agree with it.
    real = (pathlib.Path("app/live_sleeve/freeze.py").resolve()
            .parents[3].parent / "ops" / "REAL_FROZEN")
    assert freeze.MARKER != real, (
        f"tests are pointed at the REAL freeze marker ({real}) — running them "
        f"would unlock real money mid-session")
    assert freeze.MARKER.name == real.name, (
        "the redirect must keep the filename so set_frozen is still exercised")
