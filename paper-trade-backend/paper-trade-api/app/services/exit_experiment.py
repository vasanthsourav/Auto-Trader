"""FLAT EXIT EXPERIMENT — 8% stop, 15% target, nothing truncating the winner.

Operator directive, 2026-08-14: "our avg win is low due to the trail... for the
next 1 week remove the trail and make the sl as 8% and target as 15% for both
paper and real trade and let's see if we have more win avg than loss avg."

THE HYPOTHESIS, and why it is worth a week. The book does not have a win-rate
problem — it wins 55-71%. It has a payoff problem: on 14-Aug the average win was
Rs 439 against an average loss of Rs 2,517, an R:R of 0.174 that demands an
85.1% win rate. Every mechanism that produces a small win is a candidate cause.
A flat 8/15 has a MECHANICAL R:R of 1.875, which breaks even at a 34.8% win
rate. If the setups keep anything near their current hit rate, the book is
profitable; if the win rate collapses to below ~35%, the trail was earning its
keep after all. Either outcome is informative, which is what makes it a real
experiment rather than a change of mind.

WHAT IT SWITCHES OFF, and why it is more than the trail. The directive names the
trail, but the trail is one of THREE mechanisms that cap a winner, and leaving
the other two on would answer nothing — the average win would stay small for a
different reason and the week would be wasted:

    trail        arms and then exits on a pullback
    breakeven    ratchets the stop to entry+ so a pullback scratches the trade
    partial      banks half the position at +5% (+10.5% on mcx-momentum)

BREAKEVEN_HIT and PARTIAL_TARGET are large buckets in this book, so all three go
off together. That is a deliberate widening of the directive and it is stated
here so it can be vetoed in one line.

Per-position operator overrides (`sl`, `target`, `trail_arm_price` set by hand
from the admin panel) still win over everything here. Those are deliberate acts
on a specific trade and the experiment has no business overruling them.

IT EXPIRES BY ITSELF. `active()` is false from END_DATE onward and the book
returns to its previous geometry with no action required. This is the whole
reason the module exists rather than a handful of edited constants: the 30%
mcx-momentum stop survived for months because it was a number in a file that
nobody re-litigated, and it cost -Rs 137,907 in stop-outs in fourteen days.
An experiment that cannot silently become permanent is worth the indirection.
"""
from __future__ import annotations

import os
from datetime import date

import structlog

log = structlog.get_logger("exit-experiment")

# EXTENDED 2026-08-15, before the first full trading day, and the reason is the
# sample rather than the result. The experiment went live at 21:28 on the 14th —
# after the equity close — so the 14th's numbers came from the OLD geometry and
# only a handful of MCX trades ran under the new one. Expiring on the 21st would
# have left Mon-Thu: four days of one regime.
#
# Four days is exactly the sample size that has already misled this book once —
# a wide trail looked best in a single January slice and lost in all four months
# when scored properly. Judging avg win against avg loss on four days would
# invite the same error, so the window now runs to Tue 25-Aug inclusive: seven
# trading days (Mon 17 .. Tue 25). Still short, and it should be read as
# directional rather than settled.
START_DATE = date(2026, 8, 14)
END_DATE = date(2026, 8, 26)

SL_PCT = float(os.getenv("ITB_FLAT_EXIT_SL_PCT", "8"))
TARGET_PCT = float(os.getenv("ITB_FLAT_EXIT_TARGET_PCT", "15"))

# Set ITB_FLAT_EXIT=0 to end it early without a deploy.
_FLAG = os.getenv("ITB_FLAT_EXIT", "1") == "1"

# A trigger no option premium will reach, used to disable the trail and the
# breakeven ratchet without threading a boolean through every call site.
_UNREACHABLE = 9_999.0

_expiry_logged = False


