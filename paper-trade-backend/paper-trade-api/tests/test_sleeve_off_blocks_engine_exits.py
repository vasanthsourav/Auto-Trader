"""Sleeve OFF means the engine places NO real order on that account.

Operator directive 2026-08-24 — "yes should sleeve-off also ignore an
operator-set SL" — answering the report that AB10002, off since 21-Aug, still
sold: 100 SELLs on an adopted NIFTY26AUG24250PE carrying an operator sl of
55.00, 09:19 to 10:51, every one rejected by the broker for margin. The broker
refused what the kill switch should have.

This supersedes the 2026-08-13 carve-out, which kept honouring an operator-set
level with the sleeve off. The scope has a cost, stated wherever the switch
appears: an open position on an OFF account has no stop and carries overnight.
These tests pin the scope so it cannot narrow back into "entries only", and so
the operator's own Exit button never gets swept up in it.
"""
from __future__ import annotations

import io
import re

from app.live_sleeve import freeze, trader

TRADER_SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()


def _clean():
    freeze.set_frozen(False)


def test_sleeve_off_blocks_an_engine_exit():
    _clean()
    assert trader._auto_exit_blocked("U", "S", "SL_HIT", sleeve_off=True) is True
    assert trader._auto_exit_blocked("U", "S", "SL_HIT", sleeve_off=False) is False
    # None = "the caller does not know" and must block nothing, or a call site
    # that forgot to pass it would silently abandon that account's stops.
    assert trader._auto_exit_blocked("U", "S", "SL_HIT") is False


def test_every_engine_exit_path_passes_the_sleeve():
    """The guard only bites where it is told the sleeve state.

    A new engine-initiated exit that calls _auto_exit_blocked without
    `sleeve_off` would place real orders on a switched-off account — exactly the
    24-Aug defect, reintroduced. Every call site must pass it; the definition
    itself is the only line allowed not to.
    """
    calls = [m for m in re.finditer(r"_auto_exit_blocked\(", TRADER_SRC)]
    sites = [m for m in calls
             if not TRADER_SRC[:m.start()].rstrip().endswith("def")]
    assert len(sites) >= 3, "expected the partial, main-exit and stale-sweep guards"
    for m in sites:
        frag = TRADER_SRC[m.start():m.start() + 320]
        assert "sleeve_off=" in frag.split("):")[0], \
            f"call site at offset {m.start()} does not pass sleeve_off"


def test_the_eod_squareoff_is_in_scope():
    """OFF stops the 15:10 square-off too — the operator accepted the carry."""
    i = TRADER_SRC.index('hit = "EOD_SQUAREOFF"')
    j = TRADER_SRC.index("if _auto_exit_blocked(uid, sym, hit,")
    assert i < j, "EOD_SQUAREOFF must be decided before the suppression guard"


def test_the_stale_sweep_reads_the_sleeve_and_fails_open():
    i = TRADER_SRC.index("async def squareoff_stale(")
    body = TRADER_SRC[i:i + 3000]
    assert "_sleeve_off = not bool((await live_settings.get(uid))" in body
    # An unreadable setting must not strand a prior-day position with no stop.
    k = body.index("stale_squareoff_sleeve_read_failed")
    assert "_sleeve_off = False" in body[k:k + 200]


def test_the_operator_exit_buttons_are_not_gated():
    """exit_position and exit_all are the OPERATOR acting, not the engine.

    Gating them would leave an OFF account with no way to get flat at all.
    """
    for fn in ("async def exit_position(", "async def exit_all("):
        i = TRADER_SRC.index(fn)
        body = TRADER_SRC[i:i + 3000]
        assert "_auto_exit_blocked(" not in body, f"{fn} must stay ungated"


def test_the_suppression_log_is_per_account():
    """Two accounts holding the same contract must each be reported.

    AB10002 and AB10001 both held LT26AUG4100CE on 24-Aug. A throttle keyed on
    the symbol alone reports one of them and leaves the other's unmanaged
    position invisible.
    """
    assert "_auto_exit_log: dict[tuple[str, str], float]" in TRADER_SRC
    assert "_auto_exit_log.get((uid, sym), 0.0)" in TRADER_SRC


def test_the_row_filter_still_lets_adopted_rows_reach_reconciliation():
    """The block is at the ORDER, not at the row filter — deliberately.

    Dropping a row from `positions` also drops it from the external-close
    detector, which is how phantom open positions were created on 08-12. So
    _has_explicit must keep its `not` (rows WITH an operator level still flow
    through the loop) and the refusal must happen at the order instead.
    """
    i = TRADER_SRC.index("_skipped_adopted = [p for p in positions")
    frag = TRADER_SRC[i:i + 400]
    assert "and not _has_explicit(p)" in frag


def test_every_real_order_in_the_sleeve_is_gated():
    """No path may place a real order on an OFF account. Enumerate them all.

    "OFF means the engine places no real order" is only true if EVERY placement
    site is covered, and this codebase has already been bitten by the gap: the
    daily cap "lived ONLY in trader.preflight" while other paths called
    place_live directly (execute.py, 10-Aug — AB10001 blew through its cap).

    So every call to place_live / place_order_with_product_fallback in trader.py
    must be one of exactly three things:
      * an ENTRY whose function runs preflight() first (preflight returns
        ok=False with "live sleeve OFF (kill switch)");
      * an ENGINE EXIT guarded by _auto_exit_blocked(..., sleeve_off=...);
      * exit_position, the OPERATOR's own Exit / Exit-all, ungated by design.
    A new one that is none of those fails here rather than in the order book.
    """
    import ast

    tree = ast.parse(TRADER_SRC)
    funcs = [n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]

    def _calls(fn: ast.AST) -> set[str]:
        out = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Call):
                f = n.func
                out.add(f.attr if isinstance(f, ast.Attribute) else
                        getattr(f, "id", ""))
        return out

    PLACERS = {"place_live", "place_order_with_product_fallback"}
    OPERATOR_OWNED = {"exit_position"}          # backs Exit and Exit-all
    unguarded = []
    for fn in funcs:
        called = _calls(fn)
        if not (PLACERS & called):
            continue
        if fn.name in OPERATOR_OWNED:
            continue
        if "preflight" in called:               # entry path
            continue
        if "_auto_exit_blocked" in called:      # engine exit path
            continue
        unguarded.append(f"{fn.name}() at line {fn.lineno}")
    assert not unguarded, (
        "these place real orders with no sleeve gate: " + ", ".join(unguarded))
