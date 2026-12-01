"""
Per-second SL/Target/Trailing-SL monitor — paper trading.
Python port of `src/core/monitor.js`.

Per-user, polled by APScheduler. State lives in MySQL `active_trade_monitors`
(was bulletins/users/<UID>/active-trades.json).

Defaults — all percent values, sourced from the user profile when available:
  slPct=30, targetPct=50, trailActivatePct=20, trailFloorPct=15,
  trailBufferPct=10, trailTargetBufferPct=10
"""

from __future__ import annotations

import asyncio
import os
import re
import time as _time
from datetime import datetime, timezone
from typing import Any

import structlog

from . import exit_experiment
from . import paper_broker
from . import samco3
from . import watchdog
from app.database import client as db
from app.repositories import users as users_data
from app.repositories import corpus as corpus_data
from config.config_context import config
from .user_context import current_uid, using_uid

log = structlog.get_logger("monitor")

# 2026-06-01: bumped 1.0 → 5.0 after AB10003 generated 122k Samco API
# calls in 12h (Grafana logs.example.invalid). Per-second LTP polling was the
# dominant source — at 5s we drop to ~19k/day per user with no functional
# impact (SL/Target backstops, not HFT entries; index-reversal detector
# tolerates 5s latency on a 0.5pp move).
POLL_S = 5.0
# Per-position pause inside a tick. Was a hardcoded 0.2s, which DOMINATED the
# loop: measured 2026-08-04, tick_all_users() took 2,262ms with 10 open
# positions and ~2,000ms of that was this sleep — 88% of the risk layer's time
# spent deliberately idle. It also scaled badly: +0.2s per position, so at ~25
# positions a tick would exceed POLL_S entirely and stops would be checked
# progressively later exactly when the most risk is on.
#
# Cut to 0.05s. It exists to be polite to the quote API, and there is already a
# real rate limiter behind it — which logged ZERO throttle events in the 60s
# before this change, so the 0.2s was buying nothing. Env-tunable so it can be
# raised again without a deploy if throttling appears.
#
# NOTE: lowering POLL_S is NOT the fix and was explicitly rejected — with a
# 2.26s tick, a 1s poll would queue ticks permanently. Make the tick cheap
# first; only then is a faster poll meaningful.
PER_POSITION_PAUSE_S = float(os.getenv("ITB_MONITOR_POS_PAUSE_S", "0.05"))
# Fraction of POLL_S at which a sweep is reported as slow. At 0.6 a 5s poll
# warns from 3s — while there is still headroom, not once ticks already queue.
_TICK_WARN_FRAC = float(os.getenv("ITB_MONITOR_WARN_FRAC", "0.6"))

# Proportional lock — see the long note in _update_trailing. BOTH default to 0,
# which disables it entirely; the replay evidence is not yet strong enough to
# pick a number, and it has never governed a real position.
PROP_LOCK_ACTIVATE_PCT = float(os.getenv("ITB_PROP_LOCK_ACTIVATE_PCT", "0"))
PROP_LOCK_FRAC = float(os.getenv("ITB_PROP_LOCK_FRAC", "0"))
# Scope (2026-11-17). The evidence is MCX-only, so the lock is limited to the
# generators named here (empty = every generator), and the control account in
# ITB_PROP_LOCK_EXEMPT_UIDS keeps today's exits so the books can be compared.
PROP_LOCK_GENS = frozenset(g.strip().lower() for g in
                           os.getenv("ITB_PROP_LOCK_GENS", "").split(",") if g.strip())
PROP_LOCK_EXEMPT_UIDS = frozenset(u.strip() for u in
                                  os.getenv("ITB_PROP_LOCK_EXEMPT_UIDS", "").split(",") if u.strip())


def _parse_exempt_by_gen(raw: str) -> dict[str, frozenset[str]]:
    """"bounce-news:AB10003;mcx-x:A,B" → {gen: {uids}}. Per-generator control
    accounts (2026-11-19): bounce-news needs a control whose GATES match the
    treatment, which the global control (AB10002, the loose-gate arm) does not."""
    out: dict[str, frozenset[str]] = {}
    for part in (raw or "").split(";"):
        gen, _, uids = part.partition(":")
        if gen.strip() and uids.strip():
            out[gen.strip().lower()] = frozenset(u.strip() for u in uids.split(",") if u.strip())
    return out


PROP_LOCK_EXEMPT_BY_GEN = _parse_exempt_by_gen(os.getenv("ITB_PROP_LOCK_EXEMPT_BY_GEN", ""))


def _prop_lock_applies(t: dict[str, Any], uid: str | None) -> bool:
    if not (PROP_LOCK_ACTIVATE_PCT > 0 and PROP_LOCK_FRAC > 0):
        return False
    if uid is not None and uid in PROP_LOCK_EXEMPT_UIDS:
        return False
    gen = (t.get("generator") or "").lower()
    if PROP_LOCK_GENS and gen not in PROP_LOCK_GENS:
        return False
    if uid is not None and uid in PROP_LOCK_EXEMPT_BY_GEN.get(gen, frozenset()):
        return False
    return True


def _prop_lock_bound(t: dict[str, Any], uid: str | None) -> bool:
    """Was this stop raised by the proportional lock? Derived from persisted
    fields (peak_ltp, sl) because the tick reloads positions from
    active_trade_monitors — an in-memory flag would not survive to the exit."""
    if not _prop_lock_applies(t, uid) or not t.get("entry"):
        return False
    gain = ((t.get("peakLTP") or t["entry"]) / t["entry"] - 1) * 100
    return gain >= PROP_LOCK_ACTIVATE_PCT and t["sl"] >= t["entry"]

# First-hour GRACE STOP for bounce-news — see the note at the SL test. BOTH
# default to 0, which disables it; built 2026-09-30, never governed a position.
# Generators whose positions manage their own exits and must never be adopted
# by auto_register_positions. Owned by paper_broker (square_off_all uses the
# same set); re-exported here for the tests and auto_register_positions.
SELF_MANAGED_GENERATORS = paper_broker.SELF_MANAGED_GENERATORS

GRACE_MIN = float(os.getenv("ITB_PAPER_GRACE_MIN", "0"))
GRACE_SL_PCT = float(os.getenv("ITB_PAPER_GRACE_SL_PCT", "0"))
AUTO_REGISTER_INTERVAL_S = 30.0

# Trail activation lowered 20 -> 10 and the floor 15 -> 5 (2026-08-03).
#
# THE DEAD ZONE. The breakeven ratchet arms at breakevenTriggerPct (6% live for
# this user via analyst tuning, 12% in code) and freezes the stop at entry+1%.
# The TRAIL only armed at +20%. So anything peaking between +6% and +20% sat on
# a frozen +1% stop with no way to ride up — and 125 of 130 BREAKEVEN_HIT rows
# were exactly there (provable: peakLTP used to be recorded only once the trail
# armed, so "no peak" means "never reached +20%").
#
# Those 130 exits returned -Rs 49,971 while paying Rs 70,275 in round-trip
# charges: full brokerage for a scratch. Trailing from +10% instead lets the same
# trade follow price up, which is how TRAIL_HIT averages +Rs 4,817.
#
# THE FLOOR HAD TO MOVE TOO. On activation the code sets
#     trailSL = entry * (1 + trailFloorPct)
# and the exit test is `ltp <= (trailSL if trailActive else sl)`. Lowering
# activation to 10 while leaving the floor at 15 would set the stop ABOVE the
# market the instant it armed (1.10 <= 1.15) and exit EVERY trade at +10%,
# capping all winners. Floor 5 keeps 5 points of headroom at activation.
#
# Trade-off, stated honestly: above +20% this locks slightly less than before
# (buffer governs: at +20% the stop is +10%, where the old floor held +15%).
# That is the price of protecting the 6-20% band, which is where essentially all
# of the damage was.
DEFAULTS = {
    "slPct": 30, "targetPct": 50,
    "trailActivatePct": 10, "trailFloorPct": 5, "trailBufferPct": 10,
    "trailTargetBufferPct": 10,
}

# SL-loosen knobs (Standing Directive 2026-05-05).
SL_LOOSEN_PCT = 0.05
MAX_LOOSEN_COUNT = 1
NO_LOOSEN_DAY_LOSS_PCT = 0.15

# Breakeven-stop knobs (2026-06-29 — the analyst's #1 lesson: SL_HIT was the
# −₹132k dominant loss bucket). Once a trade is up >= TRIGGER, ratchet the hard
# SL up to entry+LOCK so a reversal exits ~flat instead of at a full −slPct
# loss. Fires BELOW trail activation (default +20%) to protect the many trades
# that move favourably but never reach the trail.
BREAKEVEN_TRIGGER_PCT = float(os.getenv("ITB_BREAKEVEN_TRIGGER_PCT", "0.12"))
# Lock 1% -> 3% (2026-08-10). MEASURED: the ratchet was booking losses, not
# scratches. Since the 08-03 trail change, 67 BREAKEVEN_HIT exits averaged
# -Rs 1,135 at an average price move of -0.85% — i.e. the stop sits at entry+1%
# but the FILL lands below entry. The gap is ~1.85%, far more than the ~0.24%
# round-trip charge on these sizes, so it is bid-ask and slippage: a 1% lock is
# inside the spread on the contracts this book trades.
#
# Locking at 3% means a triggered ratchet still exits at or above entry after
# realistic slippage. The trade-off is real and worth stating: a higher lock is
# a TIGHTER stop, so it will fire somewhat more often. That is acceptable here
# because the alternative is the current behaviour, where firing at all is
# reliably a loss. Watch BREAKEVEN_HIT count vs avg P&L in the daily sweep — if
# the count climbs while avg stays negative, the ratchet should be disarmed
# entirely rather than re-tuned.
BREAKEVEN_LOCK_PCT = float(os.getenv("ITB_BREAKEVEN_LOCK_PCT", "0.03"))
# Round-trip charges (brokerage + STT + exchange + GST) and a spread buffer, used
# to make the breakeven lock actually break even. Measured book-vs-broker gap was
# ~₹1,171 across a day's trades; ₹250 per round trip is the working estimate
# until a real charges model exists.
CHARGES_PER_TRADE_INR = float(os.getenv("ITB_CHARGES_PER_TRADE_INR", "250"))
SPREAD_BUFFER_PCT = float(os.getenv("ITB_SPREAD_BUFFER_PCT", "0.01"))
BREAKEVEN_LOCK_CAP_PCT = float(os.getenv("ITB_BREAKEVEN_LOCK_CAP_PCT", "0.15"))

