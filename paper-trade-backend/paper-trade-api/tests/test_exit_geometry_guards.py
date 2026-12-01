"""The stop ceiling and the partial-booking premise (2026-08-14).

These lock the invariant that cost -Rs 137,907 in SL_HIT over 14 days: a wide
stop is only legitimate while the mechanism that justifies it is running. The
failure was silent, so the tests assert on the RESOLVED numbers, not on config.
"""
from unittest.mock import AsyncMock, patch

import pytest

from app.services import monitor


def _profile(**kw):
    return AsyncMock(return_value=kw)


@pytest.fixture(autouse=True)
def _no_experiment(request):
    """These guards describe the PERMANENT resolution rules. The flat-exit
    experiment (2026-08-14, one week) deliberately overrides all of them, so it
    is switched off here — otherwise a temporary overlay would look like the
    guards had been removed, and they would stop protecting anything the day it
    expires."""
    if request.node.get_closest_marker("real_experiment"):
        # This test is ABOUT exit_experiment.active, so it must see the real one.
        yield
        return
    with patch("app.services.exit_experiment.active", return_value=False):
        yield


@pytest.mark.asyncio
async def test_inherited_sl_is_capped():
    """DEFAULTS hands out 30%; nothing unreviewed may ride that wide."""
    with patch("app.repositories.users.get_profile", _profile()):
        cfg = await monitor._pcts("U1", segment=None, generator=None)
    assert cfg["slPct"] * 100 <= monitor.MAX_INHERITED_SL_PCT


@pytest.mark.asyncio
async def test_profile_cannot_exceed_the_cap():
    """A user profile is an inherited path too — it does not get to set 40%."""
    with patch("app.repositories.users.get_profile", _profile(slPct=40)):
        cfg = await monitor._pcts("U1", segment=None, generator=None)
    assert cfg["slPct"] * 100 == pytest.approx(monitor.MAX_INHERITED_SL_PCT)


@pytest.mark.asyncio
async def test_reviewed_generator_override_is_exempt():
    """mcx-momentum keeps its 30% — while its premise holds."""
    with patch("app.repositories.users.get_profile", _profile()):
        cfg = await monitor._pcts("U1", segment="MCX", generator="mcx-momentum")
    assert cfg["partialBookEnabled"] is True
    assert cfg["slPct"] * 100 == pytest.approx(30.0)


@pytest.mark.asyncio
async def test_wide_stop_tightens_when_its_premise_breaks():
    """THE REGRESSION. Switch partial off for mcx-momentum and the 30% stop
    must NOT survive — it collapses to the 8% proven on the bounce book."""
    entry = dict(monitor._GENERATOR_EXITS["mcx-momentum"], partialBook=False)
    with patch.dict(monitor._GENERATOR_EXITS, {"mcx-momentum": entry}), \
            patch("app.repositories.users.get_profile", _profile()):
        cfg = await monitor._pcts("U1", segment="MCX", generator="mcx-momentum")
    assert cfg["partialBookEnabled"] is False
    assert cfg["slPct"] * 100 == pytest.approx(8.0), (
        "a wide stop outlived the mechanism that justified it")


@pytest.mark.asyncio
async def test_bounce_book_keeps_partial_off():
    """The two books must be able to disagree — that is the point."""
    with patch("app.repositories.users.get_profile", _profile()):
        cfg = await monitor._pcts("U1", segment="NFO", generator="bounce-news")
    assert cfg["partialBookEnabled"] == monitor.PARTIAL_BOOK_ENABLED
    assert cfg["slPct"] * 100 == pytest.approx(8.0)


def test_geometry_is_announced_at_startup():
    rows = monitor.announce_geometry()
    mm = next(r for r in rows if r["generator"] == "mcx-momentum")
    assert mm["partial_book"] is True and mm["sl_pct"] == 30.0


# ── the experiment itself ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_experiment_overrides_every_source():
    """While it runs, 8/15 wins over profile, segment, generator map and
    DEFAULTS — that is the point of a controlled week."""
    with patch("app.services.exit_experiment.active", return_value=True), \
            patch("app.repositories.users.get_profile", _profile(slPct=40)):
        cfg = await monitor._pcts("U1", segment="MCX", generator="mcx-momentum")
    assert cfg["slPct"] * 100 == pytest.approx(8.0)
    assert cfg["targetPct"] * 100 == pytest.approx(15.0)
    assert cfg["partialBookEnabled"] is False
    assert cfg["trailActivatePct"] > 10          # unreachable => trail never arms
    assert cfg["breakevenTriggerPct"] > 10       # unreachable => never ratchets