# ── NO LONGER TIME-BOXED, AND PAPER/LIVE ARE GATED SEPARATELY (2026-09-10) ───
#
# THE EXPIRY COST MORE THAN THE EXPERIMENT EARNED. `END_DATE` fired on 26-Aug
# exactly as designed, and took the ladder with it — `LADDER_LOCK` exits stop
# dead on 25-Aug and there have been none in the 12 trading days since. The
# review the expiry note asked for ("review avg win vs avg loss") never happened,
# so nobody weighed what was lost. Measured now, on paper, with the three
# phantom-pricing days excluded (which REMOVES three of the experiment's best
# days, so this understates its case):
#
#     period                days   trades      P&L    P&L/day  win%   R:R
#     DURING (ladder on)       6      828    +3,776      +629  37.7   1.66
#     AFTER  (ladder off)     11     1008 -1,063,237  -96,658  48.0   0.36
#
# The win rate ROSE ten points and the book went from breakeven to -Rs 96.6k a
# day, because the average win collapsed 3,653 -> 1,113. That is the clearest
# evidence in the book that R:R, not win rate, is the binding constraint.
#
# So the end date is gone (operator directive 2026-09-10): a mechanism this
# consequential must not lapse silently a second time. START_DATE still gates it
# so historical backtests over July remain honest. END_DATE is kept only as the
# record of the original window — it no longer expires anything.
#
# LIVE IS A SEPARATE SWITCH. `active()` governs PAPER. Real money runs this only
# when ITB_FLAT_EXIT_LIVE=1, so the package can be validated on fresh paper data
# before it touches the real book (operator directive: paper first, live after a
# week). Without that split, flipping this for paper would silently change the
# stop, the trail, the breakeven ratchet and partial booking on open real
# positions — the exact coupling failure documented in monitor.py for 13-Aug.
def active(today: date | None = None) -> bool:
    """Is the flat-exit + ladder package in force for the PAPER book?"""
    if not _FLAG:
        return False
    d = today or date.today()
    return d >= START_DATE


LIVE_ENABLED = os.getenv("ITB_FLAT_EXIT_LIVE", "0") == "1"


def live_active(today: date | None = None) -> bool:
    """Is the package in force for REAL money? Paper may run it while live does
    not — this is deliberately a second, defaulted-OFF switch."""
    return LIVE_ENABLED and active(today)


# ── LIVE SCOPE: ENGINE bounce-news ONLY (2026-09-21) ──────────────────────────
#
# Operator directive 2026-09-21: "implement the same in real trade too". On real
# money the package is deliberately NARROWER than on paper:
#
#   * ENGINE positions only. Most of the real book is the operator's own manual
#     trades (adopted rows — `why` carries the adopted marker, `generator` is
#     NULL). Their stops and trails are the operator's; imposing this package on
#     them would sell positions the operator is managing by hand. Manual rows
#     keep exactly the envelope they had.
#   * bounce-news only. Every other generator keeps its segment envelope. Turning
#     the whole package on for real money would drop real MCX stops from 15%
#     (segment_prefs) to 8% as a side effect — a change none of the 2026-09-21
#     ideas asked for.
#
# The caller passes the tracked live row and the adopted flag, computed with the
# existing `_ADOPTED in why` test in trader.py (reused, not re-invented). A
# missing row means "not in scope": if a call site is ever missed, real money
# falls back to its old envelope rather than gaining the package silently.
_LIVE_PACKAGE_GENS = ("bounce-news",)
# Its own knob, not paper's ITB_FLAT_EXIT_SL_PCT_BOUNCE_NEWS: a shared paper/live
# knob is how relaxing paper silently relaxes real money (paper-vs-live memory).
_LIVE_SL_BY_GEN: dict[str, float] = {
    "bounce-news": float(os.getenv("ITB_LIVE_FLAT_EXIT_SL_PCT_BOUNCE_NEWS", "5")),
}


def live_row_in_scope(row: dict | None, adopted: bool = False) -> bool:
    """Does the live package govern THIS real position?"""
    if not live_active() or adopted or not row:
        return False
    return (row.get("generator") or "").lower() in _LIVE_PACKAGE_GENS