# Partial profit-booking (2026-06-29 — the analyst + LLM both flagged this).
# Bank a fraction of the position at the trigger, let the remainder run with the
# trailing stop (which the breakeven stop protects). Only fires when the
# position is big enough to split (>= 2 qty); single-share positions just run.
# DEFAULT FLIPPED TO OFF (2026-08-13), matching live and the evidence.
# Live went dark on 12-Aug after the backtest; paper kept booking half at +5%
# and was therefore running the configuration measured as WORST of the four
# tested — 12 of 15 months favoured no-partial, and on 145,876 simulated
# stock-option trades removing it raised avg win ₹2,805 -> ₹2,909 AND per-trade
# P&L 23% (₹178 -> ₹219), the best row in that grid.
#
# It also manufactures the exact trap this book keeps falling into: banking half
# at +5% inflates the HIT RATE while the remainder still runs to a full stop.
# Today's paper book showed it plainly — 69% win, R:R 0.25, -₹14,059.
PARTIAL_BOOK_ENABLED = os.getenv("ITB_PARTIAL_BOOK", "0") == "1"

# ── THE STOP CEILING, AND WHY IT EXISTS (2026-08-14) ──────────────────────
#
# Exit geometry is a COUPLED set. A wide stop is only survivable when something
# is harvesting the upside that the width is there to allow. Nothing enforced
# that, and the parameters can be set from five independent places — the user
# profile, segment_prefs, _GENERATOR_EXITS, DEFAULTS, and analyst tuning — plus
# a GLOBAL env flag that can switch the harvester off underneath any of them.
#
# That is exactly what happened. mcx-momentum ran slPct=30 specifically because
# it earned through PARTIAL_TARGET and TRAIL_HIT (documented at _GENERATOR_EXITS
# below). On 13-Aug ITB_PARTIAL_BOOK was set to 0 GLOBALLY — a change reasoned
# about on the bounce/NFO book, where no-partial won 12 of 15 backtests. It
# silently invalidated mcx-momentum's premise, leaving a 30% stop with nothing
# banking the winners. The 14 days that followed:
#
#     SL_HIT          13 trades   -Rs 137,907   (avg -Rs 10,608 EACH)
#     EOD_SQUAREOFF   30 trades   -Rs 130,117   (never stopped out at all)
#     TRAIL_HIT       29 trades   +Rs 107,257
#     PARTIAL_TARGET  18 trades   +Rs  76,927   <- the mechanism switched off
#
# and its edge went +5.1 (week of 04-Aug, 105 trades) to -15.2 (week of 10-Aug).
#
# Two guards, so this class of error cannot recur silently:
#
#   1. MAX_INHERITED_SL_PCT caps every slPct that ARRIVES BY INHERITANCE —
#      profile, segment_prefs, DEFAULTS. Those paths are not reviewed against a
#      generator's excursion distribution, and DEFAULTS alone was handing 30% to
#      every trade with no generator (realised NFO stops averaged -20.5%).
#      Explicit _GENERATOR_EXITS entries are exempt: they ARE the reviewed ones.
#      They are instead announced at startup so a wide stop is never invisible.
#
#   2. requiresPartial: a generator that declares it is asserting "my stop is
#      this wide BECAUSE partial booking harvests the upside". If partial is
#      off for that trade, the assertion is false, and slPctNoPartial applies
#      instead of riding the wide stop. The premise and the number travel
#      together, in code, rather than in a comment someone has to remember.
MAX_INHERITED_SL_PCT = float(os.getenv("ITB_MAX_INHERITED_SL_PCT", "15"))
PARTIAL_BOOK_FRACTION = float(os.getenv("ITB_PARTIAL_BOOK_FRACTION", "0.5"))
# ABSOLUTE trigger, percent above entry (plan step 3, 2026-08-11). Measured MFE
# on the REAL book: 54.8% of trades reach +5%, so booking half there converts
# ~half of all entries into guaranteed banked profit while the runner keeps the
# tail. This REPLACES the old R-multiple trigger (ITB_PARTIAL_BOOK_R × slPct):
# that trigger resolved through a tick-time cfg that knew neither the trade's
# segment nor its generator, so after the 08-10 profile change (slPct 30 → 8) it
# silently collapsed to +2.8% for every trade — including mcx-momentum, whose
# partials fired at +5.6% avg for ₹708 on 11-Aug vs +34.5% avg for ₹9,959 on
# 06-Aug. An absolute number with per-generator overrides cannot rot that way.
PARTIAL_AT_PCT = float(os.getenv("ITB_PARTIAL_AT_PCT", "5"))
_partial_col_checked = False

# Index-reversal threshold in percentage points. If NIFTY's changePct
# has moved against the position's directional thesis by at least this
# many pp since the position was opened, the per-tick detector closes
# the position with reason INDEX_REVERSAL — earlier than per-trade SL.
# 0.5pp ≈ a 0.5% move in NIFTY; tighten (0.3) for faster bailouts,
# loosen (0.8+) to tolerate intraday noise. Built 2026-06-01.
INDEX_REVERSAL_THRESHOLD_PCT = float(
    getattr(config.trading, "index_reversal_threshold_pct", 0.5)
)

_running = False
_task: asyncio.Task[None] | None = None
_last_auto_register: dict[str, float] = {}


# ── Per-user config from profile ────────────────────────────────────────

# GENERATOR-AWARE EXIT GEOMETRY (2026-08-10).
#
# Measured over 03..09-Aug on the paper book, the MAXIMUM FAVOURABLE EXCURSION
# these setups ever produce:
#
#   bounce-news   n=47   median +7.9%   p90 +16.3%   MAX EVER +21%
#   mcx-bounce    n=10   median +1.0%   p90 +16.4%   MAX EVER +16%
#
# The book was running slPct=30 and targetPct=50 against that. The stop was
# therefore WIDER than the best outcome the setup has ever produced, and the
# target was unreachable: 0% of bounce trades ever touched +50%, and only 4%
# reached the +20% needed to even ARM the trailing stop. That is the whole of
# the -49.5-point edge — winners were scratched at +₹637 while losers ran to
# -₹4,967.
#
# Re-derived from each generator's own distribution: +6% is reached by 74% of
# bounce-news trades, which supports a stop up to 17.5% at breakeven; an 8% stop
# leaves roughly +2.4% expected value per trade.
#
# mcx-momentum is deliberately ABSENT: it is the only generator with a real edge
# (+5.0 pts) and it earns it through PARTIAL_TARGET (+₹6,859 avg) and TRAIL_HIT
# (+₹4,484 avg) — exits a 6% target would destroy. Do not "fix" what works.
#
# CAVEAT, stated because it bounds the claim: this is derived from peak_ltp
# (favourable excursion) only. The book records no MAE, so a trade that reached
# +6% may first have dipped through a tighter stop. The DIRECTION is not in
# doubt — a 30% stop against a 21% ceiling is indefensible — but the exact
# optimum is not established, and intraday marks are needed to settle it.
# TARGET CAP REVERTED, SAME DAY (2026-08-10 evening). The 6% target above was
# derived from CURRENT excursion data and it was the wrong lesson. Reconstructing
# bounce history by thesis text — which reaches back before per-generator
# attribution existed on 03-Aug — the setup used to work:
#
#   week of 16-Jun   n=37   win 43.2%   avgWin Rs 5,137   R:R 1.57   net +Rs 13,497
#   week of 22-Jun   n=98   win 44.9%   avgWin Rs 2,673   R:R 1.05
#   week of 20-May   n=56   win 42.9%   avgWin Rs 2,883   R:R 1.22
#   NOW (Aug)        n=64   win 39.1%   avgWin Rs   637   R:R 0.13
#
# The HIT RATE barely moved (43-45% -> 39%). What collapsed is the average win,
# from ~Rs 2,900-5,100 to Rs 637. These trades used to RUN, so capping them at
# +6% would cement the very problem killing the strategy. The loss side did
# genuinely worsen (Rs 2,365 -> Rs 4,967), so the 8% STOP stands.
#
# Target stays wide and the TRAIL governs the exit — arming early (4%) with a
# tight floor (2%) so a winner is protected without being flattened. The real
# culprit is still upstream: BREAKEVEN_HIT, 20 trades, avg -Rs 2,416 — a
# "breakeven" exit that loses Rs 2,400 is a winner being scratched after costs.
# Fixing that lock is the next job and is NOT done here.
_GENERATOR_EXITS: dict[str, dict[str, float]] = {
    # trailBufferPct 4.0 (2026-09-10) — these two run activate=4/floor=2, and a
    # 10% buffer against a 2% floor means the trailing stop is pinned at +2%
    # until the trade peaks past +12%. Their winners rarely run that far: over 30
    # clean days bounce-news's 185 breakeven exits peaked +8.2% and were scratched
    # at +1.6%. A 4% buffer gives the trail authority from +6% upward, covering
    # ~86% of that population, while staying comfortably wider than the ~1.85%
    # bid-ask/slippage gap measured on these contracts (see BREAKEVEN_LOCK_PCT)
    # so it cannot be triggered by spread noise alone.
    #
    # Deliberately NOT applied to mcx-momentum below: its winners DO run (partials
    # average +21.8% to +34.5%) and its geometry is wide ON PURPOSE. Tightening
    # its trail from a conclusion reached on the bounce book is precisely the
    # 13-Aug coupling error documented above, so it keeps inheriting the profile.
    "bounce-news": {"slPct": 8.0, "targetPct": 50.0,
                    "trailActivatePct": 4.0, "trailFloorPct": 2.0,
                    "trailBufferPct": 4.0,
                    "partialAtPct": 5.0},
    "mcx-bounce":  {"slPct": 8.0, "targetPct": 50.0,
                    "trailActivatePct": 4.0, "trailFloorPct": 2.0,
                    "trailBufferPct": 4.0,
                    "partialAtPct": 5.0},
    # PINNED TO WHAT ALREADY WORKS. mcx-momentum is the only generator with a
    # real edge (+5.0 pts) and it earns it through PARTIAL_TARGET (+Rs 6,859
    # avg) and TRAIL_HIT (+Rs 4,484) — exits that need ROOM. It was previously
    # excluded from this map to leave it alone, but that backfired: tonight's
    # profile change (30/50 -> 8/10, for the real book's benefit) silently
    # dragged it down with everything else. Stating its geometry explicitly is
    # the only way "leave it alone" actually holds.
    #
    # partialAtPct 10.5 keeps its booking LATE (2026-08-11): the flat +5%
    # default is for the bounce/index book, whose winners rarely run; this
    # generator's partials averaged +21.8% to +34.5% on their profitable days,
    # and the one day the trigger accidentally collapsed to +2.8% (the
    # generator-blind cfg bug, 11-Aug) its partials made ₹708 vs ₹9,959.
    #
    # partialBook TRUE, EXPLICITLY (2026-08-14). The global ITB_PARTIAL_BOOK=0
    # was the right call for the bounce/NFO book and the WRONG one here: on this
    # generator PARTIAL_TARGET is the second-largest earner (+Rs 76,927 over 18
    # trades, avg +Rs 4,274). Partial booking is now resolved PER GENERATOR, so
    # the two books can disagree — which is the whole point, since they have
    # opposite winner distributions.
    #
    # requiresPartial ties the 30% stop to that mechanism. If partial booking is
    # ever switched off here again, slPctNoPartial (8%, the value proven on the
    # bounce book) applies automatically instead of silently riding to -30%.
    "mcx-momentum": {"slPct": 30.0, "targetPct": 50.0,
                     "trailActivatePct": 10.0, "trailFloorPct": 5.0,
                     "partialAtPct": 10.5,
                     "partialBook": True,
                     "requiresPartial": True, "slPctNoPartial": 8.0},
    # EQUITY INTRADAY, NOT OPTIONS (2026-09-28). Every other entry here is a
    # percentage of an option PREMIUM; this one is a percentage of a SHARE
    # PRICE, which is a completely different scale — 0.5% of Rs 345 is Rs 1.73,
    # where 0.5% of a Rs 180 premium is 90 paise. Registering it explicitly is
    # not optional: an unlisted generator inherits a stop capped at
    # MAX_INHERITED_SL_PCT (15%), and 15% of a Rs 1.6L equity position is
    # Rs 24,000 — 40x the Rs 600 risk budget and 60% of the whole Rs 40k
    # account on one trade. That is the single reason ORB fills stayed off.
    #
    # slPct 0.5 is the RISK UNIT, and orb_equity sizes against this exact
    # number (shares = 600 / (entry x 0.005)), so realised risk is Rs 600 by
    # construction rather than by approximation. Do not change one without the
    # other — they are the same decision written in two files.
    #
    # 0.5% is also comfortably outside the noise floor: the strategy refuses any
    # stop tighter than 0.25% because that sits inside the bid-ask.
    #
    # targetPct 1.0 = 2R, and it clears costs ~12x: equity intraday round trip
    # is ~Rs 103 on Rs 1.6L = 0.064% breakeven, versus 0.330% for the options
    # book. Cheap friction is exactly why this strategy is equity at Rs 40k.
    #
    # partialBook TRUE with partialAtPct 0.5 (= 1R), against the global
    # ITB_PARTIAL_BOOK=0. Resolved per generator, the same way mcx-momentum
    # disagrees with the bounce book. Justified by a 1,206-trade simulation on
    # recorded peak excursion: booking at the tight end beat what this book
    # actually did by +Rs 831,684 NET of costs over 30 days, monotonically,
    # because its winners reach +6-11% and hand it all back. Booking early does
    # NOT fix the losers — that is what the prove-it cut is for.
    "orb-equity":  {"slPct": 0.5, "targetPct": 1.0,
                    "trailActivatePct": 0.5, "trailFloorPct": 0.25,
                    "trailBufferPct": 0.25,
                    "partialAtPct": 0.5,
                    "partialBook": True},
}
_GENERATOR_EXITS_ON = os.getenv("ITB_GENERATOR_EXITS", "1") == "1"


