"""Paper has no re-entry cooldowns; live keeps all three (2026-08-18).

Operator directive: "for paper trade there should not be cool off period,
consecutive losses anything."

These gates are triggered BY losses, so on a measurement book they suppress
sampling exactly where the book is losing — the region most in need of data. On
18-Aug, 6 of 8 eligible candidates were refused by them while the flat-exit
experiment was mid-week and starved of samples.
"""
import inspect

from app.services import entry


def test_paper_skips_cooldowns():
    assert entry._cooldowns_apply("paper") is False


def test_live_keeps_them():
    assert entry._cooldowns_apply("live") is True


def test_unknown_book_is_treated_as_strict():
    """Anything that is not explicitly paper must keep the guards. Defaulting
    the other way is how a paper relaxation reaches real money unnoticed."""
    assert entry._cooldowns_apply("") is True
    assert entry._cooldowns_apply("mirror") is True


def test_the_switch_can_be_turned_off():
    """A risk relaxation must be revocable without a deploy."""
    old = entry.PAPER_NO_COOLDOWNS
    try:
        entry.PAPER_NO_COOLDOWNS = False
        assert entry._cooldowns_apply("paper") is True
    finally:
        entry.PAPER_NO_COOLDOWNS = old


def test_all_three_gates_are_guarded_on_the_paper_path():
    src = inspect.getsource(entry)
    for gate in ('_check_consec_sl_cooldown', '_check_recent_stopout'):
        assert f'if _cooldowns_apply("paper"):' in src, f"{gate} not guarded"
    # the same-symbol cooldown guards itself from its own `book` argument
    assert 'if not _cooldowns_apply(book):' in src


def test_live_gate_runner_still_calls_them():
    """run_live_gates must be untouched — real money keeps every guard."""
    src = inspect.getsource(entry.run_live_gates)
    assert "_cooldowns_apply" not in src