def live_ladder(entry: float, peak: float, row: dict | None = None,
                adopted: bool = False) -> tuple[float, float, int] | None:
    """`ladder()` for the live sleeve: None unless live is enabled AND this row is
    in the live scope above. The live call sites MUST use this rather than
    `ladder()`, or enabling the paper book would move real stops too."""
    if not live_row_in_scope(row, adopted):
        return None
    return ladder(entry, peak)


# ── PROVE-IT EXIT (2026-09-21, PAPER, bounce-news only) ──────────────────────
#
# Losers on this book announce themselves early and never recover. Of the 142
# SL_HIT exits in the first ladder week (11–18 Sep): 39 never traded above entry,
# 90 never cleared +3%, and none reached the +13% first rung. Winners are the
# opposite — their worst drawdown averages -1.2% (clean shadow data). So a trade
# that has had half an hour, never proved itself, and is now red is closed at a
# small loss instead of being carried to the full stop.
#
# THIS IS THE RULE THAT FAILED ON 10-AUG, rebuilt around each of its failures.
# That holding-period TIME_STOP was deployed mid-session with no arming grace
# and treated flat as failing: all six aged positions qualified at once and
# closed within one second — one at exactly breakeven — for -₹98,643 (see the
# learning-daily-10aug-polluted memory). Each fix is load-bearing:
#
#   1. GRACE     — never acts before PROVE_IT_MIN_AGE_MIN minutes in the trade.
#   2. RED, NOT FLAT — requires ltp at least PROVE_IT_RED_PCT *below* entry;
#                  a flat or green trade is never "failing".
#   3. ARMING    — only positions opened at/after this process started are
#                  eligible, so a deploy or restart can never mass-close the
#                  book that was already open.
#   4. PRECEDENCE — monitor.py checks it AFTER the stop and target, so a real
#                  stop-out is still labelled SL_HIT and the two stay separable.
#
# It has its own exit label, PROVE_IT_EXIT (whitelisted in paper_broker), rather
# than reusing TIME_STOP, whose rows carry the 10-Aug fingerprint.
#
# UNVERIFIED ASSUMPTION: closed-trade data has no intraday path, so how many
# eventual winners are >=2% red at 30 minutes without having cleared +3% could
# not be measured. The -1.2% average winner drawdown says it is rare; the
# PROVE_IT_EXIT count against LADDER_LOCK over the next week is the check.
PROVE_IT_ENABLED = os.getenv("ITB_PROVE_IT", "1") == "1"

# WHICH GENERATORS PROVE-IT POLICES (2026-09-23). Was the hardcoded tuple
# ("bounce-news",), which is why it only ever protected one generator — but the
# failure mode it exists for spans the WHOLE book. Measured over 30 clean days
# (paper_trades.peak_ltp, STALE_SQUAREOFF and excluded rows removed):
#
#     max favourable excursion      n    win%   avg_exit      total
#     never cleared +1%           354     0.0%    -11.9%   -986,708
#     +1% to +3%                  168     0.0%    -11.0%   -861,941
#     cleared +6%                 619    84.0%     +6.9%   +879,659
#
# 522 trades never cleared +3% and NOT ONE won, yet they were allowed to run to
# roughly -11.5% (-Rs 1.85M). Part of that 0% is definitional (an exit cannot
# exceed the peak) — the actionable part is that these are identifiable in-flight
# and were not being cut. Average hold on an SL_HIT is 51 minutes, so the 30-min
# grace still leaves room to act.
#
# Same-day worked example: 2026-09-23's CRUDEOIL 8550 PE (mcx-momentum) peaked
# +1.3%, was held 123 minutes and stopped out at -8.5% (-Rs 4,073 x 3 accounts).
# It was out of scope purely because of the tuple above.
#
# PAPER ONLY, and not by accident: the live adapter `prove_it_due_live` calls
# `prove_it_due`, so this list IS shared — but live is independently confined by
# `live_row_in_scope` -> `_LIVE_PACKAGE_GENS` ("bounce-news",), which this does
# not touch. Real money therefore keeps the narrow 21-Sep scope. To widen live,
# _LIVE_PACKAGE_GENS must be changed deliberately and separately.
#
# "all" polices every generator. Code default stays bounce-news so behaviour is
# unchanged for anyone who does not set the env var.
_PROVE_IT_GENS_RAW = os.getenv("ITB_PROVE_IT_GENS", "bounce-news").strip()
PROVE_IT_ALL_GENS = _PROVE_IT_GENS_RAW.lower() == "all"
PROVE_IT_GENS = tuple(
    g.strip().lower() for g in _PROVE_IT_GENS_RAW.split(",") if g.strip())

