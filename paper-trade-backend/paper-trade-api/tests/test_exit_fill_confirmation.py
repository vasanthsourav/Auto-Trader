"""A square-off is closed only when the position has actually LEFT the account.

Samco returns `status: "Order Placed Successfully"` on the same response as
`reason: "Required margin exceeds available margin"`, so acceptance proves
almost nothing. Closing on acceptance made our book disagree with the broker on
17-Aug: AUBANK was marked CLOSED at 11:53:47, never filled, and the reconcile
sweep re-adopted it seconds later as a fresh row — the phantom-position churn
seen from the other end.
"""
import inspect

from app.live_sleeve import trader


def _filled(qty_sent: int, still_held: int) -> bool:
    """The predicate from the exit path."""
    return still_held < qty_sent


def test_position_still_held_means_not_filled():
    assert not _filled(1000, 1000), "broker still holds it — the exit did not complete"


def test_position_gone_means_filled():
    assert _filled(1000, 0)


def test_partial_fill_counts_as_progress():
    """A partial reduces the holding, so the row must not be treated as stuck."""
    assert _filled(1000, 400)


def test_close_is_gated_on_the_fill_not_the_acceptance():
    src = inspect.getsource(trader)
    assert "if res.get(\"ok\") and _filled:" in src, (
        "the row is being closed on acceptance rather than on a confirmed fill")
    assert "LIVE_EXIT_ACCEPTED_BUT_NOT_FILLED" in src


def test_an_unconfirmable_check_does_not_strand_the_row():
    """If the broker cannot be read, assume filled — the reconcile sweep will
    re-adopt if that was wrong. Leaving rows open on a read failure would strand
    them silently, which is the worse failure."""
    src = inspect.getsource(trader)
    assert "exit_fill_check_failed" in src
    assert "_filled = True" in src
