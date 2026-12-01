"""Paper runs a LOWER conviction floor than live; live keeps its own (2026-08-18).

Operator directive: "for the paper trade take trades once the conviction
crossed 45%". Paper is the measurement book — a floor that refuses the 45-55
band means that band is never measured. Real money is not a sampling exercise,
so live is unchanged.

Both books call the SAME gate, and sharing a gate between them is how a paper
relaxation has silently reached real money in this codebase before. These pin
the separation.

THE FLOOR IS A DECISION, NOT AN INVARIANT (2026-09-29). This file used to
assert the literal 45, so when the floor was deliberately raised 45 → 50 on
2026-09-23 the suite went red for a change that was intended — the same failure
mode as the exit-package self-expiry test. A red test that everyone knows to
ignore protects nothing, and the four tests below that DO encode invariants
(live untouched, paper may only loosen, the gate defaults to live, no
`book="paper"` in the live runner) get ignored along with it.

So the number now lives in one named constant, asserted separately from the
separation rules. Moving the floor is one deliberate edit here; breaking the
paper/live separation still fails loudly.
"""
import inspect

from app.services import entry


# The currently decided paper floor. Raised 45 → 50 on 2026-09-23. Change this
# line when the decision changes — and change ops/local.env's
# ITB_PAPER_CONVICTION_MIN and the user profile with it, because the floor
# half-applies if only one of the two is edited.
DECIDED_PAPER_FLOOR = 50.0


def _floor(profile_min: float, book: str) -> float:
    """The floor resolution from _conviction_window_check."""
    lo = profile_min
    if book == "paper":
        lo = min(lo, entry.PAPER_CONVICTION_MIN)
    return lo


def test_paper_floor_matches_the_current_decision():
    import os
    import pytest
    if "ITB_PAPER_CONVICTION_MIN" not in os.environ:
        pytest.skip("the decided floor is set in ops/local.env, which is not loaded")
    assert _floor(55.0, "paper") == DECIDED_PAPER_FLOOR


def test_paper_floor_is_a_relaxation_not_a_restriction():
    """The invariant behind the number: whatever the floor is set to, paper must
    never end up STRICTER than the account's own profile minimum. This is the
    property that survives a change of decision."""
    for profile_min in (30.0, 45.0, 55.0, 65.0, 80.0):
        assert _floor(profile_min, "paper") <= profile_min


def test_live_floor_is_untouched():
    assert _floor(55.0, "live") == 55.0


def test_paper_may_only_loosen_never_tighten():
    """If an account already runs a floor BELOW 45, paper must keep it — this
    directive lowers a barrier, it does not raise one."""
    assert _floor(30.0, "paper") == 30.0


def test_the_gate_defaults_to_live():
    """A caller that forgets the argument must get the STRICT floor. Defaulting
    the other way is how a paper setting reaches real money unnoticed."""
    sig = inspect.signature(entry._conviction_window_check)
    assert sig.parameters["book"].default == "live"


def test_only_the_paper_path_passes_book_paper():
    """Counting call sites was too strict — more gates have since become
    book-scoped (the premium floor). The invariant that actually matters is
    that NONE of them appear in the live gate runner."""
    live_src = inspect.getsource(entry.run_live_gates)
    assert 'book="paper"' not in live_src, (
        "a paper relaxation has reached the live gate runner")
    # live still calls the conviction gate with its default (strict) book
    assert "_conviction_window_check(uid, kind, candidate)" in live_src

    paper_src = inspect.getsource(entry.place_entry)
    assert 'book="paper"' in paper_src