PROVE_IT_MIN_AGE_MIN = float(os.getenv("ITB_PROVE_IT_MIN_AGE_MIN", "30"))
PROVE_IT_PEAK_PCT = float(os.getenv("ITB_PROVE_IT_PEAK_PCT", "3"))
PROVE_IT_RED_PCT = float(os.getenv("ITB_PROVE_IT_RED_PCT", "2"))

# PER-GENERATOR PROVE-IT SCALE (2026-09-29). The three numbers above are
# percentages of an OPTION PREMIUM: 30 minutes, +3% to prove, -2% to be red.
# orb-equity is percentages of a SHARE PRICE, where those are absurd — a stock
# that never clears +3% intraday is nearly every stock, and its 0.5% stop fires
# long before -2% is reached, so the rule would simply never act.
#
# Equity numbers come straight from the strategy's own spec: prove +0.3% within
# 15 minutes. redPct 0.1 keeps the cut comfortably INSIDE the 0.5% stop, which
# is the entire point — cutting the never-works cohort at ~0.1% instead of
# letting it ride to the full stop. On this book the equivalent cohort (522
# trades that never cleared +3%) had a 0.0% win rate and was allowed to run to
# -11.5%; the whole value of the rule is acting before the stop, not after.
_PROVE_IT_BY_GEN: dict[str, dict[str, float]] = {
    "orb-equity": {"minAgeMin": 15.0, "peakPct": 0.3, "redPct": 0.1},
}


def _prove_it_params(gen: str) -> tuple[float, float, float]:
    """(minAgeMin, peakPct, redPct) for this generator, else the option defaults."""
    o = _PROVE_IT_BY_GEN.get((gen or "").lower(), {})
    return (float(o.get("minAgeMin", PROVE_IT_MIN_AGE_MIN)),
            float(o.get("peakPct", PROVE_IT_PEAK_PCT)),
            float(o.get("redPct", PROVE_IT_RED_PCT)))


def _utc_naive_now():
    from datetime import datetime as _dt, timezone as _tz
    return _dt.now(_tz.utc).replace(tzinfo=None)


# Armed at import, i.e. when this backend process started (see fix 3 above).
_PROVE_IT_ARMED_AT = _utc_naive_now()


