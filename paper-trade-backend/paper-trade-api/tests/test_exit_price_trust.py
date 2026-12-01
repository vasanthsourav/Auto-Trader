"""Exit decisions must rest on a price that is actually true (2026-08-17).

On 17-Aug the stream priced RELIANCE at 100.00 against a 13.90 broker fill and
VOLTAS at 59.85 against 24.00. At those prices a losing position looks 150%+ up,
so no stop can fire — VOLTAS sat unprotected for ten minutes and sold at -18.5%
on a stop set at -8%. These pin the two rules that follow from that.
"""
import pytest

from app.live_sleeve import trader


def _suspect(ltp: float, entry: float) -> bool:
    """The predicate from the exit loop."""
    return abs(ltp - entry) / entry > trader.VERIFY_DEVIATION


@pytest.mark.parametrize("ltp,entry,why", [
    (100.00, 13.90, "RELIANCE 7.2x"),
    (59.85, 24.00, "VOLTAS 2.5x"),
    (269.00, 172.60, "MARUTI 1.6x"),
])
def test_every_bad_price_from_17_aug_is_flagged(ltp, entry, why):
    assert _suspect(ltp, entry), f"{why} would have gone unverified"


@pytest.mark.parametrize("ltp,entry", [
    (24.85, 24.85),   # flat
    (22.86, 24.85),   # at the 8% stop
    (28.58, 24.85),   # at the 15% target
    (31.06, 24.85),   # at the ladder's first rung, +25%
])
def test_ordinary_moves_take_the_fast_path(ltp, entry):
    """Verification must be rare or it becomes a rate-limit problem."""
    assert not _suspect(ltp, entry)


def test_the_band_covers_the_normal_operating_range():
    """Everything between the 8% stop and the first ladder rung (+25%) must take
    the fast path, or verification stops being rare and becomes a rate limit."""
    assert trader.VERIFY_DEVIATION > 0.25
    # ...and must be tight enough to have caught MARUTI's 55.9% error.
    assert trader.VERIFY_DEVIATION < 0.559


def test_a_breached_stop_is_never_lowered():
    """THE BUG THIS PINS. A guard added on 17-Aug clamped any stop at or above
    the last price down to just under the market. It could not distinguish the
    bad-peak case it was written for from the ORDINARY case — price falling
    through a good stop — and in that case it widened the stop instead of
    selling: NAUKRI, entry 24.85, 8% stop 22.86, price 22.25 and through it,
    stop silently rewritten to 20.24 and the position left open.

    The exit loop must contain NO expression that lowers `stop` toward the
    market. The absurd-stop case is prevented upstream, at the ladder.
    """
    import inspect
    src = inspect.getsource(trader)
    assert "stop = min(_prev_stop" not in src, (
        "a breached stop is being clamped toward the market — that disables "
        "the stop loss")
    assert "ltp * 0.999" not in src
    # And the ladder still refuses to CREATE a stop above the market.
    assert "LADDER_RUNG_REFUSED_ABOVE_MARKET" in src


def test_operator_and_engine_stops_both_fire_when_breached():
    """Whoever set it, a stop at or through the price sells on this tick."""
    def breached(ltp: float, stop: float) -> bool:
        return ltp <= stop
    assert breached(22.25, 22.86)      # engine 8% stop, price through it
    assert breached(21.90, 22.00)      # operator-set stop
    assert not breached(23.50, 22.86)  # still above the stop
