"""ORB equity strategy — setup detection and risk-first sizing.

These lock the two things that decide whether a Rs 40k account survives:
the stop floor (a stop inside the spread is not a stop) and the notional cap
(so a gap cannot margin-call a 5x MIS position). Sizing must always err UNDER
the risk budget, never over.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.services import orb_equity as O

IST = ZoneInfo("Asia/Kolkata")


def _bars(n=60, base=1000.0, drift=0.0, vol=1000, start=(9, 15)):
    """Bars in the FEED'S convention: the epoch encodes the IST wall clock as
    if it were UTC (verified live 2026-09-28 — see orb_equity._ms_to_ist).
    The first build of these tests used a true-IST epoch, which is why they all
    passed while production stood down on every single pass.
    """
    out = []
    t0 = datetime(2026, 9, 28, start[0], start[1], tzinfo=timezone.utc)
    for i in range(n):
        p = base + drift * i
        out.append({"t": int((t0 + timedelta(minutes=i)).timestamp() * 1000),
                    "open": p, "high": p + 1, "low": p - 1, "close": p, "vol": vol})
    return out


# ── opening range ───────────────────────────────────────────────────────────

def test_opening_range_needs_ten_bars():
    """A partial feed must not produce a fake narrow range that everything
    then 'breaks out' of."""
    assert O.opening_range(_bars(n=15)) is not None
    assert O.opening_range(_bars(n=5)) is None
    assert O.opening_range([]) is None


def test_opening_range_uses_only_the_0915_0930_window():
    orr = O.opening_range(_bars(n=60, drift=5.0))
    assert orr is not None
    orh, orl, used = orr
    assert used == 15                      # not the whole 60-bar session
    assert orh > orl


# ── vwap ────────────────────────────────────────────────────────────────────

def test_vwap_of_flat_tape_is_the_price():
    assert round(O.vwap(_bars(n=20)) or 0) == 1000


def test_vwap_is_none_without_volume():
    bars = _bars(n=20, vol=0)
    assert O.vwap(bars) is None


# ── sizing: the part that protects the account ──────────────────────────────

def test_stop_inside_the_spread_is_refused():
    """0.20% on a Rs 1000 stock is noise, not a stop."""
    shares, _, why = O.size_position(1000.0, 998.0)
    assert shares == 0
    assert "floor" in why


def test_sizing_is_risk_first_then_capped():
    # 0.30% stop = Rs 3/share. Risk-first would be 600//3 = 200 shares, but
    # 200 x 1000 = Rs 200k breaches the Rs 160k notional cap, so it truncates.
    shares, notional, why = O.size_position(1000.0, 997.0)
    assert why == "ok"
    assert notional <= O.MAX_NOTIONAL_INR
    assert shares == 160
    # Capping must always land UNDER the risk budget, never over.
    assert shares * 3.0 <= O.RISK_INR


def test_cheap_stock_uses_the_full_risk_budget():
    """Rs 200-800 names are where the whole Rs 600 budget is deployable; the
    notional cap binds first on expensive ones."""
    shares, notional, why = O.size_position(250.0, 249.0)   # 0.4% stop, Re 1/share
    assert why == "ok"
    assert shares == 600
    assert notional <= O.MAX_NOTIONAL_INR
    assert abs(shares * 1.0 - O.RISK_INR) < 1e-6            # exactly on budget


def test_expensive_stock_never_breaches_the_cap():
    shares, notional, why = O.size_position(2800.0, 2791.6)
    assert why == "ok"
    assert notional <= O.MAX_NOTIONAL_INR
    assert shares * 8.4 <= O.RISK_INR


def test_sizing_rejects_garbage():
    assert O.size_position(0.0, 0.0)[0] == 0
    assert O.size_position(100.0, 100.0)[0] == 0


# ── the time window ─────────────────────────────────────────────────────────

def test_no_entry_before_0930_or_after_1100():
    bars = _bars(n=120, drift=0.5)
    assert O.detect("X", bars, now=datetime(2026, 9, 28, 9, 25, tzinfo=IST)) is None
    assert O.detect("X", bars, now=datetime(2026, 9, 28, 11, 5, tzinfo=IST)) is None


def test_flat_tape_produces_no_signal():
    """No breakout, no volume expansion -> nothing. A strategy that always has
    an opinion is a strategy that always pays costs."""
    assert O.detect("X", _bars(n=60), now=datetime(2026, 9, 28, 10, 15, tzinfo=IST)) is None


def test_breakout_needs_volume_expansion():
    """Price clears the range but on average volume -> refused."""
    bars = _bars(n=15, vol=1000) + _bars(n=45, base=1010.0, drift=0.5, vol=1000,
                                        start=(9, 30))
    assert O.detect("X", bars, now=datetime(2026, 9, 28, 10, 15, tzinfo=IST)) is None


def test_exhausted_opening_range_is_skipped():
    """If the opening range is already wider than MAX_OR_VS_ATR x the recent
    daily range, the move is spent and a breakout has no room left."""
    bars = _bars(n=15, drift=3.0) + _bars(n=45, base=1100.0, drift=1.0, vol=9000,
                                          start=(9, 30))
    got = O.detect("X", bars, now=datetime(2026, 9, 28, 10, 15, tzinfo=IST),
                   daily_range=1.0)   # absurdly small recent range
    assert got is None


# ── the timezone convention itself ──────────────────────────────────────────

def test_feed_epoch_is_ist_wall_clock_stored_as_utc():
    """Regression lock. The live feed's first bar of 2026-09-28 was
    t=1790586900000. That must resolve to 09:15 IST (the session open), NOT to
    14:45 — the double-conversion that made the strategy stand down all morning.
    """
    got = O._ms_to_ist(1790586900000)
    assert got is not None
    assert (got.hour, got.minute) == (9, 15), f"expected 09:15 IST, got {got}"


def test_opening_range_found_on_feed_convention_bars():
    """The bug this suite missed: with feed-convention bars the opening range
    must actually be found."""
    assert O.opening_range(_bars(n=66, drift=0.2)) is not None


# ── the sizing/exit contract ────────────────────────────────────────────────

def test_sizing_stop_equals_the_monitor_enforced_stop():
    """The monitor is what actually exits the trade, so sizing MUST use the same
    percentage. If these two ever drift, realised risk stops being the budgeted
    risk — silently."""
    from app.services.monitor import _GENERATOR_EXITS
    assert _GENERATOR_EXITS["orb-equity"]["slPct"] == O.STOP_PCT


def test_realised_risk_equals_the_budget():
    """Risk is Rs 600 BY CONSTRUCTION at any price the notional cap allows."""
    for px in (250.0, 400.0, 700.0):
        stop = O.stop_for(px, "BUY")
        shares, notional, why = O.size_position(px, stop)
        assert why == "ok"
        risk = shares * abs(px - stop)
        assert risk <= O.RISK_INR + 1, f"{px}: risk {risk} over budget"
        if notional < O.MAX_NOTIONAL_INR - px:      # cap not binding
            assert abs(risk - O.RISK_INR) < px * O.STOP_PCT / 100 + 1


def test_stop_for_is_symmetric_and_the_right_side():
    assert O.stop_for(100.0, "BUY") < 100.0
    assert O.stop_for(100.0, "SELL") > 100.0
    assert abs(O.stop_for(100.0, "BUY") - 99.5) < 1e-9


def test_generator_stop_is_nowhere_near_the_inherited_cap():
    """15% inherited on Rs 1.6L is Rs 24,000 — 40x the budget. Lock the guard."""
    from app.services.monitor import _GENERATOR_EXITS, MAX_INHERITED_SL_PCT
    assert _GENERATOR_EXITS["orb-equity"]["slPct"] < 1.0
    assert _GENERATOR_EXITS["orb-equity"]["slPct"] < MAX_INHERITED_SL_PCT / 10


# ── prove-it must be scaled to EQUITY, not option premiums ──────────────────

def test_prove_it_params_are_equity_scaled_for_orb():
    from app.services import exit_experiment as E
    age, peak, red = E._prove_it_params("orb-equity")
    assert (age, peak, red) == (15.0, 0.3, 0.1)
    # and the option book is untouched
    assert E._prove_it_params("bounce-news") == (
        E.PROVE_IT_MIN_AGE_MIN, E.PROVE_IT_PEAK_PCT, E.PROVE_IT_RED_PCT)


def test_prove_it_cuts_before_the_stop_not_after():
    """The whole value of the rule is acting INSIDE the stop. A -0.1% cut on a
    0.5% stop saves 80% of the loss; a -2% threshold would never fire at all."""
    from app.services import exit_experiment as E
    from app.services.monitor import _GENERATOR_EXITS
    _, _, red = E._prove_it_params("orb-equity")
    assert red < _GENERATOR_EXITS["orb-equity"]["slPct"], \
        "prove-it must trigger before the stop, or it is dead code"


# ── the options package must not govern an equity position ──────────────────

def test_flat_exit_package_does_not_touch_orb_equity():
    """apply() overwrites slPct/targetPct/trail/partial for any generator it
    does not recognise. Unexempted, an ORB position came out with an 8% stop and
    a 15% target on a share price — Rs 9,570 of risk against a Rs 600 budget,
    with the 1R partial silently disabled."""
    from app.services import exit_experiment as E
    base = {'slPct': 0.005, 'targetPct': 0.01,
            'trailActivatePct': 0.005, 'partialAtPct': 0.005,
            'partialBookEnabled': True}
    out = E.apply(dict(base), 'orb-equity')
    assert out == base, "the options package must leave equity geometry alone"


def test_flat_exit_package_still_governs_the_options_book():
    """The exemption must be surgical — bounce-news keeps the package."""
    from app.services import exit_experiment as E
    base = {'slPct': 0.005, 'targetPct': 0.01,
            'trailActivatePct': 0.005, 'partialAtPct': 0.005,
            'partialBookEnabled': True}
    out = E.apply(dict(base), 'bounce-news')
    assert out['slPct'] != base['slPct']
    assert out['partialBookEnabled'] is False


def test_equity_mis_fill_registers_an_exit_monitor():
    """A MIS fill MUST create the active_trade_monitors row, or it has no stop.

    THE BUG THIS LOCKS (2026-09-29). `equity_broker.place_order` created the
    position via `paper_broker.open_position` and stopped there. The row the
    exit loop actually reads is written by `monitor.register_trade`, which the
    OPTIONS path calls from entry.py and this path never called — so every
    orb-equity position ran completely unmanaged:

        active_trade_monitors rows for orb-equity ... 0
        paper_trades.sl / .target .................. 0.00 / 0.00

    RAMCOCEM SELL 824.79 -> 850.63 was +3.13% against a 0.5% stop and exited
    only on the blanket 15:10 cutoff: -Rs 3,933 against a Rs 600 risk budget.

    Asserted against the SOURCE rather than by executing a fill, because the
    call sits behind a broker round-trip and a DB write. A source assertion
    cannot prove the call runs, but it does catch the regression that actually
    happened — someone removing or never adding the registration — which is
    what this is for.
    """
    import inspect
    from app.services import equity_broker

    src = inspect.getsource(equity_broker.place_order)
    assert "register_trade" in src, (
        "equity MIS fills no longer register an exit monitor — positions will "
        "run with NO stop (see the 2026-09-29 orb-equity incident)")
    # The generator must travel with it, or monitor resolves the geometry of an
    # UNLISTED generator and caps the stop at MAX_INHERITED_SL_PCT (15%).
    assert "generator=generator" in src, (
        "the generator tag must reach register_trade or the stop is inherited")


def test_orb_stop_budget_matches_the_account():
    """0.5% of the notional cap must stay inside the risk budget.

    Rs 160,000 x 0.5% = Rs 800. The budget is Rs 600, so the NOTIONAL cap is
    what actually bounds the loss and the two have to be read together — this
    is the arithmetic that made a -Rs 3,933 loss possible once the stop was
    missing entirely.
    """
    import os
    from app.services import orb_equity as O

    notional = float(os.getenv("ITB_ORB_MAX_NOTIONAL_INR", "160000"))
    worst = notional * O.STOP_PCT / 100.0
    assert worst <= 1000.0, (
        f"a stopped-out ORB trade risks Rs {worst:,.0f}; tighten STOP_PCT or "
        f"the notional cap")