async def _pcts(uid: str, segment: str | None = None,
                generator: str | None = None) -> dict[str, float]:
    """Per-user exit percentages. When ``segment`` is given (MCX / INDEX /
    STOCK), that segment's own SL%/target% preference wins over the global Goal
    profile — the user tunes each trade type to their mindset (2026-07-16)."""
    profile = await users_data.get_profile(uid) or {}

    def pick(key: str, default: float) -> float:
        v = profile.get(key)
        return float(v) if isinstance(v, (int, float)) and v > 0 else float(default)

    seg_sl = seg_tgt = None
    if segment:
        try:
            from . import segment_prefs
            _sp = await segment_prefs.resolve(uid, segment)
            seg_sl, seg_tgt = float(_sp["slPct"]), float(_sp["targetPct"])
        except Exception:  # noqa: BLE001 — never break the monitor on a prefs read
            seg_sl = seg_tgt = None

    # The breakeven trigger/lock are analyst-tunable: an approved proposal writes
    # system_tuning, and we read the live value here so the SL-mover honours it
    # without a code change (the analyst's #1 leak is full stop-outs). Per-user
    # (2026-07-06): pass uid so a user's OWN approved proposal bites for them —
    # apply_proposal writes per-user rows, so a global read here would be a
    # silent no-op (see the analyst-tuning-wiring lesson).
    try:
        from . import analyst
        be_trigger = await analyst.tuned("BREAKEVEN_TRIGGER_PCT", BREAKEVEN_TRIGGER_PCT, uid)
        be_lock = await analyst.tuned("BREAKEVEN_LOCK_PCT", BREAKEVEN_LOCK_PCT, uid)
    except Exception:  # never break the monitor tick on a tuning read
        be_trigger, be_lock = BREAKEVEN_TRIGGER_PCT, BREAKEVEN_LOCK_PCT

    gen_ov = (_GENERATOR_EXITS.get((generator or "").lower())
              if _GENERATOR_EXITS_ON else None) or {}
    if gen_ov:
        seg_sl = gen_ov.get("slPct", seg_sl)
        seg_tgt = gen_ov.get("targetPct", seg_tgt)

    # Partial booking is PER GENERATOR (2026-08-14). The global flag remains the
    # default for anything that does not state a preference, so the bounce/NFO
    # book keeps the behaviour its backtest earned.
    _partial_on = bool(gen_ov.get("partialBook", PARTIAL_BOOK_ENABLED))

    def pick_g(key: str, default: float) -> float:
        """Generator override wins; otherwise the user's profile value."""
        if key in gen_ov:
            return float(gen_ov[key])
        return pick(key, default)

    # ── resolve the stop, then enforce the two guards ─────────────────────
    # `seg_sl` at this point is EITHER an explicit generator override or a
    # segment preference; the pick() fallback is the profile, then DEFAULTS.
    _gen_sl = "slPct" in gen_ov
    _sl = float(seg_sl) if seg_sl else pick("slPct", DEFAULTS["slPct"])

    # Guard 2 — the premise must hold. Checked BEFORE the ceiling so the
    # fallback value is itself subject to the cap.
    if gen_ov.get("requiresPartial") and not _partial_on:
        _safe = float(gen_ov.get("slPctNoPartial", MAX_INHERITED_SL_PCT))
        if _sl > _safe:
            log.warning(
                "sl_premise_broken",
                generator=generator, configured_sl_pct=_sl, applied_sl_pct=_safe,
                detail="this generator's wide stop is justified by partial "
                       "booking, which is OFF for it — tightening instead of "
                       "riding the wide stop")
            _sl, _gen_sl = _safe, False

    # Guard 1 — inherited values are capped; reviewed generator entries are not.
    if not _gen_sl and _sl > MAX_INHERITED_SL_PCT:
        log.warning(
            "sl_pct_clamped", generator=generator, segment=segment,
            requested_sl_pct=_sl, applied_sl_pct=MAX_INHERITED_SL_PCT,
            detail="inherited from profile/segment/DEFAULTS, not reviewed "
                   "against this setup's excursion distribution")
        _sl = MAX_INHERITED_SL_PCT

    _cfg = {
        "slPct": _sl / 100,
        "targetPct": (seg_tgt if seg_tgt else pick("targetPct", DEFAULTS["targetPct"])) / 100,
        "trailActivatePct": pick_g("trailActivatePct", DEFAULTS["trailActivatePct"]) / 100,
        "trailFloorPct": pick_g("trailFloorPct", DEFAULTS["trailFloorPct"]) / 100,
        # pick_g, NOT pick (2026-09-10). The buffer was the ONE trail parameter a
        # generator could not scope, while activate and floor beside it could —
        # so a `trailBufferPct` entry in _GENERATOR_EXITS was accepted and then
        # silently ignored. That asymmetry built the dead zone it was supposed to
        # prevent: bounce-news correctly scopes activate=4/floor=2 but inherited
        # the profile's buffer=10, and the trail sets
        #     new_sl = max(floor, ltp - entry*buffer)
        # so with floor 2 and buffer 10 the stop cannot leave +2% until the trade
        # peaks past +12%. Measured over 30 clean days: 320 BREAKEVEN_HIT trades
        # peaked +8.4% on average and exited at +2.0% — and 86% of them peaked in
        # the 6-12% band, i.e. entirely inside the zone where the trail was inert.
        "trailBufferPct": pick_g("trailBufferPct", DEFAULTS["trailBufferPct"]) / 100,
        "trailTargetBufferPct":
            pick_g("trailTargetBufferPct",
                   pick_g("trailBufferPct", DEFAULTS["trailTargetBufferPct"])) / 100,
        "breakevenTriggerPct": be_trigger,
        "breakevenLockPct": be_lock,
        # Absolute partial-book trigger (fraction, like everything above).
        # Generator override wins; not a profile knob — the plan's +5% is a
        # measured property of the BOOK (54.8% of trades reach it), not a
        # user preference.
        "partialAtPct": float(gen_ov.get("partialAtPct", PARTIAL_AT_PCT)) / 100,
        "partialBookEnabled": _partial_on,
    }
    # FLAT EXIT + LADDER PACKAGE. Applied LAST so it overrides every source
    # above — profile, segment, generator map and DEFAULTS alike. It no longer
    # expires (2026-09-10) and the stop is now per-generator (2026-09-21), so the
    # generator is passed through; see exit_experiment._PACKAGE_SL_BY_GEN.
    return exit_experiment.apply(_cfg, generator)


# ── DB helpers ──────────────────────────────────────────────────────────

