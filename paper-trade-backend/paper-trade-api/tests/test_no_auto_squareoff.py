"""While ITB_LIVE_AUTO_EXIT=0 the engine must not close a real position.

Operator directive 2026-08-20: "dont square off any positions as i am going to
take real trade now". Every path where the ENGINE decides to close real money
must consult the guard; the paths where the OPERATOR decides must not, or there
would be no way to get flat at all.
"""
from __future__ import annotations

import io
import re

SRC = io.open("app/live_sleeve/trader.py", encoding="utf-8").read()


# `exit_monitor` defines a nested `async def _env_for(...)`, so "the last
# async def before this offset" names the helper, not the enclosing function.
# Assert on the invariant instead: every real-order site is guarded EXCEPT the
# operator's own. That is robust to nesting and is the property that matters.
_OPERATOR_SITES = {"exit_position"}


def _fn_at(idx: int) -> str:
    """Nearest enclosing async def name (may be a nested helper)."""
    return re.findall(r"async def (\w+)\(", SRC[:idx])[-1]


def _guarded_calls():
    """(enclosing function, is_guarded) for every real order placed here."""
    out = []
    for m in re.finditer(r"await execute\.place_order_with_product_fallback\(", SRC):
        before = SRC[max(0, m.start() - 500):m.start()]
        out.append((_fn_at(m.start()), "_auto_exit_blocked(" in before))
    return out


def test_every_engine_site_is_guarded():
    unguarded = [fn for fn, guarded in _guarded_calls()
                 if not guarded and fn not in _OPERATOR_SITES]
    assert not unguarded, (
        f"these can still square off real money unguarded: {unguarded}")


def test_the_expected_number_of_engine_sites_exist():
    # partial book + full SL/target/trail (both inside exit_monitor) + the
    # stale sweep. If a fourth engine exit appears, this fails so it gets a
    # guard rather than silently bypassing the switch.
    engine = [fn for fn, _ in _guarded_calls() if fn not in _OPERATOR_SITES]
    assert len(engine) == 3, f"engine exit sites changed: {engine}"


def test_operator_paths_are_NOT_guarded():
    # exit_position backs both the manual Exit button and Exit-all. Gating it
    # would leave no way to close a position by hand.
    for fn, guarded in _guarded_calls():
        if fn == "exit_position":
            assert not guarded, "the operator's own Exit button is being blocked"


def test_the_flag_defaults_to_ON():
    # Absent the env var the engine must protect positions as normal — this
    # switch has to be opted INTO, never inherited by accident.
    assert 'os.getenv("ITB_LIVE_AUTO_EXIT", "1") == "1"' in SRC


def test_the_suppression_is_logged_with_what_would_have_fired():
    i = SRC.index("LIVE_AUTO_EXIT_SUPPRESSED")
    frag = SRC[i:i + 500]
    assert "would_have_exited_for=reason" in frag, (
        "a suppressed stop must say which level it declined to act on")


def test_the_log_is_throttled():
    # The exit loop runs every second; unthrottled this buries its own warning.
    # Bounded by the next top-level def rather than a character count, so
    # adding to the function body cannot silently move the assertion off it.
    i = SRC.index("def _auto_exit_blocked")
    j = SRC.index("\nasync def ", i)
    frag = SRC[i:j]
    assert "> 60" in frag, "the suppression log is no longer throttled"
    # Keyed by (account, symbol) since 2026-08-24 — two accounts holding the
    # same contract must not share one throttle and hide each other.
    assert "_auto_exit_log[(uid, sym)]" in frag