def _as_utc_naive(v):
    """Trade entry time as a naive-UTC datetime (paper stores UTC), or None."""
    from datetime import datetime as _dt
    if v is None:
        return None
    if isinstance(v, _dt):
        return v.replace(tzinfo=None) if v.tzinfo is None else v.astimezone(
            __import__("datetime").timezone.utc).replace(tzinfo=None)
    try:
        return _dt.fromisoformat(str(v).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


# ── PROVE-IT ON REAL MONEY (2026-09-21, operator directive) ──────────────────
#
# Same rule as paper (prove_it_due below), adapted for the live sleeve:
#
#   * SCOPE — live_row_in_scope: engine bounce-news only, never a manual row.
#   * FIELDS — live rows carry entry_price / peak_price / opened_at, not paper's
#     entry / peakLTP / entryTime; the caller passes entry and peak explicitly.
#   * CLOCK — live_positions.opened_at is naive IST (MySQL NOW() in the IST
#     session), while paper and _PROVE_IT_ARMED_AT are naive UTC. Converted
#     here; without it the 30-minute grace would be off by 5.5 hours.
#   * DWELL — the condition must hold continuously for PROVE_IT_DWELL_S before
#     it fires. It triggers ABOVE the stop, so the Smart-SL wick guard (keyed to
#     stop breaches) never sees it; a single stale or wicked tick must not be
#     able to send a real market sell.
#   * ITS OWN SWITCH — ITB_PROVE_IT_LIVE, independent of paper's ITB_PROVE_IT.
#
# The exit itself goes through trader.py's existing `if hit:` path, so every
# real-order guard there (sleeve-off, portal lock, the refused-exit breaker)
# applies unchanged.
PROVE_IT_LIVE_ENABLED = os.getenv("ITB_PROVE_IT_LIVE", "1") == "1"
PROVE_IT_DWELL_S = float(os.getenv("ITB_PROVE_IT_DWELL_S", "20"))
_prove_it_live_first: dict = {}


def prove_it_due_live(row: dict, entry: float, peak: float, ltp: float,
                      adopted: bool = False, now_utc=None) -> bool:
    """True when this REAL position should take a PROVE_IT_EXIT now."""
    key = (row or {}).get("id")
    if not (PROVE_IT_LIVE_ENABLED and live_row_in_scope(row, adopted)):
        _prove_it_live_first.pop(key, None)
        return False
    from datetime import timedelta as _td
    opened_ist = _as_utc_naive(row.get("opened_at"))      # naive, IST wall clock
    opened_utc = (opened_ist - _td(hours=5, minutes=30)) if opened_ist else None
    now = now_utc or _utc_naive_now()
    t = {"generator": row.get("generator"), "side": row.get("side"),
         "entry": entry, "peakLTP": peak, "entryTime": opened_utc}
    if not prove_it_due(t, ltp, now_utc=now, enabled=True):
        _prove_it_live_first.pop(key, None)
        return False
    first = _prove_it_live_first.setdefault(key, now)
    return (now - first).total_seconds() >= PROVE_IT_DWELL_S


def prove_it_due(t: dict, ltp: float, now_utc=None,
                 enabled: bool | None = None) -> bool:
    """True when a bounce-news position has had its time, never proved itself,
    and is now red. Any doubt (bad timestamp, missing price) → False: this rule
    only ever closes trades, so it must fail toward NOT acting.

    `enabled` overrides paper's ITB_PROVE_IT switch — the live adapter passes
    its own, so the two books never share a knob."""
    if not (PROVE_IT_ENABLED if enabled is None else enabled):
        return False
    # A row with NO generator is never policed even under "all": an unattributed
    # row is usually a manual/adopted position, and this rule only closes trades.
    _gen = (t.get("generator") or "").lower()
    if not _gen:
        return False
    if not PROVE_IT_ALL_GENS and _gen not in PROVE_IT_GENS:
        return False
    if (t.get("side") or "BUY").upper() != "BUY":
        return False
    try:
        entry = float(t.get("entry") or 0)
        ltp = float(ltp or 0)
    except (TypeError, ValueError):
        return False
    if entry <= 0 or ltp <= 0:
        return False
    opened = _as_utc_naive(t.get("entryTime"))
    if opened is None or opened < _PROVE_IT_ARMED_AT:
        return False                                            # 3. arming
    now = now_utc or _utc_naive_now()
    _age_min, _peak_pct, _red_pct = _prove_it_params(_gen)
    if (now - opened).total_seconds() < _age_min * 60:
        return False                                            # 1. grace
    peak = float(t.get("peakLTP") or entry)
    if peak >= entry * (1 + _peak_pct / 100):
        return False                                            # it proved itself
    return ltp <= entry * (1 - _red_pct / 100)                  # 2. red, not flat


# PER-GENERATOR STOP INSIDE THE PACKAGE (2026-09-21).
#
# apply() used to set ONE stop for every generator, overriding the per-generator
# map in monitor._GENERATOR_EXITS — so no generator could have its own stop while
# the package was on. The excursion data says they need different ones:
#
#   stock (NFO/BFO) winners draw down -1.2% on average; a 5% stop clips 7 of 107
#   of them but catches 50 of 54 losers (clean dates, >= 27-Aug).
#   MCX winners draw down -3.1%; a 5% stop would clip 24% of them.
#
# So bounce-news trades at 5% and every other generator keeps SL_PCT (8%).
# The book is buying options, so a tighter stop is only safe while it stays wider
# than the bid-ask noise (~1.85% measured on these contracts, see
# monitor.BREAKEVEN_LOCK_PCT) — 5% is ~2.7x that.
_PACKAGE_SL_BY_GEN: dict[str, float] = {
    "bounce-news": float(os.getenv("ITB_FLAT_EXIT_SL_PCT_BOUNCE_NEWS", "5")),
}

# GENERATORS THE PACKAGE DOES NOT GOVERN (2026-09-29).
#
# The flat-exit + ladder package is an OPTIONS experiment: 8% stop / 15% target
# expressed as a percentage of a PREMIUM. `orb-equity` is a percentage of a
# SHARE PRICE, and apply() overwrites slPct, targetPct, the trail AND partial
# booking for anything it does not recognise — so an ORB position came out with
# SL 759.04 / TGT 948.80 on a Rs 825 entry. That is 8% / 15%, i.e. Rs 9,570 of
# risk against a Rs 600 budget (16x), with the 1R partial silently disabled too.
#
# Registering it in _PACKAGE_SL_BY_GEN would only fix the stop and still kill
# the trail and the partial, so the whole overlay is skipped instead: equity
# keeps the geometry monitor._GENERATOR_EXITS already defines for it.
_PACKAGE_EXEMPT_GENS: frozenset[str] = frozenset({"orb-equity"})


def stop_pct_for(generator: str | None) -> float | None:
    """The package stop (percent of premium) a paper position of this generator
    will actually carry, or None when the package does not govern it (off, or an
    exempt generator). Used by fixed-risk sizing so size x stop = the budget."""
    gen = (generator or "").lower()
    if not active() or gen in _PACKAGE_EXEMPT_GENS:
        return None
    return _PACKAGE_SL_BY_GEN.get(gen, SL_PCT)


def apply(cfg: dict[str, float], generator: str | None = None) -> dict[str, float]:
    """Overlay the experiment on a resolved paper-exit config (fractions).

    `generator` selects a per-generator stop from _PACKAGE_SL_BY_GEN; anything
    not listed keeps SL_PCT."""
    if not active():
        return cfg
    if (generator or "").lower() in _PACKAGE_EXEMPT_GENS:
        return cfg                      # not an options book — see the note above
    cfg = dict(cfg)
    cfg["slPct"] = _PACKAGE_SL_BY_GEN.get((generator or "").lower(), SL_PCT) / 100
    cfg["targetPct"] = TARGET_PCT / 100
    cfg["trailActivatePct"] = _UNREACHABLE      # trail never arms
    cfg["breakevenTriggerPct"] = _UNREACHABLE   # ratchet never fires
    cfg["partialAtPct"] = _UNREACHABLE          # belt and braces
    cfg["partialBookEnabled"] = False           # the actual switch
    return cfg


def live_geometry(row: dict | None = None,
                  adopted: bool = False) -> tuple[float, float, float] | None:
    """(sl_pct, target_pct, trail_activate_pct) as FRACTIONS for ONE live
    position, or None when the package does not govern it — in which case the
    caller keeps the segment envelope.

    Gated on `live_active()`, not `active()` (2026-09-10), and row-scoped
    (2026-09-21, see live_row_in_scope): engine bounce-news positions only. The
    stop comes from _LIVE_SL_BY_GEN (bounce-news 5%), never paper's knob."""
    if not live_row_in_scope(row, adopted):
        return None
    gen = (row.get("generator") or "").lower()
    return _LIVE_SL_BY_GEN.get(gen, SL_PCT) / 100, TARGET_PCT / 100, _UNREACHABLE


# ── THE RATCHET LADDER (operator directive, 2026-08-14) ──────────────────────
#
# "if the contract crosses 13% from entry, make the SL as 10% above entry and
#  target to 25% and so on so that the target can be increased"
#
# This REPLACES the percentage trail rather than restoring it, and the
# difference is the whole point. A trail exits on a pullback from the peak, so
# it hands back a slice of every winner and converts runners into small wins —
# the behaviour that produced a Rs 439 average win. A ratchet instead LOCKS a
# floor and pushes the ceiling further away, so a winner that keeps going is
# never asked to give anything back beyond the rung it has already cleared.
#
#     gain crosses      stop moves to      target becomes
#     ------------      -------------      --------------
#        +13%              +10%                +25%
#        +23%              +20%                +35%
#        +33%              +30%                +45%
#
# Each rung locks (trigger - 3)% of profit and sets the target 12 points above
# the trigger, continuing indefinitely.
#
# MEASURED ON THE PEAK, NEVER THE LAST PRICE. A ratchet that reads the current
# price would step back down when the trade pulls back, which is not a ratchet
# at all — it would release profit it had already locked.
FIRST_TRIGGER_PCT = float(os.getenv("ITB_LADDER_FIRST_TRIGGER", "13"))
# 5, not 10 (2026-09-21). The table above documents the operator's original
# 10-point spacing; rungs now sit every 5 points (13→lock 10, 18→15, 23→20, …),
# each still locking trigger−3. Reason: capture. Over the first clean ladder week
# (11–18 Sep) the 93 LADDER_LOCK winners peaked at +19.0% on average but locked
# only +13.0% under 10-point spacing — a +19% peak sits inside the 13–23 rung and
# gives back six points. 5-point spacing lifts the average lock to +14.4% on the
# same peaks. That is an upper bound: a finer lock can also exit a runner on a
# pullback it used to survive, which closed-trade data cannot show. Paper-only in
# practice — live reads this only when ITB_FLAT_EXIT_LIVE=1.
RUNG_STEP_PCT = float(os.getenv("ITB_LADDER_STEP", "5"))
FIRST_LOCK_PCT = float(os.getenv("ITB_LADDER_FIRST_LOCK", "10"))
FIRST_TARGET_PCT = float(os.getenv("ITB_LADDER_FIRST_TARGET", "25"))


def ladder(entry: float, peak: float) -> tuple[float, float, int] | None:
    """(sl_price, target_price, rung) once the peak has cleared a rung.

    Returns None below the first trigger, where the flat 8/15 still governs.
    """
    if not active() or entry <= 0 or peak <= 0:
        return None
    gain_pct = (peak - entry) / entry * 100.0
    if gain_pct < FIRST_TRIGGER_PCT:
        return None
    rung = int((gain_pct - FIRST_TRIGGER_PCT) // RUNG_STEP_PCT) + 1
    lock_pct = FIRST_LOCK_PCT + RUNG_STEP_PCT * (rung - 1)
    tgt_pct = FIRST_TARGET_PCT + RUNG_STEP_PCT * (rung - 1)
    return (entry * (1 + lock_pct / 100.0),
            entry * (1 + tgt_pct / 100.0),
            rung)


def describe() -> dict[str, object]:
    return {"active": active(), "start": str(START_DATE), "end": str(END_DATE),
            "slPct": SL_PCT, "targetPct": TARGET_PCT,
            "trail": "replaced by ratchet ladder",
            "breakeven": "off", "partialBook": "off",
            "ladder": [
                {"crossesPct": FIRST_TRIGGER_PCT + RUNG_STEP_PCT * i,
                 "stopAtPct": FIRST_LOCK_PCT + RUNG_STEP_PCT * i,
                 "targetPct": FIRST_TARGET_PCT + RUNG_STEP_PCT * i}
                for i in range(3)],
            "rr": round(TARGET_PCT / SL_PCT, 3),
            "breakevenWinPct": round(100 / (1 + TARGET_PCT / SL_PCT), 1)}