@pytest.mark.real_experiment
def test_experiment_no_longer_self_expires():
    """UPDATED 2026-09-29. This asserted the package expired at END_DATE — the
    self-reverting guard it originally shipped with. That auto-expiry was
    REMOVED BY DECISION on 2026-09-10 after it fired on 26-Aug and cost the
    book ~Rs 96.6k/day until it was noticed; `active()` is now simply
    `d >= START_DATE` and the ladder is permanent on paper.

    The test was left asserting the old behaviour and had been failing ever
    since — a red test nobody trusts is worse than no test, so it now locks the
    CURRENT contract: the package stays on, and END_DATE is inert history.
    """
    from datetime import date, timedelta
    from app.services import exit_experiment as E
    assert E.active(E.START_DATE + timedelta(days=1)) is True
    assert E.active(E.END_DATE) is True, "auto-expiry was removed on purpose"
    assert E.active(date(2027, 1, 1)) is True
    # Before the start it must still be off — the package is not retroactive.
    assert E.active(E.START_DATE - timedelta(days=1)) is False


def test_experiment_rr_is_what_was_intended():
    from app.services import exit_experiment as E
    d = E.describe()
    assert d["rr"] == pytest.approx(1.875)
    assert d["breakevenWinPct"] == pytest.approx(34.8, abs=0.1)


@pytest.mark.real_experiment
def test_ladder_symbols_are_importable_at_module_scope():
    """The tick loop calls exit_experiment.ladder() directly. A function-local
    import inside _pcts() satisfies the type checker and every existing test
    while still raising NameError on the first real tick, which is where the
    risk layer lives. Pin the module attribute, not just the behaviour."""
    from app.services import monitor
    assert monitor.exit_experiment.ladder(100.0, 113.0) is not None
    from app.live_sleeve import trader
    assert trader._exit_exp.ladder(100.0, 113.0) is not None


@pytest.mark.real_experiment
def test_ladder_never_releases_locked_profit():
    """A ratchet must be monotonic in peak — this is what makes it not a trail."""
    from app.services import exit_experiment as E
    last = 0.0
    for peak in range(113, 200, 3):
        r = E.ladder(100.0, float(peak))
        assert r is not None and r[0] >= last, "the locked stop stepped DOWN"
        last = r[0]


def test_proportional_lock_is_off_by_default():
    """It has never governed a real position and must not start by accident.

    The mechanism is built (monitor._update_trailing) but the replay evidence
    is MCX-only at n=108-169, the optimal activation moves with the sample,
    and bounce-news — 64% of the book — has no path coverage yet. Turning this
    on is a decision, not a default.
    """
    import os
    from app.services import monitor as M
    assert M.PROP_LOCK_ACTIVATE_PCT == 0 or os.getenv("ITB_PROP_LOCK_ACTIVATE_PCT"), (
        "the proportional lock armed without an explicit env setting")
    if not os.getenv("ITB_PROP_LOCK_ACTIVATE_PCT"):
        assert M.PROP_LOCK_FRAC == 0


def test_proportional_lock_only_ever_raises_the_stop():
    """A lock that can LOWER a stop widens risk on a winning trade — the exact
    inversion that gave MARUTI a stop above its entry (see fast_peak)."""
    import importlib
    import os
    # Hermetic (2026-11-17): the real local.env now scopes the lock to MCX
    # generators and exempts a control uid. This test pins the ratchet rule
    # itself, so it clears the scope and restores whatever was set before.
    _keys = ("ITB_PROP_LOCK_ACTIVATE_PCT", "ITB_PROP_LOCK_FRAC",
             "ITB_PROP_LOCK_GENS", "ITB_PROP_LOCK_EXEMPT_UIDS")
    _saved = {k: os.environ.get(k) for k in _keys}
    os.environ["ITB_PROP_LOCK_ACTIVATE_PCT"] = "3"
    os.environ["ITB_PROP_LOCK_FRAC"] = "0.5"
    os.environ["ITB_PROP_LOCK_GENS"] = ""
    os.environ["ITB_PROP_LOCK_EXEMPT_UIDS"] = ""
    try:
        from app.services import monitor as M
        importlib.reload(M)
        cfg = {"slPct": 0.08, "targetPct": 0.50, "trailActivatePct": 0.10,
               "trailFloorPct": 0.05, "trailBufferPct": 0.10,
               "trailTargetBufferPct": 0.10, "breakevenTriggerPct": 0.06,
               "breakevenLockPct": 0.01}
        # Peak +10% ⇒ lock half of it ⇒ stop must move to entry*1.05, never down.
        t = {"symbol": "X", "entry": 100.0, "sl": 92.0, "target": 150.0,
             "trailActive": False, "trailSL": 0.0, "trailTargetActive": False,
             "peakLTP": 110.0}
        M._update_trailing(t, 110.0, cfg)
        assert t["sl"] >= 92.0, "the lock lowered an existing stop"
        assert abs(t["sl"] - 105.0) < 0.01, f"expected 105.0, got {t['sl']}"

        # An already-higher stop must survive a smaller computed lock.
        t2 = dict(t, sl=108.0, peakLTP=110.0)
        M._update_trailing(t2, 110.0, cfg)
        assert t2["sl"] >= 108.0, "a higher existing stop was reduced"
    finally:
        for k, v in _saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        from app.services import monitor as M2
        importlib.reload(M2)