def _now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def _load_open_for(user_id: int) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT * FROM active_trade_monitors
           WHERE user_id = :u AND status = 'OPEN'
           ORDER BY entry_time""",
        {"u": user_id},
    )
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "monitor_key": r["monitor_key"],
            "symbol": r["symbol"], "exchange": r.get("exchange", "NFO"),
            "product": r.get("product", "MIS"), "side": r["side"],
            "qty": int(r["qty"]),
            "entry": float(r["entry_price"]),
            "sl": float(r["sl"]), "target": float(r["target"] or 0) or None,
            "trailActive": bool(r["trail_active"]),
            "trailSL": float(r["trail_sl"] or 0),
            "peakLTP": float(r["peak_ltp"] or r["entry_price"]),
            "trailTargetActive": bool(r["trail_target_active"]),
            "partialBooked": bool(r.get("partial_booked")),
            "generator": r.get("generator"),
            "slLooseCount": int(r["sl_loose_count"] or 0),
            "slPctEffective": float(r["sl_pct_effective"] or 0) or None,
            "thesis": r.get("thesis"),
            "entryTime": r.get("entry_time"),
            # NIFTY changePct snapshot at open — index-reversal detector
            # reads this in the tick loop. NULL → legacy row, detector
            # falls back to per-trade SL only.
            "niftyAtEntry": (float(r["nifty_chg_pct_at_entry"])
                              if r.get("nifty_chg_pct_at_entry") is not None
                              else None),
        })
    return out


async def _persist_trail_update(t: dict[str, Any]) -> None:
    await db.execute(
        """UPDATE active_trade_monitors SET
             sl = :sl, target = :tg,
             trail_active = :ta, trail_sl = :tsl,
             peak_ltp = :peak, trail_target_active = :tta,
             sl_loose_count = :lc, sl_pct_effective = :pe,
             thesis = :th, updated_at = :now
           WHERE id = :id""",
        {
            "id": t["id"], "sl": t["sl"], "tg": t.get("target"),
            "ta": 1 if t["trailActive"] else 0,
            "tsl": t["trailSL"], "peak": t["peakLTP"],
            "tta": 1 if t["trailTargetActive"] else 0,
            "lc": t["slLooseCount"], "pe": t.get("slPctEffective"),
            "th": t.get("thesis"), "now": _now_str(),
        },
    )


# ── Public: register a paper trade ─────────────────────────────────────

async def register_trade(*, symbol: str, exchange: str = "NFO",
                          product: str = "MIS", entry_price: float, qty: int,
                          order_id: str, side: str = "BUY",
                          thesis: str = "",
                          sl: float | None = None,
                          target: float | None = None,
                          generator: str | None = None) -> dict[str, Any]:
    uid = current_uid()
    if not uid:
        raise RuntimeError("monitor.register_trade: no UID in context")
    await _ensure_partial_col()   # generator column must exist before the INSERT
    # Segment-aware exits (2026-07-16): MCX / index option / stock option each
    # use the SL%/target% the user chose for that trade type.
    try:
        from . import segment_prefs
        _seg = segment_prefs.classify(symbol=symbol, exchange=exchange)
    except Exception:  # noqa: BLE001
        _seg = None
    cfg = await _pcts(uid, segment=_seg, generator=generator)
    # Side-aware SL/Target: SELL flips the sign so a price RISE hits SL
    # (futures + naked options shorts). Explicit `sl` / `target` args
    # override the percentage computation — used by MCX commodity
    # entries which pre-compute side-correct prices at signal time.
    if sl is None:
        sl = (round(entry_price * (1 - cfg["slPct"]), 2) if side == "BUY"
              else round(entry_price * (1 + cfg["slPct"]), 2))
    if target is None:
        target = (round(entry_price * (1 + cfg["targetPct"]), 2) if side == "BUY"
                  else round(entry_price * (1 - cfg["targetPct"]), 2))
    # Snapshot NIFTY changePct so the index-reversal detector below
    # has a reference point. samco3 caches the quote response from the
    # paper_broker.open_position call seconds earlier — this is a free
    # cache hit. Best-effort; NULL means the detector skips.
    nifty_at_entry: float | None = None
    try:
        q = await samco3.get_quote("-21")  # NIFTY 50 spot token
        nifty_at_entry = float(q.get("changePct") or 0)
    except Exception:
        pass

    user_id = await users_data.ensure_user(uid)
    await db.execute(
        """INSERT INTO active_trade_monitors
            (user_id, monitor_key, symbol, exchange, product, side, qty,
             thesis, nifty_chg_pct_at_entry, generator,
             entry_price, sl, target, trail_active, trail_sl,
             peak_ltp, trail_target_active, sl_loose_count, status,
             entry_time, created_at, updated_at)
           VALUES (:u, :k, :s, :ex, :p, :side, :q, :th, :nce, :gen, :ep, :sl, :tg,
                   0, :sl, :ep, 0, 0, 'OPEN', :t, :t, :t)""",
        {
            "u": user_id, "k": order_id, "s": symbol,
            "ex": exchange, "p": product, "side": side, "q": qty,
            "th": thesis, "nce": nifty_at_entry, "gen": generator,
            "ep": entry_price, "sl": sl, "tg": target,
            "t": _now_str(),
        },
    )
    log.info("monitor_register", uid=uid, symbol=symbol, sl=sl, target=target,
             nifty_at_entry=nifty_at_entry)
    return {"id": order_id, "symbol": symbol, "entry": entry_price,
            "sl": sl, "target": target, "qty": qty,
            "niftyChgPctAtEntry": nifty_at_entry}


# ── Trailing SL math ────────────────────────────────────────────────────

# ── Time stop: REMOVED 2026-08-10, same day it was added ─────────────────────
# The holding-period finding that motivated it is real and still stands:
#
#     < 15m   183 trades   +Rs  27,859
#    15-60m   333 trades   -Rs  73,407
#     1-3h    475 trades   -Rs 319,691   <- largest single loss pool
#     3h+     427 trades   +Rs 388,932
#
# But the rule built from it was not defensible. It could not be backtested —
# only entry and exit marks are stored, never intraday ones, so there was no way
# to know how many of the 3h+ winners were underwater at the 90-minute mark, and
# that is precisely the population the rule would have closed.
#
# Its only contact with reality was a loss: deployed mid-session, it liquidated
# six aged positions in one second for -Rs 98,643, including one at exactly its
# entry price. Guards were added afterwards (a 2% adverse floor, an arming
# grace), but a rule whose entire evidence base is one self-inflicted loss should
# not be defended into a second day.
#
# If this is revisited, do it properly: record intraday marks first, so the
# "would this winner have been killed at 90 minutes?" question can actually be
# answered instead of assumed.

def _charge_aware_lock(entry: float, qty: Any, configured: float) -> float:
    """The breakeven lock pct that actually clears costs (2026-08-11).

    "Breakeven" was not breakeven: the BREAKEVEN_HIT bucket ran 20 trades at an
    average of **−₹2,416**, −₹48,325 in total, because a PERCENTAGE lock cannot
    cover a FIXED cost. At entry+3% on a ₹40 premium × 65 qty the gross gain is
    ₹78 against ~₹200 of round-trip charges — a ₹122 LOSS, booked and reported
    as a scratch. The smaller the premium, the worse it gets, which is why index
    trades dominated that bucket.

    So the lock is the GREATER of the configured percentage and whatever
    actually clears costs: charges spread over the position's notional, plus a
    spread buffer. Capped so a tiny position cannot demand an absurd lock (it
    would simply never arm, which is the honest outcome — a position that small
    cannot pay for itself and should be refused at ENTRY by the charges floor).
    """
    try:
        notional = float(entry) * float(qty or 0)
        if notional > 0:
            need = (CHARGES_PER_TRADE_INR / notional) + SPREAD_BUFFER_PCT
            return min(max(configured, need), BREAKEVEN_LOCK_CAP_PCT)
    except (TypeError, ValueError):
        pass                    # unreadable size -> keep the configured lock
    return configured


def _update_trailing(t: dict[str, Any], ltp: float, cfg: dict[str, float],
                     uid: str | None = None) -> bool:
    if not (t["entry"] * 0.05 <= ltp <= t["entry"] * 5):
        return False
    changed = False
    # Breakeven stop: once up >= BREAKEVEN_TRIGGER_PCT, ratchet the hard SL up
    # to entry+lock so a reversal exits ~flat, not at a full −slPct loss.
    # Idempotent (only raises) so it survives a monitor restart from the
    # persisted sl. Fires below trail activation.
    be_trigger = cfg.get("breakevenTriggerPct", BREAKEVEN_TRIGGER_PCT)
    be_lock = _charge_aware_lock(t["entry"], t.get("qty"),
                                 cfg.get("breakevenLockPct", BREAKEVEN_LOCK_PCT))

    be = round(t["entry"] * (1 + be_lock), 2)
    # THE LOCK MUST NEVER LAND ABOVE THE CURRENT PRICE. A charge-aware lock can
    # exceed the trigger on a small position (CRUDEOILM 298x6 needs 14.98% vs a
    # 12% trigger), and setting sl above ltp is an INSTANT stop-out — the exact
    # mis-signed-stop failure that closed a real NIFTY trade 40 seconds after
    # entry on 11-Aug. So arm only once price has actually cleared the lock plus
    # a small margin; if it never does, the breakeven simply never arms, which is
    # the honest outcome for a position too small to pay for itself.
    _arm_at = max(be_trigger, be_lock + 0.01)
    if ltp >= t["entry"] * (1 + _arm_at) and ltp > be and t["sl"] < be:
        log.info("breakeven_set", symbol=t["symbol"], old_sl=t["sl"], new_sl=be)
        t["sl"] = be
        changed = True
    if not t["trailActive"] and ltp >= t["entry"] * (1 + cfg["trailActivatePct"]):
        t["trailActive"] = True
        t["trailSL"] = round(t["entry"] * (1 + cfg["trailFloorPct"]), 2)
        changed = True
        log.info("trail_activated", symbol=t["symbol"], trail_sl=t["trailSL"])
    # Track the peak from ENTRY, not only once the trail arms (2026-08-03).
    # peakLTP used to live inside `if t["trailActive"]`, so a trade that topped
    # out between the breakeven trigger (+12%) and trail activation (+20%) never
    # recorded a peak at all — and those are exactly the trades worth studying.
    # 125 of 130 BREAKEVEN_HIT rows had peak_ltp NULL for this reason, which made
    # the dead zone impossible to measure directly (it could only be INFERRED
    # from the absence). Costs nothing and makes the next tuning decision
    # evidence-based rather than deductive.
    _peak = t.get("peakLTP") or t["entry"]
    if ltp > _peak:
        t["peakLTP"] = ltp
        changed = True
    if t["trailActive"]:
        floor = t["entry"] * (1 + cfg["trailFloorPct"])
        new_sl = max(floor, ltp - t["entry"] * cfg["trailBufferPct"])
        if new_sl > t["trailSL"]:
            t["trailSL"] = round(new_sl, 2)
            changed = True

    # ── PROPORTIONAL LOCK — BUILT 2026-09-29, DELIBERATELY OFF ──────────────
    # The measured defect: protection ARMS in the +3-13% peak band and then
    # locks at entry+1%. Over 30 days, 530 trades peaked between +3% and +13%
    # and 359 of them exited "protected" at an average of +Rs 101 (TRAIL_HIT)
    # and +Rs 388 (BREAKEVEN_HIT), while the only mechanism that locks real
    # money — the ladder, averaging +Rs 4,253 — arms at +13%, which just 20.7%
    # of trades ever reach.
    #
    # This keeps a FRACTION OF THE EXCURSION ACTUALLY ACHIEVED instead of a
    # fixed floor: peak +8% with frac 0.7 locks +5.6%, peak +4% locks +2.8%.
    # It only ever raises the stop.
    #
    # WHY IT IS OFF. Replayed on real 1-minute paths (ops/replay_exits.py,
    # which walks bars in order and reports a HURT column, unlike the 23-Sep
    # model that claimed hurt=0 on every row):
    #
    #   n=169, min-span 0.5   baseline -143,593 | lock@+2% f0.7 +107,805
    #   n=108, min-span 0.8   baseline  -70,179 | lock@+3% f0.5  +95,270
    #
    # The DIRECTION is consistent — arm early (+2-3%) and lock hard (0.7) beats
    # the current geometry; arm late (+4-5%) is worse than doing nothing. But
    # three things forbid setting it live yet:
    #   1. The optimum ACTIVATION MOVES with the sample (+2% at n=169, +3% at
    #      n=108). A parameter surface whose peak wanders is being fitted.
    #   2. Churn dwarfs the edge: +490k helped against -383k hurt for +108k net.
    #   3. It is MCX-ONLY. bounce-news is 64% of the book and 0% of this test,
    #      because only MCX symbols are replayable today. Transplanting an MCX
    #      result onto the options book is the exact error of the Rs 20 premium
    #      floor, which was a stock-only study applied to MCX.
    #
    # Held-option paths began recording 2026-09-29. Re-run the harness when
    # bounce-news has coverage, then set ITB_PROP_LOCK_ACTIVATE_PCT.
    #
    # SWITCHED ON FOR MCX, PAPER A/B, 2026-11-17. Re-run at n=234 (min-span
    # 0.8, 23-Sep..13-Oct, 225 of them mcx-momentum), sim stop/target out of
    # reach so only the lock differs from the real book:
    #   arm +2% keep 0.7  +333k (36 helped / 16 hurt, -27k)
    #   arm +3% keep 0.5  +278k (32 / 14, -26k)   <- chosen: middle of the region
    #   arm +4% keep 0.5   +79k   arm +5-8%  ~0
    # Every one of the 41 replayable trades that peaked +3..6% ended SL_HIT.
    # Positive in every leave-one-day-out (worst +131k), but 65% of it is 5
    # trades (2-3 signals x 3 accounts) and an upper bound (exact fills). Hence
    # MCX-only (ITB_PROP_LOCK_GENS) with AB10002 as the untouched control
    # (ITB_PROP_LOCK_EXEMPT_UIDS): judge it by comparing books.
    if _prop_lock_applies(t, uid):
        _pk = t.get("peakLTP") or t["entry"]
        _gain = (_pk / t["entry"] - 1) * 100 if t["entry"] else 0.0
        if _gain >= PROP_LOCK_ACTIVATE_PCT:
            _locked = round(t["entry"] * (1 + (_gain * PROP_LOCK_FRAC) / 100.0), 2)
            if _locked > t["sl"]:
                log.info("prop_lock_raised", symbol=t["symbol"], peak_pct=round(_gain, 2),
                         old_sl=t["sl"], new_sl=_locked)
                t["sl"] = _locked
                changed = True

    initial_target = t["entry"] * (1 + cfg["targetPct"])
    if ltp >= initial_target:
        if not t["trailTargetActive"]:
            t["trailTargetActive"] = True
            changed = True
            log.info("trail_target_activated", symbol=t["symbol"])
        new_target = round(ltp * (1 + cfg["trailTargetBufferPct"]), 2)
        if new_target > (t.get("target") or 0):
            t["target"] = new_target
            changed = True
    return changed


# ── SL loosen ────────────────────────────────────────────────────────────

_SYM_RE = re.compile(r"^([A-Z]+?)(?:\d{2}[A-Z]{3}\d{2}|[A-Z]{3}\d{2})")


async def _try_loosen_sl(uid: str, t: dict[str, Any]) -> bool:
    if (t.get("slLooseCount") or 0) >= MAX_LOOSEN_COUNT:
        return False
    if t["trailActive"]:
        return False
    # Never loosen a breakeven-protected trade — once the SL is at/above entry,
    # widening it back below entry would re-expose locked profit (2026-06-29).
    if t["sl"] >= t["entry"]:
        return False
    c = await corpus_data.get_corpus(uid) or {}
    start = float(c.get("starting_capital") or 100000)
    realised_today = float(c.get("realised_pnl_today") or 0)
    if -realised_today >= start * NO_LOOSEN_DAY_LOSS_PCT:
        return False
    profile = await users_data.get_profile(uid) or {}
    threshold = float(profile.get("successThreshold") or 75)
    # Look up underlying conviction in latest signals.
    try:
        from . import signals as signals_mod
        latest = await signals_mod.get_signals()
    except Exception:
        latest = {"signals": []}
    sym = t["symbol"]
    m = _SYM_RE.match(sym)
    underlying = m.group(1) if m else sym
    side = "PE" if sym.endswith("PE") else "CE"
    sig = next(
        (s for s in (latest.get("signals") or [])
         if not s.get("stale") and s.get("symbol") == underlying and s.get("side") == side),
        None,
    )
    conv = float(sig.get("convictionPct") or sig.get("success") or 0) if sig else 0
    if conv < threshold:
        return False
    old_sl = t["sl"]
    eff_pct = float(t.get("slPctEffective") or 0.10)
    t["sl"] = round(t["entry"] * (1 - eff_pct - SL_LOOSEN_PCT), 2)
    t["slLooseCount"] = (t.get("slLooseCount") or 0) + 1
    t["slPctEffective"] = eff_pct + SL_LOOSEN_PCT
    t["thesis"] = (t.get("thesis") or "") + f" · SL loosened {old_sl}→{t['sl']} (conv={conv}%)"
    log.info("sl_loosened", symbol=t["symbol"], old=old_sl, new=t["sl"], conv=conv)
    return True


# ── Reconcile active_trade_monitors against paper_positions ────────────

async def auto_register_positions(uid: str) -> None:
    user_id = await users_data.ensure_user(uid)
    positions = await paper_broker.get_positions()
    open_trades = await _load_open_for(user_id)
    pos_by_sym = {p["symbol"]: p for p in positions}
    trades_by_sym = {t["symbol"]: t for t in open_trades}
    cfg = await _pcts(uid)

    # SELF-MANAGED STRATEGIES ARE NOT ADOPTED (2026-10-06). This sweep gives any
    # unregistered paper position the profile's stop and target — for an
    # expiry-day rocket bought at Rs 10 that is a stop near Rs 9.50, plus the
    # breakeven/trail/ladder machinery, all of which close it on the first
    # wiggle and long before its 2x target. expiry_rocket books its own exits.
    # `get_positions` does not carry the generator, so read it from the table.
    # The IN-list is built from a module constant, never from input.
    _gens = ",".join(f"'{g}'" for g in sorted(SELF_MANAGED_GENERATORS))
    try:
        _self = await db.query(
            f"SELECT symbol FROM paper_positions WHERE user_id=:u AND status='OPEN' "
            f"AND generator IN ({_gens})", {"u": user_id})
        _self_syms = {r["symbol"] for r in _self}
    except Exception:  # noqa: BLE001 — unreadable ⇒ adopt nothing new this pass
        log.warning("auto_register_self_managed_unreadable", uid=uid)
        return

    # (a) New positions → register.
    for p in positions:
        if p["symbol"] in trades_by_sym or p["symbol"] in _self_syms:
            continue
        sl = round(p["entry"] * (1 - cfg["slPct"]), 2)
        target = round(p["entry"] * (1 + cfg["targetPct"]), 2)
        await db.execute(
            """INSERT INTO active_trade_monitors
                (user_id, monitor_key, symbol, exchange, product, side, qty,
                 thesis, entry_price, sl, target, trail_active, trail_sl,
                 peak_ltp, trail_target_active, sl_loose_count, status,
                 entry_time, created_at, updated_at)
               VALUES (:u, :k, :s, :ex, :pr, :side, :q, :th, :ep, :sl, :tg,
                       0, :sl, :ep, 0, 0, 'OPEN', :t, :t, :t)""",
            {
                "u": user_id, "k": p.get("id"),
                "s": p["symbol"], "ex": p.get("exchange", "NFO"),
                "pr": p.get("product", "MIS"), "side": p["side"],
                "q": int(p["qty"]), "th": p.get("thesis", ""),
                "ep": p["entry"], "sl": sl, "tg": target,
                "t": _now_str(),
            },
        )

    # (b) Re-sync drift (qty/entry changed → averaging).
    for t in open_trades:
        p = pos_by_sym.get(t["symbol"])
        if not p:
            continue
        qty_drift = abs(p["qty"] - t["qty"]) >= 1
        entry_drift = abs(p["entry"] - t["entry"]) / max(t["entry"], 0.01) >= 0.01
        if not (qty_drift or entry_drift):
            continue
        new_sl = round(p["entry"] * (1 - cfg["slPct"]), 2)
        new_target = (round(p["entry"] * (1 + cfg["targetPct"]), 2)
                      if not t["trailTargetActive"] else t.get("target"))
        await db.execute(
            """UPDATE active_trade_monitors SET
                 qty = :q, entry_price = :ep, sl = :sl, target = :tg,
                 trail_sl = CASE WHEN trail_active = 0 THEN :sl ELSE trail_sl END,
                 peak_ltp = CASE WHEN trail_active = 0 THEN :ep ELSE peak_ltp END,
                 thesis = CONCAT(COALESCE(thesis, ''), :sync),
                 updated_at = :now
               WHERE id = :id""",
            {
                "id": t["id"], "q": p["qty"], "ep": p["entry"],
                "sl": new_sl, "tg": new_target,
                "sync": f" · re-synced {t['qty']}→{p['qty']} @ ₹{t['entry']}→₹{p['entry']}",
                "now": _now_str(),
            },
        )

    # (c) Ghost flush — active monitor, no paper position.
    for t in open_trades:
        if t["symbol"] in pos_by_sym:
            continue
        await db.execute(
            """UPDATE active_trade_monitors SET
                 status = 'CLOSED_BY_BROKER', exit_reason = 'GHOST_FLUSH',
                 exit_time = :now, updated_at = :now
               WHERE id = :id""",
            {"id": t["id"], "now": _now_str()},
        )
        log.warning("ghost_flush", symbol=t["symbol"], uid=uid)


# ── Partial profit-booking ───────────────────────────────────────────────

async def _ensure_partial_col() -> None:
    global _partial_col_checked
    if _partial_col_checked:
        return
    _partial_col_checked = True
    try:
        await db.execute(
            "ALTER TABLE active_trade_monitors "
            "ADD COLUMN partial_booked TINYINT NOT NULL DEFAULT 0", {})
        log.info("partial_booked_column_added")
    except Exception:
        pass  # column already exists
    # Generator on the MONITOR row (2026-08-11). register_trade has taken a
    # `generator` arg since 08-03 but only used it to compute the initial
    # sl/target — the tick loop then resolved ONE generator-blind cfg per user,
    # so every per-generator trail/partial number silently fell back to the
    # profile. Persisting it here is what lets the tick resolve per-trade.
    try:
        await db.execute(
            "ALTER TABLE active_trade_monitors "
            "ADD COLUMN generator VARCHAR(32) NULL", {})
        log.info("generator_column_added")
    except Exception:
        pass  # column already exists


async def _partial_book(uid: str, t: dict[str, Any], ltp: float) -> bool:
    """Bank PARTIAL_BOOK_FRACTION of the position at the first +1R, reduce the
    monitored qty, and flag it so it books only once. The remainder runs on
    under the trailing/breakeven stop."""
    book_qty = int(int(t["qty"]) * PARTIAL_BOOK_FRACTION)
    if book_qty < 1 or book_qty >= int(t["qty"]):
        return False
    try:
        booked = await paper_broker.partial_close_position(
            t["symbol"], book_qty, "PARTIAL_TARGET", price=ltp)
    except Exception as e:  # noqa: BLE001
        log.error("partial_book_failed", symbol=t["symbol"], err=str(e))
        return False
    if not booked:
        return False
    t["qty"] = int(t["qty"]) - book_qty
    t["partialBooked"] = True
    await db.execute(
        "UPDATE active_trade_monitors SET qty = :q, partial_booked = 1, "
        "updated_at = :now WHERE id = :id",
        {"q": t["qty"], "now": _now_str(), "id": t["id"]})
    log.info("partial_booked", symbol=t["symbol"], booked_qty=book_qty,
             remaining=t["qty"], exit=ltp, pnl=booked.get("pnl"))
    return True


# ── Exit ────────────────────────────────────────────────────────────────

async def _exit_trade(t: dict[str, Any], reason: str) -> None:
    try:
        closed = await paper_broker.close_position(t["symbol"], reason)
    except Exception as e:
        log.error("exit_failed", symbol=t["symbol"], err=str(e))
        return
    await db.execute(
        """UPDATE active_trade_monitors SET
             status = :r, exit_reason = :r, exit_time = :now,
             exit_price = :ep, pnl = :pnl, updated_at = :now
           WHERE id = :id""",
        {"id": t["id"], "r": reason,
         "now": _now_str(),
         "ep": closed.get("exitPrice"),
         "pnl": closed.get("pnl")},
    )
    # Record how far the trade actually RAN before it exited (2026-07-31). Not
    # one of 228 closed rows carried a peak, so "should we book earlier?" was
    # unanswerable from data — the exit price alone can't distinguish a trade
    # that never moved from one that ran +40% and gave it back.
    try:
        _pk = float(t.get("peakLTP") or 0)
        # PERSIST THE STOP THAT WAS ACTUALLY IN FORCE (2026-08-15), for the same
        # reason peak_ltp is persisted above: without it the question cannot be
        # answered from data later.
        #
        # `sl` is NULL on 100% of closed rows today, and that made a real
        # question unanswerable on 15-Aug: bounce-news SL_HITs on 05/06-Aug
        # filled around -21%, and there is no way to tell whether that was a
        # stop slipping 13 points or a 30% stop working exactly as configured —
        # the configured level changed on 10-Aug and the rows do not say which
        # they carried. Post-hoc reconstruction from "what the config probably
        # was that week" is guesswork, and it produced two contradictory
        # conclusions before this gap was identified as the cause.
        #
        # Store the EFFECTIVE stop: the trail once armed, the hard SL otherwise
        # — the number the exit test actually compared against.
        _eff_sl = (max(float(t.get("sl") or 0), float(t.get("trailSL") or 0))
                   if t.get("trailActive") else float(t.get("sl") or 0))
        if _pk > 0 or _eff_sl > 0:
            await db.execute(
                "UPDATE paper_trades SET "
                "  peak_ltp = COALESCE(:pk, peak_ltp), "
                "  sl = COALESCE(:sl, sl) "
                "WHERE user_id = (SELECT id FROM users WHERE samco_uid = :u) "
                "  AND symbol = :s AND exit_time IS NOT NULL "
                "ORDER BY id DESC LIMIT 1",
                {"pk": round(_pk, 2) if _pk > 0 else None,
                 "sl": round(_eff_sl, 2) if _eff_sl > 0 else None,
                 "u": current_uid(), "s": t["symbol"]})
    except Exception as e:  # noqa: BLE001 — analytics only, never block an exit
        log.debug("peak_persist_skipped", err=str(e)[:100])
    log.info("exit", symbol=t["symbol"], reason=reason, pnl=closed.get("pnl"))


# ── Tick (per-user) ────────────────────────────────────────────────────

def _grace_widened_sl(t: dict[str, Any], effective_sl: float,
                      now: datetime | None = None,
                      grace_min: float | None = None,
                      grace_sl_pct: float | None = None) -> float:
    """The stop to TEST against, widened during the first-hour grace window.

    Pure: reads `t`, never writes it — the grace widening is transient and must
    not become the position's stop. Returns `effective_sl` unchanged unless
    EVERY condition holds. See the long note at the call site in
    `_tick_for_uid` for the evidence and for why this ships disabled.

    `grace_min` / `grace_sl_pct` default to the module settings; they are
    parameters so the safety properties can be tested without mutating env.
    """
    g_min = GRACE_MIN if grace_min is None else grace_min
    g_pct = GRACE_SL_PCT if grace_sl_pct is None else grace_sl_pct
    if g_min <= 0 or g_pct <= 0:
        return effective_sl                                   # disabled
    if (t.get("generator") or "").lower() != "bounce-news":
        return effective_sl                                   # the evidence is bounce-news only
    if (t.get("side") or "BUY").upper() != "BUY":
        return effective_sl                                   # the test below is long-only
    if t.get("trailActive"):
        return effective_sl                                   # trade has proven itself
    if effective_sl >= t["entry"]:
        return effective_sl                                   # a ratchet already lifted it
    et = t.get("entryTime")
    if not isinstance(et, datetime):
        return effective_sl                                   # unknown age ⇒ no grace
    now_naive_utc = (now or datetime.now(timezone.utc)).replace(tzinfo=None)
    age_min = (now_naive_utc - et.replace(tzinfo=None)).total_seconds() / 60.0
    if not (0 <= age_min < g_min):
        return effective_sl                                   # outside the window
    grace_sl = t["entry"] * (1 - min(g_pct, MAX_INHERITED_SL_PCT) / 100.0)
    return min(effective_sl, grace_sl)                        # only ever WIDER


STOP_REASONS = frozenset({"TRAIL_HIT", "LADDER_LOCK", "PROP_LOCK", "BREAKEVEN_HIT", "SL_HIT"})


def decide_exit(t: dict[str, Any], ltp: float, uid: str | None,
                now_utc: datetime | None = None) -> tuple[bool, str | None, float]:
    """The exit decision for one position at one price — no I/O.

    Returns (changed, reason, effective_sl). `reason` is None (hold), a stop
    label (STOP_REASONS), "TARGET_HIT" or "PROVE_IT_EXIT". Like the inline code
    it replaced, it ratchets t["sl"] / t["target"] up the ladder in place, so
    the caller persists `changed`. Call _update_trailing(t, ltp, cfg) first.

    Why each piece exists:
      * effective stop = the HIGHER of the hard SL and the trail (a binary
        "trail if active else sl" once left the charge-aware breakeven unread);
      * ratchet ladder: once the PEAK clears a rung the stop locks above entry
        and never releases what it locked;
      * grace window (off by default) only ever widens the raw entry stop;
      * labels are load-bearing — re-entry cooldowns, side pauses and the
        analyst's loss buckets key on them — so a ladder win is LADDER_LOCK,
        a proportional lock is PROP_LOCK, a stop at/above entry is
        BREAKEVEN_HIT, and only a real loss is SL_HIT;
      * prove-it runs after stop and target so a real stop keeps its label.
    """
    changed = False
    effective_sl = (max(t["sl"], t["trailSL"]) if t["trailActive"] else t["sl"])
    peak = max(t.get("peakLTP") or t["entry"], ltp)
    rung = exit_experiment.ladder(t["entry"], peak)
    if rung is not None:
        l_sl, l_tg, _n = rung
        if l_sl > effective_sl:
            effective_sl = l_sl
            t["sl"] = max(t["sl"], l_sl)
            changed = True
        if l_tg > (t.get("target") or 0):
            t["target"] = l_tg
            changed = True
    effective_sl = _grace_widened_sl(t, effective_sl, now=now_utc)

    if ltp <= effective_sl:
        if t["trailActive"] and t["trailSL"] >= t["sl"]:
            reason = "TRAIL_HIT"
        elif rung is not None and t["sl"] >= t["entry"]:
            reason = "LADDER_LOCK"
        elif _prop_lock_bound(t, uid):
            reason = "PROP_LOCK"
        elif t["sl"] >= t["entry"]:
            reason = "BREAKEVEN_HIT"
        else:
            reason = "SL_HIT"
        return changed, reason, effective_sl
    if t.get("target") and ltp >= t["target"]:
        return changed, "TARGET_HIT", effective_sl
    if exit_experiment.prove_it_due(
            t, ltp, now_utc=now_utc.replace(tzinfo=None) if now_utc else None):
        return changed, "PROVE_IT_EXIT", effective_sl
    return changed, None, effective_sl


def _subscribe_held(tokens: list[str], uid: str) -> None:
    """Stream the contracts we actually hold, so `tick_candles` builds 1-minute
    bars for them.

    WHY THIS WAS MISSING. tick_candles subscribes spot indices and MCX front
    futures — instruments with no broker chart data — but never the OPTIONS the
    book is actually long. So the one thing an exit-replay study needs, the
    intrabar path of a contract we held, existed for 2.8% of traded options.
    Every question about exit geometry ("would a 6% stop have survived the
    dip?") is unanswerable without it, and the answer only becomes available
    for trades taken AFTER collection starts — it cannot be backfilled.

    WHY IT IS SAFE TO ADD HERE — the pricing question, asked explicitly because
    the feed has poisoned stops before (MARUTI Rs 172.60 given a Rs 535.06 stop
    when a stream price became a ladder rung):

      * This exit loop never reads the stream. Every LTP in `_tick_for_uid`
        comes from `samco3.multi_quote`. Subscribing changes what gets
        RECORDED, not what gets PRICED — there is no second source to disagree.
      * `fast_peak`, the module that did turn stream ticks into ladder rungs,
        is disabled (ITB_FAST_PEAK=0) and stays that way.
      * `stream.latest()` is read only by the live sleeve, which already
        subscribes these same tokens under `exits:{uid}`, and by display code.

    Owner is per-uid because `subscribe()` REPLACES an owner's set — a shared
    owner string would make each account silently unsubscribe the others.
    """
    try:
        from app.services.grpc import stream
        stream.subscribe([t for t in tokens if t], owner=f"tick-candles:held:{uid}")
    except Exception as e:  # noqa: BLE001 — recording must never break exits
        log.debug("held_token_subscribe_failed", uid=uid, err=str(e)[:110])


async def _tick_for_uid(uid: str) -> None:
    await _ensure_partial_col()
    user_id = await users_data.ensure_user(uid)
    last = _last_auto_register.get(uid, 0.0)
    now = asyncio.get_event_loop().time()
    if now - last > AUTO_REGISTER_INTERVAL_S:
        _last_auto_register[uid] = now
        try:
            await auto_register_positions(uid)
        except Exception as e:
            log.error("auto_register_failed", err=str(e))

    open_trades = await _load_open_for(user_id)
    if not open_trades:
        _subscribe_held([], uid)      # nothing held ⇒ drop this uid's tokens
        return
    # PER-TRADE exit geometry (2026-08-11). One `_pcts(uid)` here was blind to
    # both segment and generator, so every per-generator trail/partial knob in
    # _GENERATOR_EXITS held only at REGISTRATION (baked into the row's sl/target)
    # while the tick ran everything on the profile numbers — the mcx-momentum
    # "pinning" of 08-10 never actually reached the trail. Resolve per
    # (segment, generator), cached for the tick: at most a handful of combos.
    _cfg_cache: dict[tuple[str, str], dict[str, float]] = {}

    async def _cfg_for(t: dict[str, Any]) -> dict[str, float]:
        try:
            from . import segment_prefs
            seg = segment_prefs.classify(symbol=t["symbol"],
                                         exchange=t.get("exchange") or "")
        except Exception:  # noqa: BLE001 — never break the tick on classify
            seg = None
        key = (seg or "", (t.get("generator") or "").lower())
        if key not in _cfg_cache:
            _cfg_cache[key] = await _pcts(uid, segment=seg,
                                          generator=t.get("generator"))
        return _cfg_cache[key]

    # Resolve every position's token + NIFTY in one pass, then fetch all
    # LTPs in a SINGLE multi_quote request (vs N+1 get_quote calls before
    # 2026-06-01). Net: one HTTP round-trip per tick regardless of how
    # many positions the user has open. resolve_option_token is cached
    # per-process so this is cheap on warm runs.
    nifty_token = "-21"  # NIFTY 50 spot
    resolved: list[tuple[dict, str]] = []  # (trade, token)
    for t in open_trades:
        if (t.get("exchange") or "").upper() == "MCX":
            # MCX futures resolve to the ACTIVE (non-expiring) contract, not the
            # first match — otherwise we monitor an expiring contract whose LTP
            # freezes at settlement (looked like a dead feed). Falls back to the
            # bare-name resolution. (option parsing would also fail on MCX names.)
            try:
                from . import commodity_signals as _cs
                tok = (await _cs._active_future_token(t["symbol"])
                       or await samco3._ensure_token(t["symbol"]))
            except Exception:
                tok = None
        elif re.match(r"^-?\d+_[A-Z]{2,4}$", t["symbol"] or ""):
            tok = t["symbol"]          # already a resolved token (index option) — use directly
        else:
            tok = await samco3.resolve_option_token(t["symbol"])
        if tok:
            resolved.append((t, tok))
    # Feed the held contracts to tick_candles (2026-09-29). These tokens were
    # just resolved for the quote batch, so this reuses that work rather than
    # paying token resolution again — which is the real bottleneck, not the
    # streaming.
    _subscribe_held([tok for (_, tok) in resolved], uid)

    batch_tokens = [nifty_token] + [tok for (_, tok) in resolved]
    quote_by_tok: dict[str, dict] = {}
    try:
        rows = await samco3.multi_quote(batch_tokens)
        quote_by_tok = {(r.get("token") or ""): r for r in rows}
    except Exception as e:
        log.debug("tick_multi_quote_failed", err=str(e))

    # Fetch NIFTY changePct from the batch response for the index-reversal
    # detector. Every position with a non-null niftyAtEntry will compare
    # against this single value rather than re-fetching N times.
    nq = quote_by_tok.get(nifty_token) or {}
    nifty_now: float | None = float(nq.get("changePct")) if nq.get("changePct") is not None else None

    # Cache the position-table view so we can sync ltp/unrealised back into
    # `paper_positions` after each quote — keeps /api/goal and /api/summary
    # ticking live without waiting on the dashboard's manual refresh.
    pos_rows = await db.query(
        """SELECT id, symbol, side, qty, entry_price
           FROM paper_positions WHERE user_id = :u AND status = 'OPEN'""",
        {"u": user_id},
    )
    pos_by_sym = {p["symbol"]: p for p in pos_rows}
    for (t, tok) in resolved:
        try:
            q = quote_by_tok.get(tok)
            if not q:
                # Per-token miss (rare — multi_quote drops nothing in
                # practice, but Samco can omit a row on an invalid
                # contract). Fall back to single-quote for this symbol
                # only — the rest of the tick keeps moving.
                q = await samco3.get_quote(tok)
            ltp = float(q.get("ltp") or 0)
            if ltp <= 0:
                continue
            # Mirror the fresh LTP into paper_positions.unrealised so the
            # GOAL band reflects floating P&L tick-by-tick.
            pp = pos_by_sym.get(t["symbol"])
            if pp:
                u = ((ltp - float(pp["entry_price"])) * int(pp["qty"])
                     if pp["side"] == "BUY"
                     else (float(pp["entry_price"]) - ltp) * int(pp["qty"]))
                await db.execute(
                    """UPDATE paper_positions
                       SET ltp = :ltp, unrealised = :u, updated_at = :now
                       WHERE id = :id""",
                    {"id": pp["id"], "ltp": ltp,
                     "u": round(u, 2), "now": _now_str()},
                )
            # ── Index-reversal detector ────────────────────────────────
            # Runs BEFORE the SL/target checks so the position exits
            # cleanly with reason INDEX_REVERSAL instead of waiting for
            # the per-trade SL to fire (often much further down the
            # bleed curve). Triggered when NIFTY has moved STRONGLY
            # AGAINST the position's directional thesis since open:
            #   • CE (long-bullish) bought when NIFTY was at +0.30%,
            #     NIFTY now -0.40% → shift = -0.70% (adverse) → close.
            #   • PE (long-bearish) bought when NIFTY was at -0.30%,
            #     NIFTY now +0.40% → shift = +0.70% (adverse) → close.
            # Threshold = INDEX_REVERSAL_THRESHOLD_PCT (0.5pp by
            # default). Skip indices themselves (NIFTY/BANKNIFTY etc)
            # since "vs the index" is meaningless for them. Skip rows
            # with null niftyAtEntry (legacy or quote-unavailable at
            # open) — those keep relying on per-trade SL alone.
            # Built 2026-06-01 after the 2026-05-27 incident where
            # -₹108k bled out gradually because day_peak_lock never
            # armed (peak P&L was negative from the open).
            sym_root = _SYM_RE.match(t["symbol"])
            sym_root_s = sym_root.group(1) if sym_root else t["symbol"]
            opt_side = "CE" if t["symbol"].endswith("CE") else (
                "PE" if t["symbol"].endswith("PE") else None)
            n_entry = t.get("niftyAtEntry")
            if (nifty_now is not None and n_entry is not None
                    and opt_side in ("CE", "PE")
                    and sym_root_s not in {"NIFTY", "BANKNIFTY", "FINNIFTY",
                                            "SENSEX", "MIDCPNIFTY", "BANKEX"}):
                shift = nifty_now - float(n_entry)
                adverse = ((opt_side == "CE" and shift <= -INDEX_REVERSAL_THRESHOLD_PCT)
                           or (opt_side == "PE" and shift >= INDEX_REVERSAL_THRESHOLD_PCT))
                if adverse:
                    log.warning("index_reversal_close",
                                 symbol=t["symbol"], opt_side=opt_side,
                                 nifty_at_entry=n_entry, nifty_now=nifty_now,
                                 shift_pct=round(shift, 3),
                                 threshold=INDEX_REVERSAL_THRESHOLD_PCT)
                    await _exit_trade(t, "INDEX_REVERSAL")
                    await asyncio.sleep(0.2)
                    continue

            cfg = await _cfg_for(t)
            changed = _update_trailing(t, ltp, cfg, uid)
            # Partial profit-book (plan step 3, 2026-08-11): bank half at the
            # absolute trigger (+5% default; per-generator override), then run
            # the remainder under the trail with its stop ratcheted to
            # breakeven-plus. Books once. BUY-only: for a short, a price RISE
            # is the losing direction — the old check would have booked a
            # short's loss and labelled it PARTIAL_TARGET.
            _partial_at = cfg.get("partialAtPct", PARTIAL_AT_PCT / 100)
            if (cfg.get("partialBookEnabled", PARTIAL_BOOK_ENABLED)
                    and not t["partialBooked"]
                    and (t.get("side") or "BUY").upper() == "BUY"
                    and int(t["qty"]) >= 2
                    and ltp >= t["entry"] * (1 + _partial_at)):
                if await _partial_book(uid, t, ltp):
                    changed = True
                    # REST TO BREAKEVEN-PLUS. The runner has already paid for
                    # the round trip once half is banked — never let it turn
                    # into a net loser. Charge-aware lock computed on the
                    # REMAINING qty (the conservative basis: charges spread
                    # over a halved notional need roughly twice the percent).
                    # Skipped when the lock would sit at/above the current
                    # price — an instant stop-out is the mis-signed-stop
                    # failure, not protection.
                    _be = round(t["entry"] * (1 + _charge_aware_lock(
                        t["entry"], t["qty"],
                        cfg.get("breakevenLockPct", BREAKEVEN_LOCK_PCT))), 2)
                    if ltp > _be and t["sl"] < _be:
                        log.info("post_partial_breakeven", symbol=t["symbol"],
                                 old_sl=t["sl"], new_sl=_be)
                        t["sl"] = _be
            # Pure decision (effective stop, ladder ratchet, grace window, stop /
            # target / prove-it labels) — see decide_exit. The two DB-touching
            # steps stay here: the one-time SL loosen and the exit itself.
            _ch, reason, effective_sl = decide_exit(t, ltp, uid)
            changed = changed or _ch
            exited = False
            if reason in STOP_REASONS and await _try_loosen_sl(uid, t) and ltp > t["sl"]:
                changed = True
                reason = None
            if reason:
                if reason in STOP_REASONS:
                    log.info("stop_exit", symbol=t["symbol"], reason=reason,
                             ltp=ltp, effective_sl=effective_sl,
                             entry=t["entry"], orig_sl=t["sl"],
                             trail_active=t["trailActive"])
                elif reason == "PROVE_IT_EXIT":
                    log.info("prove_it_exit", symbol=t["symbol"], ltp=ltp,
                             entry=t["entry"], peak=t.get("peakLTP"),
                             generator=t.get("generator"))
                await _exit_trade(t, reason)
                exited = True
            if changed and not exited:
                await _persist_trail_update(t)
        except Exception as e:
            log.error("tick_error", symbol=t["symbol"], uid=uid, err=str(e))
        await asyncio.sleep(PER_POSITION_PAUSE_S)

    # After per-trade trailing + unrealised refresh, check the day-peak
    # P&L lock. Runs once per uid per tick; cheap (one row write at most
    # unless a trip fires). Kept here so we never read stale unrealised.
    try:
        from . import day_peak_lock
        await day_peak_lock.tick(uid)
        await watchdog.record_ok(uid, "day_peak_lock")
    except Exception as e:
        log.error("day_peak_lock_tick_failed", uid=uid, err=str(e))
        await watchdog.record_failure(uid, "day_peak_lock", str(e))
    # Day-PROFIT lock — bank the day once combined P&L ≥ the daily target.
    # Runs after the peak lock so both see the same fresh unrealised.
    try:
        from . import day_profit_lock
        await day_profit_lock.tick(uid)
        await watchdog.record_ok(uid, "day_profit_lock")
    except Exception as e:
        log.error("day_profit_lock_tick_failed", uid=uid, err=str(e))
        await watchdog.record_failure(uid, "day_profit_lock", str(e))
    # Day-LOSS lock — flatten and stop once combined P&L ≤ −max loss.
    # The other half of the 90% math: red days must stay SMALL.
    try:
        from . import day_loss_lock
        await day_loss_lock.tick(uid)
        await watchdog.record_ok(uid, "day_loss_lock")
    except Exception as e:
        log.error("day_loss_lock_tick_failed", uid=uid, err=str(e))
        await watchdog.record_failure(uid, "day_loss_lock", str(e))


async def tick_all_users() -> None:
    """One pass over every onboarded user.

    TIMED (2026-09-29). POLL_S is deliberately 5.0 and the standing decision
    above is that lowering it is NOT the fix — a sweep that takes 2.26s cannot
    be run every second without queueing, so the tick has to get cheap FIRST.
    That precondition was never measurable: the 2.26s came from a single manual
    measurement on 2026-08-04 and nothing has reported the number since, so
    "make the tick cheap" had no way to be checked or to show progress.

    The cost here is two clock reads per user per sweep. What it buys is the
    ability to answer, from the log, whether a faster poll has become safe —
    and to notice a sweep drifting toward POLL_S, which is the point at which
    stops start being checked late exactly when the most risk is on.
    """
    import os
    from . import samco_auth
    sweep_t0 = _time.perf_counter()
    per_uid: list[tuple[str, float]] = []
    uids = await users_data.list_users()
    svc_uid = os.getenv("ITB_SERVICE_QUOTE_UID", "AB10001")
    for uid in uids:
        if not await users_data.is_onboarded(uid):
            continue
        # Own broker token if present, else the shared service quote-session
        # — so EVERY user's open paper positions get their stops/locks run,
        # not just the founder's (2026-07-03; matches _ensure_session).
        # quote_token_for (2026-11-17): a STALE own session falls back to the
        # service account too — AB10003's dead login left its stops unpriced.
        _qs = await samco_auth.quote_session_for(uid)
        if not _qs and svc_uid and svc_uid != uid:
            _st = await samco_auth.get_token_for(svc_uid)
            _qs = (svc_uid, _st) if _st else None
        if not _qs:
            continue
        # Bind under the session's OWNER: Samco 401s a header uid that does not
        # own the session. using_uid(uid) below keeps the paper book on `uid`.
        samco3.set_session(*_qs)   # bind — background tick has no request to do it
        _t0 = _time.perf_counter()
        try:
            with using_uid(uid):
                await _tick_for_uid(uid)
            await watchdog.record_ok(uid, "monitor_tick")
        except Exception as e:
            # The whole risk layer for this uid just skipped a beat —
            # the watchdog alerts if this keeps repeating (see the
            # 2026-07-01 `_re` incident: 22h of dead stops, log-only).
            log.error("user_tick_failed", uid=uid, err=str(e))
            await watchdog.record_failure(uid, "monitor_tick", str(e))
        finally:
            per_uid.append((uid, _time.perf_counter() - _t0))

    _elapsed = _time.perf_counter() - sweep_t0
    # Report only when the sweep is a meaningful share of the interval. A
    # healthy sweep is silent; the line appears exactly when the poll rate is
    # becoming the constraint, and names the account responsible.
    if _elapsed >= POLL_S * _TICK_WARN_FRAC:
        _slow = max(per_uid, key=lambda x: x[1], default=("-", 0.0))
        log.warning("monitor_sweep_slow", elapsed_s=round(_elapsed, 3),
                    poll_s=POLL_S, users=len(per_uid),
                    slowest_uid=_slow[0], slowest_s=round(_slow[1], 3),
                    detail="sweep is approaching POLL_S; stops get checked "
                           "late before they get missed")
    else:
        log.debug("monitor_sweep", elapsed_s=round(_elapsed, 3),
                  users=len(per_uid))


# ── Public start/stop ──────────────────────────────────────────────────

async def _loop() -> None:
    global _running
    while _running:
        try:
            await tick_all_users()
        except Exception as e:
            log.error("monitor_unhandled", err=str(e))
        await asyncio.sleep(POLL_S)


def announce_geometry() -> list[dict[str, Any]]:
    """Print the resolved exit geometry of every generator at startup.

    A wide stop that nobody can see is how -Rs 137,907 of SL_HIT accumulated
    over 14 days without anyone looking at the number. Guard 1 exempts explicit
    _GENERATOR_EXITS entries from the ceiling because they are the reviewed
    ones — so the price of that exemption is that they get announced, every
    boot, with the premise they depend on stated next to them.
    """
    rows: list[dict[str, Any]] = []
    for gen, ov in sorted(_GENERATOR_EXITS.items()):
        partial = bool(ov.get("partialBook", PARTIAL_BOOK_ENABLED))
        sl = float(ov.get("slPct", DEFAULTS["slPct"]))
        applied = sl
        note = ""
        if ov.get("requiresPartial") and not partial:
            applied = float(ov.get("slPctNoPartial", MAX_INHERITED_SL_PCT))
            note = ("TIGHTENED — wide stop requires partial booking, "
                    "which is off for this generator")
        elif sl > MAX_INHERITED_SL_PCT:
            note = (f"WIDE (>{MAX_INHERITED_SL_PCT:.0f}%) — permitted as a "
                    f"reviewed override; justified by partial booking")
        row = {"generator": gen, "sl_pct": applied, "partial_book": partial,
               "partial_at_pct": float(ov.get("partialAtPct", PARTIAL_AT_PCT)),
               "note": note}
        rows.append(row)
        log.info("exit_geometry", **row)
    log.info("exit_geometry_inherited_cap",
             max_inherited_sl_pct=MAX_INHERITED_SL_PCT,
             defaults_sl_pct=DEFAULTS["slPct"],
             detail="any generator not listed above inherits and is capped")
    return rows


def start() -> None:
    global _running, _task
    if _running:
        return
    _running = True
    announce_geometry()
    _task = asyncio.create_task(_loop())
    log.info("monitor_started")


def stop() -> None:
    global _running, _task
    _running = False
    if _task:
        _task.cancel()
        _task = None
    log.info("monitor_stopped")


def is_running() -> bool:
    return _running


async def get_active_trades(uid: str) -> list[dict[str, Any]]:
    user_id = await users_data.ensure_user(uid)
    return await _load_open_for(user_id)
