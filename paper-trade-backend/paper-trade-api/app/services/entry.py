"""
Entry orchestrator — paper trading. Python port of `src/core/entry.js`.

Pipeline:
  0. IST entry-window gate (09:20–15:00 Mon–Fri) — Standing Directive 2026-05-04
  1. Phantom-strike guard (Samco chain must list this strike+side)
  2. 18-gate checklist
  3. Concurrent-position cap
  4. Buying-power gate (cash on hand)
  5. paper-broker.place_order (virtual fill at LTP ± slippage)
  6. paper-broker.open_position
  7. monitor.register_trade
  8. corpus.increment_trades_today
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from . import paper_broker
from . import samco3
from .gates import run_checklist
from .user_context import require_uid
from app.repositories import corpus as corpus_data
from config.config_context import config

log = structlog.get_logger("entry")

IST = ZoneInfo("Asia/Kolkata")

# Entries only from 09:30 IST (user rule 2026-08-05, moved in from 09:35) —
# align paper with the live
# sleeve's 9:35 start; skips the choppy first ~20 min. Floors the config value.
# ENTRY START 09:20 FOR EVERY SEGMENT (2026-09-10 operator directive;
# was 09:25 from 2026-08-19, itself down from 09:30 / 09:35).
# Each earlier step moved AWAY from the opening auction's choppy spreads,
# so this one moves back toward them — the trade-off is deliberate, not an
# oversight. Live's own copy lives in live_sleeve/market_hours._ENTRY_START
# and MUST move with it: paper and live share one start by the 2026-08-19
# directive, and drift between them is what produces "eligible to fire"
# cards that the engine then rejects.
MIN_ENTRY_MINUTES = max(config.trading.auto_min_entry_mins, 9 * 60 + 20)
MAX_ENTRY_MINUTES = config.trading.auto_max_entry_mins
MAX_CONCURRENT_POSITIONS = config.trading.max_concurrent_positions

# 5-min confirmation rule (Standing Directive 2026-05-08, derived from
# the post-mortem of today's 5 stock-loss trades — every loss was a
# 10-12% adverse drift in the first 30 min of the session).
# Within the first CONFIRMATION_WINDOW_MIN minutes of the session, a
# stock-side entry only fires if the most recent COMPLETED 5-min candle
# of the underlying confirms the trade direction:
#   CE  → last 5-min candle closes UP   (close > open)
#   PE  → last 5-min candle closes DOWN (close < open)
# Indices (NIFTY/BANKNIFTY/...) skip the check — index_intel already
# does its own timing read against the index quote.
CONFIRMATION_WINDOW_MIN = 30
SESSION_OPEN_MINUTES = 9 * 60 + 15  # 09:15 IST
_INDEX_SET = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"}

# Same-symbol cooldown (Standing Directive 2026-05-08, derived from
# the ANGELONE re-entry pattern — won +₹1,600, fired again 14 seconds
# later on the same symbol, lost −₹3,400). Refuse re-entry on the same
# `optionSymbol` for COOLDOWN_MIN minutes after any close.
COOLDOWN_MIN = 30

# ── PAPER HAS NO RE-ENTRY COOLDOWNS (2026-08-18) ────────────────────────────
#
# Operator directive: "for paper trade there should not be cool off period,
# consecutive losses anything."
#
# Three gates block re-entry after a loss — the same-symbol cooldown, the
# falling-knife consecutive-loss guard, and the stopped-out-today anti-whipsaw
# rule. Each is sound for real money and each is wrong for a measurement book,
# because they are triggered BY losses and therefore suppress sampling exactly
# where the book is losing — which is the region you most need data on.
#
# Measured on 18-Aug: 6 of 8 eligible candidates were refused by these three
# while the flat-exit experiment was mid-week and starved of samples. The more
# the geometry stopped out, the fewer trades it was allowed to record.
#
# Live keeps all three. As with the conviction floor, `book` defaults to the
# STRICT behaviour so a caller that forgets it never accidentally relaxes real
# money — the failure mode this codebase has already had.
PAPER_NO_COOLDOWNS = os.getenv("ITB_PAPER_NO_COOLDOWNS", "1") == "1"
# The anti-whipsaw stop-out gate, decoupled from the blanket cooldown switch
# above (2026-09-01). PAPER_NO_COOLDOWNS is an operator directive covering
# re-entry TIMING rules; this is a different question — "this name already
# stopped out today" — and it has its own evidence. See the call site in
# place_entry for the counterfactual and the NFO/MCX split.
PAPER_STOPOUT_GATE = os.getenv("ITB_PAPER_STOPOUT_GATE", "1") == "1"


def _cooldowns_apply(book: str) -> bool:
    """Do re-entry cooldowns apply to this book?"""
    return not (book == "paper" and PAPER_NO_COOLDOWNS)

# Already-moved guard — port of the Node `realityCheck` rule that was
# missing from the Python signal generator. If the underlying has
# already moved >0.8% in the trade direction since session open, the
# move is likely played out — refuse the entry.
ALREADY_MOVED_PCT = 0.8

# Max-per-underlying-per-day cap (Standing Directive 2026-05-08, derived
# from the post-mortem). Today the system fired ANGELONE PE 2× and
# NUVAMA PE 2× — both lost on the second attempt. Refuse the THIRD
# attempt at the same underlying within the same IST trading day.
_WHIPSAW_MCX = os.getenv("ITB_WHIPSAW_MCX", "0") == "1"
MAX_TRADES_PER_UNDERLYING = int(os.getenv("ITB_MAX_TRADES_PER_UNDERLYING", "2"))

# "Don't fight the index" gate — for non-index stock entries, the trade
# direction must align with the broader market. If NIFTY is up >0.3%,
# skip every stock PE; if down >0.3%, skip every stock CE. Sideways
# indices (|change| < 0.3%) bypass the check.
INDEX_TREND_THRESHOLD_PCT = 0.3

# Per-trade risk budget — the position's MAXIMUM POSSIBLE LOSS (cost ×
# SL%) must be ≤ this fraction of the live corpus. Caps single-trade
# blowup risk WITHOUT capping cost (so high-premium contracts still
# trade, just on a smaller qty when sizing supports it). Today's MCX
# trade had ₹78k cost × 10% SL = ₹7,800 max loss = 7% of corpus =
# unacceptable. With this gate at 1.5%, the same trade would refuse.
MAX_LOSS_PER_TRADE_PCT = 1.5

# Conviction-scaled spend (user directive 2026-06-30): "don't fix the amount —
# if the system is confident, lift the amount spent on a single trade." The
# per-trade budget scales from 1× at conviction ≤75 up to this multiple at
# conviction 100, so A+ setups concentrate more capital.
HIGH_CONV_BUDGET_MULT = float(os.getenv("ITB_HIGH_CONV_BUDGET_MULT", "3.0"))

# ── HARD NOTIONAL CEILING PER TRADE (2026-08-15) ────────────────────────────
#
# The conviction multiplier above is a RISK budget: max-loss = cost x SL%. It
# bounds the loss the geometry INTENDS, and that is the assumption it rests on.
# When the stop is not enforced, the bound is fiction — and measured on this
# book it frequently is not enforced: bounce-news stops realise at -20.9% on
# the largest positions against a configured 8%, and 13 of them blew more than
# 12% past it for -Rs 131,931.
#
# So the multiplier compounds two ways at once. A 3x budget on a CHEAP contract
# with a BIG lot buys many lots — PIDILITINDAUG261660PE at Rs 36.43 with a lot
# of 1,000 was sized to qty 10,000, Rs 364,300 of notional on a book whose
# median trade is Rs 18,700. It exited at -20.8% for -Rs 76,132: a single trade
# worth 37% of that generator's entire 30-day loss.
#
# This ceiling is deliberately NOT a risk-budget refinement. It is a bound on
# what one trade can be worth when every other assumption fails, which is the
# only kind of bound that survives a stop that does not fire.
#
# CHOSEN FROM THE DISTRIBUTION, not picked round: over 895 closed trades the
# median notional is Rs 18,700 and p95 is Rs 96,177, so Rs 100,000 sits just
# above p95 and touches 2.9% of trades. Replaying those 26 trades scaled down
# to the cap improves the book by +Rs 161,027. Tighter caps score better still
# (Rs 40k -> +Rs 269,477) but reshape a third of the book, which is a large bet
# on one 30-day window; start at the tail and tighten with evidence.
MAX_TRADE_NOTIONAL_INR = float(os.getenv("ITB_MAX_TRADE_NOTIONAL_INR", "100000"))


def _cap_lots_to_notional(lots: int, lot_size: int, premium: float,
                          *, symbol: str = "") -> int:
    """Trim `lots` so lots x lot_size x premium <= MAX_TRADE_NOTIONAL_INR.

    Never returns 0: one lot is the minimum tradeable unit, so a single lot
    that already exceeds the ceiling is allowed through and logged loudly
    rather than silently refused — the alternative is a contract that can
    never trade, which is a different bug wearing the same clothes.
    """
    if MAX_TRADE_NOTIONAL_INR <= 0 or lots <= 1 or lot_size <= 0 or premium <= 0:
        return lots
    per_lot = lot_size * premium
    allowed = int(MAX_TRADE_NOTIONAL_INR // per_lot)
    if allowed >= lots:
        return lots
    capped = max(1, allowed)
    log.warning("notional_capped", symbol=symbol, wanted_lots=lots,
                capped_lots=capped, per_lot_inr=round(per_lot),
                wanted_inr=round(lots * per_lot),
                cap_inr=MAX_TRADE_NOTIONAL_INR,
                detail="conviction sizing exceeded the per-trade notional "
                       "ceiling; trimmed")
    return capped


# FIXED-RISK PAPER SIZING (2026-11-17, gap 5 of the 17-Nov diagnosis).
#
# Paper sizing was a stack of layers that override each other — conviction
# (up to 3x budget), MCX fixed 10 lots trimmed by a Rs 5k cap, index Rs 20k
# notional, and a per-account lot mandate (AB10003: 10) on top — so "one trade"
# risked anything from Rs 360 to Rs 30,110 (MCX p90 Rs 17k vs median Rs 2.5k,
# 19-Sep..13-Oct). One crude trade x 3 accounts was +Rs 160k of a +Rs 306k day:
# the book's result was decided by WHICH trade was big, not by edge.
#
# When set (> 0), every paper option entry is sized so that
#     lots x lot x premium x (generator's package stop) ~= this many rupees,
# replacing the conviction / MCX-fixed / mandate / index-equal-weight base
# sizes. The trim-only layers that follow (regime, judge, drawdown throttle, MCX
# notional cap, mistake ledger) still apply. Results then read in R.
# 0 = off (legacy layering). Paper only; live sizes itself in trader.mirror().
PAPER_RISK_PER_TRADE_INR = float(os.getenv("ITB_PAPER_RISK_PER_TRADE_INR", "0") or 0)
# Hard lot cap for fixed-risk sizing (2026-11-17). Within a minute of going live
# it sized MCX 582948_MFO at a ₹0.10 premium to 2,500 lots (187,500 units, ₹0.80
# risk per lot) on all three accounts: R / (dust premium) has no upper bound.
# The premium floor is also re-checked on the REFRESHED price inside the
# fixed-risk step — the earlier gate only saw the signal's estimate.
PAPER_FIXED_RISK_MAX_LOTS = int(os.getenv("ITB_PAPER_FIXED_RISK_MAX_LOTS", "20") or 20)


def fixed_risk_lots(risk_inr: float, lot: int, premium: float, stop_frac: float,
                    max_lots: int | None = None) -> int:
    """Whole lots whose loss at the stop is closest to `risk_inr`; never 0 —
    one lot is the minimum tradeable unit, same rule as _cap_lots_to_notional —
    and never above `max_lots` (default PAPER_FIXED_RISK_MAX_LOTS)."""
    cap = PAPER_FIXED_RISK_MAX_LOTS if max_lots is None else max_lots
    per_lot_risk = lot * premium * stop_frac
    if risk_inr <= 0 or per_lot_risk <= 0:
        return 1
    return max(1, min(cap, round(risk_inr / per_lot_risk)))


def _conviction_budget_mult(conv: float) -> float:
    """1.0 at conviction ≤75, rising linearly to HIGH_CONV_BUDGET_MULT at 100."""
    return 1.0 + (HIGH_CONV_BUDGET_MULT - 1.0) * min(1.0, max(0.0, (conv - 75) / 25))


def _ist_now() -> dict[str, Any]:
    n = datetime.now(IST)
    return {"hh": n.hour, "mm": n.minute, "mins": n.hour * 60 + n.minute,
            "weekday": n.strftime("%a")}


def _candidate_underlying(candidate: dict[str, Any]) -> str:
    """The underlying a candidate trades, for per-underlying gates (2026-11-19).

    `candidate["symbol"]` is the underlying for stock and index candidates
    ("ASIANPAINT", "NIFTY") but a DISPLAY string for MCX options
    ("SILVERM 1800 CE"), which never equals the stored underlying ("SILVERM") —
    so the one-trade-per-underlying cap and the stopped-out gate never matched
    MCX: AB10001 re-entered SILVERM 3x after the cap went to 1. The first word
    is the underlying in every form."""
    raw = (candidate.get("symbol") or "").strip()
    if raw:
        return raw.split()[0].upper()
    return _underlying_of(candidate.get("optionSymbol") or "")


async def _check_max_per_underlying(uid: str, candidate: dict[str, Any],
                                    book: str = "paper") -> dict[str, Any]:
    """Refuse a third entry on the same underlying (e.g. ANGELONE) in
    the same IST trading day. Counts both still-OPEN positions and
    already-CLOSED trades so even after a position closes the cap holds."""
    from app.repositories import users as users_data

    underlying = _candidate_underlying(candidate)
    if not underlying:
        return {"ok": True, "reason": "no underlying derivable"}

    user_id = await users_data.ensure_user(uid)

    # Closed + still-open on the same underlying today. Prefix match: every
    # option for an underlying starts with it. Which TABLES that means depends
    # on the book — see book_scope.
    from app.services import book_scope
    n = await book_scope.traded_today(user_id, underlying, book)
    if n >= MAX_TRADES_PER_UNDERLYING:
        return {"ok": False,
                "reason": f"{underlying} already has {n} trade(s) today "
                          f"(closed + open) — cap is {MAX_TRADES_PER_UNDERLYING} "
                          f"per underlying per day (rule 2026-05-08)"}
    return {"ok": True, "reason": f"{underlying} has {n} trade(s) so far"}


# MCX options-only (2026-07-07, user directive): single-contract MCX FUTURES
# don't cover brokerage on an intraday buy/sell, so restrict MCX to options.
# Default ON; set ITB_MCX_OPTIONS_ONLY=0 to re-allow MCX futures.
MCX_OPTIONS_ONLY = os.getenv("ITB_MCX_OPTIONS_ONLY", "1") == "1"


async def _check_mcx_options_only(candidate: dict[str, Any]) -> dict[str, Any]:
    """Block MCX single-contract (futures) entries — MCX trades options only."""
    if not MCX_OPTIONS_ONLY:
        return {"ok": True, "reason": ""}
    seg = (candidate.get("segment") or "").upper()
    itype = (candidate.get("instrumentType") or "").lower()
    if seg == "MCX" and itype != "option":
        return {"ok": False,
                "reason": "MCX single-contract futures disabled — intraday buy/sell "
                          "doesn't cover brokerage; MCX trades the option chain only."}
    return {"ok": True, "reason": ""}


async def _check_recent_stopout(uid: str, candidate: dict[str, Any],
                                book: str = "paper") -> dict[str, Any]:
    """Anti-whipsaw (2026-07-01): refuse re-entry on an underlying that already
    STOPPED OUT (SL_HIT) today. Stops the desk chasing a name that just hit its
    stop — e.g. shorting NATURALGAS into a bounce, over and over."""
    from app.repositories import users as users_data
    underlying = _candidate_underlying(candidate)
    if not underlying:
        return {"ok": True, "reason": "no underlying derivable"}
    user_id = await users_data.ensure_user(uid)
    from app.services import book_scope

    # MCX ENFORCEMENT IS OPT-IN (2026-08-10). Until today this rule was BLIND on
    # MCX: those rows store a numeric token and the match was a readable prefix,
    # so no commodity re-entry was ever caught. Resolving `underlying` made them
    # visible — and the history then said the rule would have been WRONG here:
    # the 10 underlying-days it could not see net **+Rs 37,565**, not a loss.
    # One day carries it (CRUDEOIL 04-Aug, 17 trades, +Rs 39,932); the other
    # nine sum to -Rs 2,367 and six are negative. Ambiguous evidence is not a
    # reason to start refusing commodity trades that historically made money, so
    # visibility ships now and enforcement waits for a decision.
    if (candidate.get("exchange") or "").upper() == "MCX" and not _WHIPSAW_MCX:
        return {"ok": True, "reason": f"{underlying}: MCX whipsaw rule not enforced"}

    if await book_scope.stopouts_today(user_id, underlying, book) > 0:
        return {"ok": False,
                "reason": f"{underlying} already stopped out (SL_HIT) today — not chasing the whipsaw"}
    return {"ok": True, "reason": f"{underlying} no stop-out today"}


async def _check_max_trades_per_day(uid: str,
                                    book: str = "live") -> dict[str, Any]:
    """Hard daily cap on fires. Uses two independent sources so the
    cap survives both a corpus-reset bug (trades_today resets to 0)
    AND a missed-increment bug (rare but has happened):

      A) corpus_accounts.trades_today  — fast path, incremented at fire
      B) COUNT(open monitors entered today) + COUNT(closed today)
         — defence-in-depth derived from the source of truth tables

    We take MAX(A, B) so any drift between the two errs on the side of
    refusing extra trades. Profile.maxTradesPerDay = NULL / 0 is
    treated as 'no cap'.

    ``book`` defaults to "live" on purpose. Paper's cap was removed on
    2026-08-31 by operator directive, and this file has been burned before by a
    paper relaxation reaching real money — so a caller that forgets to say which
    book it is gets the STRICT answer, never the loose one. Same contract as
    ``_conviction_window_check`` below.
    """
    from app.repositories import users as users_data
    from app.repositories import corpus as corpus_data
    from app.database import client as db

    if book == "paper" and not corpus_data.PAPER_DAY_TRADE_CAP_ON:
        # ONE flag governs BOTH paper caps. There are two, and removing only
        # this one leaves the account still refused: `corpus.can_trade` carries
        # an independent copy that fails checklist gates 15 and 18. They are
        # tied to the same switch here so they can never disagree.
        return {"ok": True, "reason": "paper has no daily trade cap"}

    profile = await users_data.get_profile(uid) or {}
    max_per_day = int(profile.get("maxTradesPerDay") or 0)
    if max_per_day <= 0:
        return {"ok": True, "reason": "no daily cap configured"}

    c = await corpus_data.get_corpus(uid) or {}
    trades_today = int(c.get("trades_today") or 0)

    user_id = await users_data.ensure_user(uid)
    today_ist = datetime.now(IST).date().isoformat()
    derived = await db.query_one(
        """SELECT
             (SELECT COUNT(*) FROM active_trade_monitors
                WHERE user_id = :u AND DATE(entry_time) = :d) AS opened_today,
             (SELECT COUNT(*) FROM paper_trades
                WHERE user_id = :u AND DATE(exit_time) = :d) AS closed_today""",
        {"u": user_id, "d": today_ist},
    ) or {}
    opened_today = int(derived.get("opened_today") or 0)
    closed_today = int(derived.get("closed_today") or 0)
    # opened_today already includes ones that later closed today, so
    # using just opened_today gives us today's total fires.
    derived_count = opened_today

    fires_today = max(trades_today, derived_count)
    if fires_today >= max_per_day:
        return {"ok": False,
                "reason": f"daily cap reached: {fires_today} trades fired today "
                          f"(cap {max_per_day}; counter={trades_today}, "
                          f"derived={derived_count}, closed_today={closed_today})"}
    return {"ok": True,
            "reason": f"{fires_today}/{max_per_day} fires used today"}


def _underlying_of(option_symbol: str) -> str:
    """Strip date+strike+side from the option symbol — matches the same
    helper in trade-postmortem/services/analyzer.py."""
    import re
    m = re.match(r"^([A-Z]+?)(?:\d{2}[A-Z]{3}\d{2}|[A-Z]{3}\d{2})\d+(?:CE|PE)$",
                 option_symbol)
    return m.group(1) if m else option_symbol


async def _check_dont_fight_index(candidate: dict[str, Any]) -> dict[str, Any]:
    """For non-index stock entries: refuse counter-trend bets only when the
    market is CONFIRMED trending — the regime gate (plan step 6, 2026-08-11).

    The old rule refused PE whenever NIFTY was up 0.3% and CE whenever it was
    down 0.3%. But the book's strategy is MEAN-REVERSION: it buys CE on
    beaten-down names, which by construction happens on red days — so a −0.35%
    drift (noise, not trend) killed every stock bounce, while June's profitable
    weeks traded exactly that band. A trend rule was cancelling a
    mean-reversion strategy (see the bounce-not-trend finding).

    regime.classify() is a strictly stronger trend test than one index's day
    change: TRENDING requires |avg %chg across NIFTY/BANKNIFTY/SENSEX| ≥ 0.6%
    with 2/3 agreeing, and a 30-min intraday-shift detector promotes real
    afternoon turns that day-change misses. The −₹51k session this gate exists
    for (55 counter-trend puts into a +1.08% rally) still classifies
    TRENDING_UP — that protection is retained; only the 0.3-0.6% noise band,
    where the bounce edge actually lives, is reopened. RANGE / MIXED /
    VOLATILE impose no directional veto (VOLATILE already raises the
    conviction bar via regime_params instead)."""
    import os
    if os.getenv("ITB_RELAX_FIGHTS_INDEX") == "1":
        return {"ok": True, "reason": "relaxed_fights_index"}
    # MCX commodities don't correlate with NIFTY — crude/gas/metals trade on their
    # own drivers. The NIFTY trend gate is meaningless for them.
    if (candidate.get("segment") or "").upper() == "MCX":
        return {"ok": True, "reason": "commodity — NIFTY trend N/A"}
    underlying = candidate.get("symbol") or ""
    if underlying in _INDEX_SET:
        return {"ok": True, "reason": "index — handled by index_intel"}
    try:
        from . import regime as _regime_mod
        rc = await _regime_mod.classify()
    except Exception:
        return {"ok": True, "reason": "regime unavailable — gate bypassed"}
    reg = (rc.get("regime") or "").upper()
    side = candidate.get("side")
    _detail = (f"{reg} (avg {rc.get('trend_pct'):+.2f}%"
               f"{', shift ' + format(rc.get('intraday_shift_pct'), '+.2f') + '%/30m' if rc.get('intraday_shift_pct') is not None else ''})")
    if reg == "TRENDING_UP" and side == "PE":
        return {"ok": False,
                "reason": f"regime {_detail} — fighting a confirmed uptrend "
                          f"with PE on {underlying}"}
    if reg == "TRENDING_DOWN" and side == "CE":
        return {"ok": False,
                "reason": f"regime {_detail} — fighting a confirmed downtrend "
                          f"with CE on {underlying}"}
    return {"ok": True, "reason": f"regime {_detail} — no directional veto for {side}"}


# ── Directional-risk gates (added 2026-06-25 after the −₹51k counter-trend
# session). Both are SYSTEM safeties — they run in threshold-only mode too. ──
SIDE_SL_STREAK_LIMIT = int(os.getenv("ITB_SIDE_SL_STREAK", "4"))
MAX_SAME_SIDE_POSITIONS = int(os.getenv("ITB_MAX_SAME_SIDE", "8"))

# Correlated-index bucket (2026-07-02): NIFTY/BANKNIFTY/FINNIFTY/SENSEX/…
# move together — N same-side index-option positions are ONE directional
# bet sized N×, not N independent trades. That morning 14 gap-up CEs
# passed the gates (the old cap exempted indices entirely) and bled as
# one when the move faded. All index options share a single same-side
# cap, regardless of which index each is on.
MAX_CORRELATED_INDEX_POSITIONS = int(os.getenv("ITB_MAX_CORRELATED_INDEX", "4"))
# BANKEX belongs in the bucket even though it isn't an entry universe
# member (_INDEX_SET) — legacy/manual positions on it still correlate.
_CORRELATED_INDEX_ROOTS = tuple(
    sorted(_INDEX_SET | {"BANKEX"}, key=len, reverse=True))


def _correlated_index_root(option_symbol: str) -> str | None:
    """``BANKNIFTY28JUL2658400CE`` → ``BANKNIFTY``; stock options → None.
    Longest-prefix match so BANKNIFTY never half-matches another root."""
    for root in _CORRELATED_INDEX_ROOTS:
        if option_symbol.startswith(root):
            return root
    return None


async def _check_side_sl_streak(uid: str, candidate: dict[str, Any],
                                book: str = "paper") -> dict[str, Any]:
    """Fighting-the-tape breaker: if the most-recent closed trades on this
    option side TODAY are an unbroken run of >= SIDE_SL_STREAK_LIMIT
    SL_HITs, the side is wrong for the regime — pause it for the session.
    On 2026-06-23 the agent took 23 PE SL_HITs into a +1.08% rally."""
    side = candidate.get("side")
    if side not in ("CE", "PE") or (candidate.get("symbol") or "") in _INDEX_SET:
        return {"ok": True, "reason": "index/no-side — streak gate n/a"}
    from app.repositories import users as users_data
    from app.services import book_scope
    user_id = await users_data.ensure_user(uid)
    reasons = await book_scope.side_exits_today(user_id, side, book,
                                                limit=SIDE_SL_STREAK_LIMIT)
    if len(reasons) >= SIDE_SL_STREAK_LIMIT and all(
            (r == "SL_HIT") for r in reasons):
        return {"ok": False,
                "reason": f"last {SIDE_SL_STREAK_LIMIT} {side} trades today all "
                          f"SL_HIT — {side} paused for the session (fighting the tape)"}
    return {"ok": True, "reason": f"{side} streak ok"}


async def _check_directional_cap(uid: str, candidate: dict[str, Any],
                                 book: str = "paper") -> dict[str, Any]:
    """Cap net same-direction option exposure. 55 simultaneous same-side
    puts on 2026-06-23 turned one adverse index move into a −₹51k day.

    Index candidates (2026-07-02) get their own, tighter cap: every open
    same-side position across the correlated-index bucket counts as one
    slot, whichever index it's on — 14 gap-up CEs spread over 4 indices
    were still one bet. Both caps are analyst-tunable (#10)."""
    side = candidate.get("side")
    if side not in ("CE", "PE"):
        return {"ok": True, "reason": "no option side — cap n/a"}
    from app.services import analyst, book_scope
    open_list = await book_scope.open_positions(uid, book)
    if (candidate.get("symbol") or "") in _INDEX_SET:
        cap = int(await analyst.tuned("MAX_CORRELATED_INDEX_POSITIONS",
                                      MAX_CORRELATED_INDEX_POSITIONS))
        same = sum(1 for p in open_list
                   if str(p.get("symbol") or "").endswith(side)
                   and _correlated_index_root(str(p.get("symbol") or "")))
        if same >= cap:
            return {"ok": False,
                    "reason": f"{same} open {side} positions across correlated "
                              f"indices ≥ cap {cap} — one directional bet, "
                              f"not {same} independent trades"}
        return {"ok": True, "reason": f"index bucket {same}/{cap} {side} open"}
    cap = int(await analyst.tuned("MAX_SAME_SIDE", MAX_SAME_SIDE_POSITIONS))
    same = sum(1 for p in open_list if str(p.get("symbol") or "").endswith(side))
    if same >= cap:
        return {"ok": False,
                "reason": f"{same} open {side} positions ≥ cap "
                          f"{cap} — directional concentration"}
    return {"ok": True, "reason": f"{same}/{cap} {side} open"}


NET_DELTA_BUDGET_INR = float(os.getenv("ITB_NET_DELTA_BUDGET_INR", "100000"))


async def _check_net_delta_budget(uid: str, candidate: dict[str, Any],
                                  book: str = "paper") -> dict[str, Any]:
    """Rupee-exposure budget (2026-07-02) — the position-COUNT caps can't
    tell four small CEs from four deep-ITM ones. Net directional exposure
    proxy = Σ premium×qty, signed (+CE / −PE), across open option
    positions; the candidate adds one lot at its premium. |net| must stay
    within the tunable budget. Premium×qty is a delta PROXY (true delta
    isn't exposed here) — it overweights ITM and underweights far-OTM, but
    it moves in the right direction and it's computable every tick."""
    side = candidate.get("side")
    if (candidate.get("instrumentType") or "option") != "option" or side not in ("CE", "PE"):
        return {"ok": True, "reason": "not a long option — delta budget n/a"}
    from app.services import analyst
    from app.repositories import users as users_data
    budget = float(await analyst.tuned("NET_DELTA_BUDGET_INR", NET_DELTA_BUDGET_INR))
    user_id = await users_data.ensure_user(uid)
    from app.services import book_scope
    net = await book_scope.net_delta_exposure(user_id, book)
    prem = float(candidate.get("premium") or 0)
    lot = int(candidate.get("lotSize") or 0) or 50
    add = prem * lot * (1 if side == "CE" else -1)
    if abs(net + add) > budget:
        return {"ok": False,
                "reason": (f"net directional exposure ₹{net:,.0f} + this trade "
                           f"₹{add:,.0f} would exceed the ₹{budget:,.0f} budget")}
    return {"ok": True, "reason": f"net exposure ₹{net + add:,.0f} within ₹{budget:,.0f}"}


RS_FLOOR_PCT = float(os.getenv("ITB_RS_FLOOR_PCT", "0.3"))
# GENERATOR-AWARE RELATIVE STRENGTH (2026-08-12, user directive).
#
# The alignment rule below is a MOMENTUM test, and applying it to a
# MEAN-REVERSION generator cancels the strategy: `bounce-news` exists to buy
# CE on a beaten-down name expecting a bounce, and the 0.3% floor refused
# exactly that — TITAN CE (62% conviction, in-window, affordable) was refused
# for "TITAN is DOWN -1.68%", which IS the setup, not a disqualification. As
# written it only permitted CE on stocks already rising, i.e. it silently
# converted the bounce book into a momentum book on the call side.
#
# This was the THIRD instance of the same trend-vs-mean-reversion
# contradiction, all at the same 0.3% threshold; the other two (the signals
# pre-filter and _check_dont_fight_index) were replaced by the regime gate on
# 08-11. Evidence behind the original rule, stated fairly: three trades on
# 2026-06-23 (DIVISLAB / INDUSINDBK / NYKAA) that stopped out. n=3, from June,
# before every exit-geometry fix since, and never re-measured.
#
# So the rule is kept where it is right — momentum/trend generators still
# require alignment — and inverted where it was wrong. For bounce generators
# an adverse move is the ENTRY CONDITION; only a genuine freefall is refused,
# because "beaten down" and "in free fall" are different trades and catching a
# knife is the real risk the June anecdote was reaching for.
BOUNCE_GENERATORS = {"bounce-news", "mcx-bounce"}
RS_FREEFALL_PCT = float(os.getenv("ITB_RS_FREEFALL_PCT", "5.0"))


async def _check_relative_strength(candidate: dict[str, Any]) -> dict[str, Any]:
    """Relative-strength gate (2026-06-29, generator-aware 2026-08-12).

    Momentum/trend generators: don't buy CALLS on a stock that is itself
    FALLING, or PUTS on one that is RISING — a stock diverging from its
    option's direction is working against you.

    Bounce (mean-reversion) generators: the adverse move IS the setup, so
    direction is not a veto. Only a FREEFALL (beyond RS_FREEFALL_PCT) is
    refused — that is a news-driven collapse, not a bounce candidate."""
    side = candidate.get("side")
    underlying = candidate.get("symbol") or ""
    if side not in ("CE", "PE") or underlying in _INDEX_SET:
        return {"ok": True, "reason": "index/no-side — RS gate n/a"}
    try:
        q = await samco3.get_quote(underlying)
    except Exception:
        return {"ok": True, "reason": "stock quote error — RS bypassed"}
    if not q or float(q.get("ltp") or 0) <= 0:
        return {"ok": True, "reason": "stock price unavailable — RS bypassed"}
    chg = float(q.get("changePct") or 0)
    gen = str(candidate.get("generator") or "").lower()

    if gen in BOUNCE_GENERATORS:
        if side == "CE" and chg <= -RS_FREEFALL_PCT:
            return {"ok": False,
                    "reason": f"{underlying} is in FREEFALL {chg:.2f}% — a collapse, "
                              f"not a bounce (freefall floor {RS_FREEFALL_PCT}%)"}
        if side == "PE" and chg >= RS_FREEFALL_PCT:
            return {"ok": False,
                    "reason": f"{underlying} is SPIKING +{chg:.2f}% — a squeeze, "
                              f"not a fade (freefall floor {RS_FREEFALL_PCT}%)"}
        return {"ok": True,
                "reason": f"{underlying} {chg:+.2f}% — mean-reversion setup for "
                          f"{side}; direction is the thesis, not a veto"}

    if side == "CE" and chg < -RS_FLOOR_PCT:
        return {"ok": False,
                "reason": f"{underlying} is DOWN {chg:.2f}% — weak stock, skip CE "
                          f"(relative-strength floor {RS_FLOOR_PCT}%)"}
    if side == "PE" and chg > RS_FLOOR_PCT:
        return {"ok": False,
                "reason": f"{underlying} is UP +{chg:.2f}% — strong stock, skip PE "
                          f"(relative-strength floor {RS_FLOOR_PCT}%)"}
    return {"ok": True, "reason": f"{underlying} {chg:+.2f}% aligns with {side}"}


EDGE_WINRATE_FLOOR = float(os.getenv("ITB_EDGE_WINRATE_FLOOR", "38"))


async def _setup_factors(side: str) -> tuple[str, str] | None:
    """(time_factor, trend_factor) for the current moment — the edge-map
    bucket key shared by the edge filter and the shadow-only gate. None
    when NIFTY is unavailable (callers bypass rather than guess)."""
    try:
        nchg = float((await samco3.get_quote("-21")).get("changePct") or 0)
    except Exception:
        return None
    ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    time_factor = "lunch_window" if 12 <= ist.hour < 14 else "momentum_window"
    if (side == "CE" and nchg > 0.3) or (side == "PE" and nchg < -0.3):
        trend_factor = "with_trend"
    elif (side == "PE" and nchg > 0.3) or (side == "CE" and nchg < -0.3):
        trend_factor = "against_trend"
    else:
        trend_factor = "trend_neutral"
    return time_factor, trend_factor


async def _check_edge_profile(uid: str, candidate: dict[str, Any]) -> dict[str, Any]:
    """Selectivity gate (2026-06-29) — the analyst's learned edge map applied
    live. Reject a candidate whose setup bucket (time-of-day × trend alignment)
    has historically won LESS than EDGE_WINRATE_FLOOR%. This is how the agent
    climbs toward the win-rate goal: take only setups proven to win, refuse the
    rest. Adapts automatically as the analyst accumulates more sessions.

    Per-user (2026-07-06): edge map AND floor are read for THIS user — each
    user's own conviction model has its own edge, so they never gate each other."""
    side = candidate.get("side")
    if side not in ("CE", "PE") or (candidate.get("symbol") or "") in _INDEX_SET:
        return {"ok": True, "reason": "index/no-side — edge filter n/a"}
    from app.services import analyst
    prof = await analyst.edge_profile(uid)
    if not prof:
        return {"ok": True, "reason": "no edge history yet — gate idle"}
    # live floor — approved analyst auto-tuning proposals (#10) override the env default
    floor = await analyst.tuned("EDGE_WINRATE_FLOOR", EDGE_WINRATE_FLOOR, uid)
    factors = await _setup_factors(side)
    if factors is None:
        return {"ok": True, "reason": "NIFTY unavailable — edge gate bypassed"}
    applicable = [prof[f] for f in factors if f in prof]
    if not applicable:
        return {"ok": True, "reason": "insufficient edge samples for this setup"}
    weakest = min(applicable, key=lambda x: x["win_rate"])
    # Walk-forward guard (#9): only block on a losing edge that's CONFIRMED
    # out-of-sample (validated) or backed by a large sample — never on an
    # unvalidated recent fluke, which would reject perfectly good setups.
    confirmed = weakest.get("validated") is True or weakest.get("n", 0) >= 30
    if weakest["win_rate"] < floor and confirmed:
        tag = "validated" if weakest.get("validated") is True else f"n={weakest['n']}"
        return {"ok": False,
                "reason": f"edge filter: '{weakest['factor']}' setups win only "
                          f"{weakest['win_rate']:.0f}% ({tag}, <{floor:.0f}% "
                          f"floor) — low-probability, skipped"}
    return {"ok": True,
            "reason": f"edge ok ({weakest['factor']} {weakest['win_rate']:.0f}% win, "
                      f"validated={weakest.get('validated')})"}


# ── Long-option demotion + payoff asymmetry (2026-07-02) ─────────────────
# The lifetime long-option book: 287 SL_HITs for −₹788k vs 190 TRAIL_HITs
# for +₹539k — avg loss ≈ avg win at a ~45% hit rate, negative EV by
# construction. Two gates attack that arithmetic directly:
#   • shadow-only: long options carry NO capital until their setup bucket
#     has EARNED it (validated win-rate over a real sample). Index signals
#     normally never reach this gate — the auto-trader expresses them as
#     credit spreads upstream.
#   • payoff ratio: even a proven bucket must offer reward ≥ floor × risk
#     (targetPct vs slPct) — at 45% hit rate a 2:1 payoff is positive EV,
#     the default 50/30 (1.67:1) is not.
LONG_OPTIONS_SHADOW_ONLY = os.getenv("ITB_LONG_OPTIONS_SHADOW_ONLY", "1") == "1"
# 2026-07-09: user directive — turn STOCK option buying back on (it was parked to
# shadow by the Jul-2 spread pivot). When on, single-stock long options bypass the
# shadow-only proof gate and trade real; index stays credit-spreads, and the
# payoff-ratio gate (reward ≥ floor×risk) still applies as protection.
STOCK_BUYING_REAL = os.getenv("ITB_STOCK_BUYING_REAL", "0") == "1"
# 2026-07-10: same for MCX commodity option buys (NATURALGAS/CRUDEOIL/…) — they
# were parked to shadow and excluded from the stock carve-out. When on, MCX long
# options trade real again; each user's `enableMcx` toggle still gates them.
MCX_BUYING_REAL = os.getenv("ITB_MCX_BUYING_REAL", "0") == "1"

# Paper-aggressive posture (user 2026-07-20, "loosen PAPER only"). Paper's job is
# to REHEARSE the strategy and build a track record, so the money-protection
# quality gates that STARVE it to ~0 trades/day (edge filter, payoff-ratio,
# concentration cap) are relaxed on the PAPER path only. LIVE is untouched — it
# runs its own gates in app/live_sleeve/{trader,execute}.py, and the paper→live
# mirror re-applies those, so real money keeps every protection. Default ON;
# set ITB_PAPER_RELAX_GATES=0 to restore the strict paper posture.
PAPER_RELAX_GATES = os.getenv("ITB_PAPER_RELAX_GATES", "1") not in ("0", "off", "")

# Mistake-ledger enforcement on the REAL entry path (2026-07-13, "let the ledger
# bite"). "1"/on = an escalated lesson (≥3 hits) or `avoid` VETOES the fire and a
# soft lesson DOWNSIZES it; "0"/"off" = learn-only (orchestration shadow still
# logs, but the live path ignores the ledger — the pre-2026-07-13 behavior).
LEDGER_ENFORCE = os.getenv("ITB_LEDGER_ENFORCE", "1") not in ("0", "off", "")
_INDEX_UNDERLYINGS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY", "BANKEX"}
EDGE_PROVEN_WINRATE = float(os.getenv("ITB_EDGE_PROVEN_WINRATE", "55"))
EDGE_PROVEN_MIN_N = int(os.getenv("ITB_EDGE_PROVEN_MIN_N", "30"))
PAYOFF_RATIO_FLOOR = float(os.getenv("ITB_PAYOFF_RATIO_FLOOR", "2.0"))


def _parse_lot_mandate(spec: str) -> dict[str, int]:
    """Parse ``"UID:LOTS,UID:LOTS"`` → ``{UID: lots}``. Per-user PAPER option
    lot mandate (user directive 2026-07-13): showcase accounts buy a fixed lot
    COUNT so low-premium option positions aren't dust. Sized at the REAL
    ScripMaster exchange lot and capped by available cash so a huge-lot
    commodity (SILVER lot ≈ ₹2.1L) can't exceed the corpus. PAPER path only."""
    out: dict[str, int] = {}
    for part in (spec or "").split(","):
        u, _, n = part.strip().partition(":")
        if u and n:
            try:
                out[u.strip().upper()] = max(1, int(n))
            except ValueError:
                pass
    return out


PAPER_LOT_MANDATE = _parse_lot_mandate(os.getenv("ITB_PAPER_LOT_MANDATE", "AB10003:10"))
# Equal-weight rupee budget per INDEX paper entry (2026-08-12). Overrides the
# lot mandate and segment lot preference for indices ONLY — a fixed lot COUNT
# cannot give equal weight across contracts whose per-lot cost differs 9x. Set
# 0 to disable and fall back to lot-count sizing. See the block in place_entry.
PAPER_INDEX_BUDGET_INR = float(os.getenv("ITB_PAPER_INDEX_BUDGET_INR", "20000"))


async def _check_shadow_only(uid: str, candidate: dict[str, Any]) -> dict[str, Any]:
    """Long options are shadow-only until the current setup bucket is
    PROVEN: walk-forward validated, win-rate ≥ EDGE_PROVEN_WINRATE and
    sample ≥ EDGE_PROVEN_MIN_N. Rejected candidates still get recorded as
    shadows by the auto-trader, so a bucket can earn its way back in.
    Per-user (2026-07-06): proof is judged from THIS user's own edge."""
    if not LONG_OPTIONS_SHADOW_ONLY:
        return {"ok": True, "reason": "shadow-only mode disabled"}
    side = candidate.get("side")
    if (candidate.get("instrumentType") or "option") != "option" or side not in ("CE", "PE"):
        return {"ok": True, "reason": "not a long option — demotion n/a"}
    # Stock carve-out (user 2026-07-09): single-stock long options trade REAL
    # again, bypassing the proof gate. Index (→ spreads) keeps its rules.
    if STOCK_BUYING_REAL:
        underlying = (candidate.get("symbol") or "").upper()
        seg = (candidate.get("segment") or "").upper()
        if seg != "MCX" and underlying not in _INDEX_UNDERLYINGS:
            return {"ok": True, "reason": "stock option buying re-enabled (real)"}
    # MCX carve-out (user 2026-07-10): commodity long options trade REAL again
    # (per-user enableMcx still gates them upstream).
    if MCX_BUYING_REAL and (candidate.get("segment") or "").upper() == "MCX":
        return {"ok": True, "reason": "MCX option buying re-enabled (real)"}
    # Index carve-out, PAPER only (2026-07-29). The 2026-07-20 "loosen PAPER
    # only" directive added an index buy-fallback in auto_trader: when no
    # credit spread clears the credit/RoR bars, paper BUYS the option instead
    # so the index book actually trades. That fallback was dead code from the
    # day it landed — it calls place_entry, which lands here, and index was the
    # one segment never given a carve-out (stock got one 07-09, MCX 07-10). So
    # every index candidate fell through to the proof gate below and was
    # refused, and the refusal was invisible because auto_trader reported the
    # SPREAD's rejection instead. Worse, the gate is unescapable by design:
    # proof needs a validated bucket at ≥EDGE_PROVEN_WINRATE over n≥
    # EDGE_PROVEN_MIN_N, but a bucket that is never allowed to trade never
    # accumulates n. AB10001's `with_trend` bucket sat at 30% over n=10 for
    # weeks with zero index fires. PAPER's job is to REHEARSE and build that
    # track record, so it takes the trade; LIVE is untouched (it runs its own
    # gates in app/live_sleeve/{trader,execute}.py, and the paper→live mirror
    # re-applies them — real money keeps its spreads-only posture).
    # WIDENED FROM INDEX-ONLY TO EVERY SEGMENT (2026-08-12, user directive:
    # "in paper trade don't block with silly reasons, then we won't get
    # training data"). The reasoning above applies verbatim to stock and MCX,
    # and stock had been stranded by it since 31-Jul:
    #
    #   • This gate is only ever reached from `place_entry` — the PAPER path.
    #     The live sleeve has its own gates and never calls it (zero references
    #     in live_sleeve/). So `ITB_STOCK_BUYING_REAL=0`, whose stated purpose
    #     is to stop stock options consuming REAL capital, in fact stopped them
    #     only on PAPER while real money kept trading them freely all day
    #     (MCX Ltd, EICHERMOT, ASIANPAINT, TITAN, HDFCBANK, M&M on 12-Aug).
    #     Exactly inverted from the flag's name.
    #   • The proof it demands is unreachable: a bucket needs n>=30 validated
    #     trades to earn back, and blocking paper is what stops n growing. 304
    #     refusals on 12-Aug alone, every one of them a lost observation.
    #
    # Real money is untouched — it is gated in live_sleeve/{trader,execute}.py,
    # and the paper->live mirror re-applies those gates. Set
    # ITB_PAPER_RELAX_GATES=0 to restore the strict paper posture.
    if PAPER_RELAX_GATES:
        return {"ok": True,
                "reason": "paper rehearsal — shadow-only proof gate is real-money "
                          "policy; paper takes the trade to build the record that "
                          "the gate demands"}
    from app.services import analyst
    prof = await analyst.edge_profile(uid)
    factors = await _setup_factors(side)
    wr_floor = await analyst.tuned("EDGE_PROVEN_WINRATE", EDGE_PROVEN_WINRATE, uid)
    min_n = int(await analyst.tuned("EDGE_PROVEN_MIN_N", EDGE_PROVEN_MIN_N, uid))
    applicable = ([prof[f] for f in factors if f in prof]
                  if (prof and factors) else [])
    proven = [e for e in applicable
              if e.get("validated") is True
              and e.get("win_rate", 0) >= wr_floor
              and e.get("n", 0) >= min_n]
    if proven:
        best = max(proven, key=lambda e: e["win_rate"])
        return {"ok": True,
                "reason": f"bucket earned live capital: {best['factor']} "
                          f"{best['win_rate']:.0f}% over n={best['n']} (validated)"}
    return {"ok": False,
            "reason": ("long options are shadow-only until a setup bucket proves "
                       f"≥{wr_floor:.0f}% win over n≥{min_n} (validated); this one "
                       f"hasn't — recorded as shadow, no capital")}


async def _check_payoff_ratio(uid: str, candidate: dict[str, Any]) -> dict[str, Any]:
    """Reject long-option entries whose planned reward:risk (targetPct vs
    slPct from the user profile) is below the tunable floor."""
    side = candidate.get("side")
    if (candidate.get("instrumentType") or "option") != "option" or side not in ("CE", "PE"):
        return {"ok": True, "reason": "not a long option — payoff gate n/a"}
    from app.services import analyst
    from app.repositories import users as users_data
    profile = await users_data.get_profile(uid) or {}
    sl_pct = float(profile.get("slPct") or 30)
    target_pct = float(profile.get("targetPct") or 50)
    floor = await analyst.tuned("PAYOFF_RATIO_FLOOR", PAYOFF_RATIO_FLOOR)
    ratio = (target_pct / sl_pct) if sl_pct > 0 else 0.0
    if ratio < floor:
        return {"ok": False,
                "reason": (f"payoff {target_pct:.0f}%/{sl_pct:.0f}% = {ratio:.2f}:1 "
                           f"< {floor:.1f}:1 floor — symmetric payoff at a coin-flip "
                           f"hit rate loses; tighten slPct or raise targetPct")}
    return {"ok": True, "reason": f"payoff {ratio:.2f}:1 ≥ {floor:.1f}:1"}


async def _check_trade_risk(uid: str, candidate: dict[str, Any]) -> dict[str, Any]:
    """Per-trade risk-budget gate. The trade's MAX POSSIBLE LOSS (cost ×
    SL%) must be ≤ MAX_LOSS_PER_TRADE_PCT of live corpus. Sizes the
    blowup risk independent of contract premium — high-premium options
    still trade if the qty is naturally small; over-rich combinations
    refuse."""
    from app.repositories import corpus as corpus_data
    from app.repositories import users as users_data

    profile = await users_data.get_profile(uid) or {}
    sl_pct = float(profile.get("slPct") or 7) / 100  # decimal

    corpus = await corpus_data.get_corpus(uid) or {}
    corpus_total = float(corpus.get("current_corpus") or 0)
    if corpus_total <= 0:
        return {"ok": False, "reason": "corpus is zero — no risk budget"}

    qty = int(candidate.get("lotSize") or 0)
    premium = float(candidate.get("premium") or 0)
    cost = qty * premium
    max_loss = cost * sl_pct
    budget = corpus_total * MAX_LOSS_PER_TRADE_PCT / 100

    if max_loss > budget:
        return {
            "ok": False,
            "reason": f"max loss ₹{max_loss:.0f} (cost ₹{cost:.0f} × SL "
                      f"{sl_pct*100:.0f}%) exceeds risk budget ₹{budget:.0f} "
                      f"({MAX_LOSS_PER_TRADE_PCT}% of corpus ₹{corpus_total:.0f})",
        }
    return {"ok": True,
            "reason": f"max loss ₹{max_loss:.0f} fits budget ₹{budget:.0f}"}


async def _check_same_symbol_cooldown(uid: str, option_symbol: str,
                                      book: str = "paper") -> dict[str, Any]:
    """Refuse re-entry on the same optionSymbol within COOLDOWN_MIN of
    the last close. Catches the post-mortem-flagged ANGELONE pattern
    (+₹1,600 close → 14-second re-entry → −₹3,400 loss).

    Skipped entirely for the paper book — see PAPER_NO_COOLDOWNS."""
    if not _cooldowns_apply(book):
        return {"ok": True, "reason": "paper book — cooldowns off by directive"}
    from app.repositories import users as users_data
    from app.services import book_scope
    user_id = await users_data.ensure_user(uid)
    exit_time = await book_scope.last_close(user_id, option_symbol, book)
    if not exit_time:
        return {"ok": True, "reason": "no prior close on this symbol"}
    if exit_time.tzinfo is None:
        exit_time = exit_time.replace(tzinfo=timezone.utc)
    age_min = (datetime.now(timezone.utc) - exit_time).total_seconds() / 60
    if age_min < COOLDOWN_MIN:
        return {"ok": False,
                "reason": f"{option_symbol} closed {age_min:.0f} min ago — "
                          f"{COOLDOWN_MIN}-min cooldown not elapsed (rule 2026-05-08)"}
    return {"ok": True, "reason": f"prior close was {age_min:.0f} min ago"}


# Falling-knife re-entry guard (2026-07-15, AB10003 loss review). The post-mortems
# showed the SAME contract re-bought as it decayed (569902 ×8 → −₹1.06L on 07-14;
# 569982/569983 −₹35k each on 07-15). Block a fresh entry into a contract whose
# last N closes were CONSECUTIVE losses within the recency window. Only a losing
# STREAK trips it — winning re-entries (569981 netted +₹50k on 07-15) pass through.
# Runs as a SYSTEM gate so ITB_THRESHOLD_ONLY can't bypass it.
REENTRY_MAX_CONSEC_LOSS = int(os.getenv("ITB_REENTRY_MAX_CONSEC_LOSS", "2"))
REENTRY_COOLDOWN_HOURS = float(os.getenv("ITB_REENTRY_COOLDOWN_HOURS", "6"))


async def _check_consec_sl_cooldown(uid: str, option_symbol: str,
                                    book: str = "paper") -> dict[str, Any]:
    """Refuse re-entry into a contract whose last REENTRY_MAX_CONSEC_LOSS closes
    were all losses (and the most recent is within the cooldown window)."""
    if REENTRY_MAX_CONSEC_LOSS <= 0 or not option_symbol:
        return {"ok": True, "reason": "disabled"}
    from app.repositories import users as users_data
    from app.services import book_scope
    user_id = await users_data.ensure_user(uid)
    rows = await book_scope.recent_closes(user_id, option_symbol, book,
                                          limit=REENTRY_MAX_CONSEC_LOSS)
    if len(rows) < REENTRY_MAX_CONSEC_LOSS:
        return {"ok": True, "reason": "not enough history"}
    if not all(float(r.get("pnl") or 0) < 0 for r in rows):
        return {"ok": True, "reason": "no consecutive-loss streak"}
    et = rows[0].get("exit_time")
    if et is None:
        return {"ok": True, "reason": "no exit time"}
    if et.tzinfo is None:
        et = et.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - et).total_seconds() / 3600
    if age_h > REENTRY_COOLDOWN_HOURS:
        return {"ok": True, "reason": "loss streak is stale"}
    return {"ok": False,
            "reason": f"{option_symbol}: last {REENTRY_MAX_CONSEC_LOSS} exits were "
                      f"losses ({age_h:.1f}h ago) — falling-knife re-entry blocked "
                      f"(rule 2026-07-15)"}


async def _check_already_moved(candidate: dict[str, Any]) -> dict[str, Any]:
    """Refuse if the underlying has already moved >ALREADY_MOVED_PCT in
    the trade direction since session open — the move is played out and
    fresh entries get reverse-stopped (port of Node `realityCheck` rule)."""
    underlying = candidate.get("symbol") or ""
    if underlying in _INDEX_SET:
        return {"ok": True, "reason": "index — handled by index_intel"}
    from . import bounce_detector as bd
    c1m = await bd._fetch_candles(underlying, "NSE")
    if len(c1m) < 1:
        return {"ok": True, "reason": "no candle data"}
    day_open = c1m[0]["open"]
    ltp = c1m[-1]["close"]
    if day_open <= 0:
        return {"ok": True, "reason": "no valid open price"}
    move_pct = ((ltp - day_open) / day_open) * 100
    side = candidate.get("side")
    if side == "PE" and move_pct < -ALREADY_MOVED_PCT:
        return {"ok": False,
                "reason": f"{underlying} already down {abs(move_pct):.2f}% from "
                          f"open (₹{day_open:.2f}→₹{ltp:.2f}) — PE move played out"}
    if side == "CE" and move_pct > ALREADY_MOVED_PCT:
        return {"ok": False,
                "reason": f"{underlying} already up {move_pct:.2f}% from "
                          f"open (₹{day_open:.2f}→₹{ltp:.2f}) — CE move played out"}
    return {"ok": True,
            "reason": f"{underlying} {move_pct:+.2f}% from open — entry valid"}


async def _check_confirmation_candle(candidate: dict[str, Any]) -> dict[str, Any]:
    """First-30-min confirmation: the most recent COMPLETED 5-min candle
    of the underlying must close in the trade direction. Returns
    {"ok": bool, "reason": str}.

    Only active in the first 30 min after market open; indices skip
    (handled by index_intel's timing logic). Insufficient data ⇒ reject
    so we never fire blindly inside the warm-up window.
    """
    import os
    if os.getenv("ITB_RELAX_CONFIRMATION") == "1":
        return {"ok": True, "reason": "relaxed_confirmation"}
    n = datetime.now(IST)
    mins_since_open = (n.hour * 60 + n.minute) - SESSION_OPEN_MINUTES
    if mins_since_open >= CONFIRMATION_WINDOW_MIN:
        return {"ok": True, "reason": "outside confirmation window"}

    underlying = candidate.get("symbol") or ""
    if underlying in _INDEX_SET:
        return {"ok": True, "reason": "index — skipped (index_intel handles timing)"}

    # Reuse the bounce detector's candle helpers — same Samco endpoint,
    # same 60-s response cache.
    from . import bounce_detector as bd
    c1m = await bd._fetch_candles(underlying, "NSE")
    c5m = bd._resample_to_5m(c1m) if c1m else []
    if len(c5m) < 2:
        # Not enough completed bars yet — refuse rather than fire blind.
        return {"ok": False,
                "reason": f"only {len(c5m)} 5-min bar(s) of {underlying} so far — "
                          f"waiting for confirmation candle (rule 2026-05-08)"}

    # Last bucket can be partial; use the second-to-last (last completed).
    last_completed = c5m[-2]
    side = candidate.get("side")
    is_green = last_completed["close"] > last_completed["open"]
    is_red = last_completed["close"] < last_completed["open"]
    if side == "CE" and not is_green:
        return {"ok": False,
                "reason": f"{underlying} last 5-min candle "
                          f"{last_completed['open']:.2f}→{last_completed['close']:.2f} "
                          f"is not green — CE entry needs upward confirmation"}
    if side == "PE" and not is_red:
        return {"ok": False,
                "reason": f"{underlying} last 5-min candle "
                          f"{last_completed['open']:.2f}→{last_completed['close']:.2f} "
                          f"is not red — PE entry needs downward confirmation"}
    return {"ok": True,
            "reason": f"{underlying} 5-min candle confirms {side} "
                      f"({last_completed['open']:.2f}→{last_completed['close']:.2f})"}


# Segment-specific session windows (IST, minutes from midnight).
# MCX runs 09:00 – 23:30 (energy / metals) — much longer than NSE.
# Some agri / base metals close earlier (21:00) but we accept the longer
# upper bound and let per-commodity logic refuse late entries if needed.
_SEGMENT_WINDOWS: dict[str, tuple[int, int]] = {
    "MCX": (9 * 60 + 25, 23 * 60 + 30),   # 09:25 – 23:30 (moved in 2026-08-19)
    "CDS": (9 * 60, 17 * 60),         # 09:00 – 17:00 (currency derivatives)
    # FNO / EQ default to the existing equity window via the env config.
}


# MCX margin factor — futures contracts trade on margin, not full
# notional. ~10% covers SPAN + ELM for retail metals/energy lots.
# Paper-trade uses this so a ₹6.5L crude lot only blocks ₹65k of corpus,
# matching the live margin a user would actually pay.
MCX_MARGIN_FACTOR = 0.10
# One MCX futures lot may commit at most this fraction of the corpus as margin —
# refuses oversized contracts (full SILVER/GOLD) on a small book.
MCX_MAX_MARGIN_PCT = float(os.getenv("ITB_MCX_MAX_MARGIN_PCT", "0.25"))
# Flat per-contract margin CEILING (2026-06-30, user directive): MCX contracts
# carry huge notional so true 10% margin runs ₹3-7L. Cap the committed margin at
# ₹1L/contract so the big ones (SILVER, COPPER) are tradeable on the paper book.
MCX_MARGIN_CAP = float(os.getenv("ITB_MCX_MARGIN_CAP", "100000"))
# HARD trade-cost cap (2026-06-30, user directive): a single MCX trade's COST
# (notional = qty × price) must never exceed this or the funds available. This is
# the real risk control — the margin cap above only bounds committed cash, not
# exposure, which is how a ₹1L-margin SILVER position controlled ₹1.36cr and lost
# ₹70k on a 0.5% wiggle. With this, exposure (and thus loss) per trade is bounded.
MCX_MAX_TRADE_COST = float(os.getenv("ITB_MCX_MAX_TRADE_COST", "200000"))

# Every MCX entry is sized at this many lots (user directive 2026-08-05),
# bounded by MCX_MAX_TRADE_COST and available funds. Commodity sizing is a flat
# rule, not a conviction curve — see § 3.5b-MCX in place_entry.
MCX_FIXED_LOTS = int(os.getenv("ITB_MCX_FIXED_LOTS", "10"))


async def _place_future_entry(uid: str, candidate: dict[str, Any],
                              judgment: dict[str, Any],
                              context: dict[str, Any],
                              strategy_id: int | None) -> dict[str, Any]:
    """Order-placement path for MCX commodity futures. Phantom-strike
    has already passed (live quote returned). Mirrors steps 3-8 of
    place_entry() but with: side-aware (BUY/SELL), margin instead of
    full notional, exchange=MCX threaded through, and the monitor
    given explicit side-aware SL/Target so a SELL future hits SL on a
    price RISE not a fall."""
    from . import paper_broker
    from . import monitor

    judgment = judgment or {}
    side = (candidate.get("side") or "BUY").upper()
    if side not in {"BUY", "SELL"}:
        return {"placed": False, "rejected": "bad_side",
                "reasons": [f"unknown side {side!r} for futures entry"]}

    base_lot = int(candidate.get("lotSize") or 0)
    price = float(candidate.get("fillPrice") or candidate.get("premium") or 0)
    if base_lot <= 0 or price <= 0:
        return {"placed": False, "rejected": "bad_candidate",
                "reasons": [f"lot={base_lot}, price={price} — both must be positive"]}
    # Trade-COST cap (user directive 2026-06-30): a single MCX trade's cost
    # (notional = qty × price) must be ≤ ₹2L AND ≤ funds available. Size lots up
    # with conviction but never past that cost ceiling — exposure (and loss) per
    # trade stays bounded. If even ONE lot exceeds the cap, the contract is too
    # big for this book → refuse (use a mini/micro contract instead).
    conv = float(candidate.get("convictionPct") or 0)
    notional_per_lot = base_lot * price
    _cash = await paper_broker.get_available_cash()
    _avail = float((_cash or {}).get("available_cash") or 0)
    cost_cap = min(MCX_MAX_TRADE_COST, max(0.0, _avail))
    if notional_per_lot > cost_cap:
        return {
            "placed": False, "rejected": "exceeds_trade_cost_cap",
            "tradeCost": round(notional_per_lot), "cap": round(cost_cap),
            "reasons": [
                f"1 lot of {candidate.get('symbol')} costs ₹{notional_per_lot:,.0f} — exceeds "
                f"the ₹{MCX_MAX_TRADE_COST:,.0f} max trade cost (funds available ₹{_avail:,.0f}). "
                f"This contract is too large; trade a mini/micro version."],
        }
    _max_lots = max(1, int(cost_cap / notional_per_lot))
    # Fixed lot count on commodities (user directive 2026-08-05), same rule as
    # the option path's § 3.5b-MCX. `conv` is deliberately unused for sizing
    # here now — MCX size is a flat rule, still bounded by the cost cap.
    lots = max(1, min(_max_lots, MCX_FIXED_LOTS))
    if lots < MCX_FIXED_LOTS:
        log.warning("mcx_fixed_lots_capped_future", symbol=candidate.get("symbol"),
                    wanted=MCX_FIXED_LOTS, filled=lots, cap=round(cost_cap))
    qty = base_lot * lots

    # 3. Concurrent-position cap (shared with options path).
    if MAX_CONCURRENT_POSITIONS > 0:
        open_list = await paper_broker.get_positions()
        if len(open_list) >= MAX_CONCURRENT_POSITIONS:
            return {
                "placed": False, "rejected": "max_concurrent_positions",
                "openPositions": len(open_list), "cap": MAX_CONCURRENT_POSITIONS,
                "reasons": [f"{len(open_list)}/{MAX_CONCURRENT_POSITIONS} concurrent positions open"],
            }

    # 4. Cost gate — notional is already ≤ the ₹2L trade-cost cap (and ≤ funds)
    # by the sizing above. The committed capital is the full trade cost (no
    # leverage games) so funds are truly respected and exposure == cost.
    notional = qty * price
    margin_required = notional   # MCX positions now reserve their full trade cost
    if lots > 1:
        log.info("mcx_cost_sized", symbol=candidate.get("symbol"), conv=conv,
                 lots=lots, trade_cost=round(notional))
    cash = await paper_broker.get_available_cash()
    if margin_required > cash["available_cash"]:
        return {
            "placed": False, "rejected": "insufficient_margin",
            "buyingPower": cash,
            "marginRequired": round(margin_required, 2),
            "notional": round(notional, 2),
            "reasons": [
                f"Need ₹{round(margin_required)} margin "
                f"({qty} × ₹{price:.2f} × {int(MCX_MARGIN_FACTOR*100)}%) "
                f"— available ₹{round(cash['available_cash'])}."
            ],
        }

    # 4b. STRICT no-re-entry (2026-07-24) — see place_entry. Same rule for the
    # futures path: never re-enter a contract already open (paper or live).
    _fut_sym = candidate.get("optionSymbol") or candidate.get("symbol")
    if await paper_broker.is_contract_open(_fut_sym):
        return {
            "placed": False, "rejected": "duplicate_open_contract",
            "reasons": [
                f"Already holding an open position in {_fut_sym} — re-entry of the "
                f"same contract is blocked (strict one-position-per-contract rule)."
            ],
        }

    # 5. Paper order — the broker stamps fillPrice from the live quote
    # (which we already have in candidate["fillPrice"] from the
    # phantom check). product=NRML for commodity futures (overnight
    # carryable) — MIS auto-squares-off and would defeat the point.
    future_sym = candidate.get("optionSymbol") or candidate.get("symbol")
    # Routed through the execution gate (2026-07-03): paper unless ALL
    # three live keys turn (product SEBI flag / user opt-in / proven
    # record) — identical behavior today, live-ready without a rewire.
    from . import execution
    order = await execution.place_order(
        uid,
        symbol=future_sym, exchange="MCX",
        side=side, qty=qty, price=round(price, 2),
        order_type="LIMIT", product="NRML", opening=True,
    )
    if not order.get("orderNumber"):
        return {"placed": False, "rejected": "order_failed", "raw": order,
                "reasons": [order.get("statusMessage") or "Order rejected"]}

    # 6. Open position — exchange=MCX flows into paper_positions.
    position = await paper_broker.open_position(
        symbol=future_sym, exchange="MCX", product="NRML",
        side=side, qty=qty,
        entry_price=order["fillPrice"], order_id=order["orderNumber"],
        thesis=judgment.get("thesis", ""),
        meta={"instrumentType": "future", "segment": "MCX",
              "underlying": candidate.get("symbol")},
        strategy_id=strategy_id,
        # Attribution (2026-08-03) — per-generator P&L and conviction calibration.
        conviction_pct=candidate.get("convictionPct"),
        generator=candidate.get("generator"),
    )

    # 7. Monitor with explicit side-aware SL/Target. commodity_signals
    # rounded both to tick already so we pass them straight through.
    sl = float(candidate.get("sl") or 0) or None
    target = float(candidate.get("target") or 0) or None
    trade = await monitor.register_trade(
        symbol=future_sym, exchange="MCX", product="NRML",
        entry_price=order["fillPrice"], qty=qty,
        order_id=order["orderNumber"], side=side,
        thesis=judgment.get("thesis", ""),
        sl=sl, target=target,
        # NOTE: explicit sl/target (pre-computed at signal time for MCX) still
        # WIN over the generator geometry — passing the generator only matters
        # when they are absent.
        generator=candidate.get("generator"),
    )

    # 8. Bump trades_today counter.
    await corpus_data.increment_trades_today(uid)

    return {
        "placed": True, "trade": trade, "position": position,
        "fillPrice": order["fillPrice"], "gates": [],
        "segment": "MCX", "instrumentType": "future",
    }


# Midday blackout (2026-07-02) — the analyst flagged 12:00–14:00 IST losses
# three sessions running ("lunch chop": 11% win rate on 2026-07-01). The
# edge filter treats it statistically; this makes it a hard rule. Format
# HH:MM-HH:MM, empty disables. FNO only — MCX has its own session rhythm.
# Blackout 13:00-14:00, not 12:00-14:00 (2026-07-31, measured). The 12:00 hour
# is the BEST in the book — 62.5% win over 24 trades, the highest of any hour —
# and the old window blocked it outright while only covering half of 13:00, the
# hour the losses actually cluster in. The blackout was calibrated on lunch-chop
# intuition; the trade log disagrees.
MIDDAY_BLACKOUT = os.getenv("ITB_MIDDAY_BLACKOUT", "13:00-14:00")


def _check_midday_blackout() -> dict[str, Any]:
    if not MIDDAY_BLACKOUT.strip():
        return {"ok": True, "reason": "midday blackout disabled"}
    try:
        a, b = MIDDAY_BLACKOUT.split("-")
        ah, am = map(int, a.split(":")); bh, bm = map(int, b.split(":"))
    except ValueError:
        return {"ok": True, "reason": f"bad ITB_MIDDAY_BLACKOUT '{MIDDAY_BLACKOUT}' — ignored"}
    t = _ist_now()
    if ah * 60 + am <= t["mins"] < bh * 60 + bm:
        # REFUTED BY THE SHADOW BOOK, PAPER ONLY (2026-08-12). The rule rests on
        # an analyst lesson from THREE sessions. The counterfactual recorder has
        # since resolved 74 candidates refused by this gate over 30 days, and
        # they would have won 70.3% at an average of +17.53% — better than the
        # trades actually taken in the same window (59.1%, +8.24%). Three
        # sessions of intuition against 74 measured outcomes.
        #
        # Paper is the MEASUREMENT book, so it now trades the window and keeps
        # scoring it; live keeps the blackout until paper produces a verdict
        # worth acting on with real capital. If the 74-sample result holds up in
        # live-shaped paper trades, lift it there too.
        if PAPER_RELAX_GATES:
            return {"ok": True,
                    "reason": f"midday {MIDDAY_BLACKOUT} — paper trades it to test the "
                              f"rule (shadow: 74 refused would have won 70.3%, +17.5%)"}
        return {"ok": False,
                "reason": f"midday blackout {MIDDAY_BLACKOUT} IST — lunch-chop "
                          f"entries lose repeatedly (analyst lesson, 3 sessions)"}
    return {"ok": True}


# ── Minimum entry premium, per segment (2026-08-10) ──────────────────────────
# A fixed 30% stop is not the same rule on a Rs 15 option as on a Rs 600 one. On
# the cheap contract 30% is a fraction of a percent on the underlying — inside
# the spread — so the stop fires on noise. Measured across 1,418 closed trades:
#
#   MCX    < Rs 50   142 trades  34.5% win   -22,840
#   MCX   >= Rs 50   309 trades  53.4% win  +693,097
#   STOCK  < Rs 50   610 trades  43.0% win  -539,093
#   STOCK >= Rs 50   247 trades  47.8% win   -74,042
#
# The effect holds INSIDE each segment, so it is not merely "trade MCX not
# stock" wearing a disguise — that was checked before shipping it.
#
# INDEX gets NO floor: only 5 index trades ever priced below Rs 50, which is no
# basis for a rule, and index premiums are naturally well above it anyway.
# A floor of 0 disables the check for that segment.
_MIN_PREMIUM = {
    "mcx": float(os.getenv("ITB_MIN_PREMIUM_MCX", "50")),
    # LOWERED 50 -> 20 (2026-08-13), measured on 321,815 simulated trades over
    # Jul-2026 stock-option 1-min bars under TODAY's geometry. Edge by premium
    # band: ₹0-10 = -6.9 (genuinely bad), ₹10-20 = +3.5, ₹20-35 = +4.8,
    # ₹35-50 = +6.2 (the BEST band of all), ₹50-80 = +5.7, ₹150-400 = +3.3.
    # The ₹50 floor was refusing the highest-edge cohort in the book.
    #
    # The original evidence (610 trades, -₹539,093 below ₹50) was collected
    # under 30% stops, and the rule's own stated mechanism was "a 30%-style
    # stop on a cheap contract sits inside the spread". No segment runs a 30%
    # stop any more, so that mechanism is gone.
    #
    # 20, not 10, deliberately: 1-min OHLC carries no bid-ask, so this test
    # UNDERSTATES spread cost exactly where it bites hardest — cheap contracts.
    # The data would support 10; 20 keeps a margin for the cost it cannot see.
    # The 2% liquidity cap and the charges floor remain the real protections.
    "stock": float(os.getenv("ITB_MIN_PREMIUM_STOCK", "20")),
    "index": float(os.getenv("ITB_MIN_PREMIUM_INDEX", "0")),
}


# CHARGES FLOOR (2026-08-11). A trade must be able to PAY FOR ITSELF.
#
# Round-trip charges are ~₹250 and are modelled nowhere, so the book is gross
# while the Samco app is net — and small positions were structurally unwinnable:
# a ₹40 NIFTY premium × 65 qty moving the full 5% yields ₹130 GROSS against ~₹250
# of charges. It cannot win even when the thesis is right. Those trades dominated
# the BREAKEVEN_HIT bucket (20 trades, avg −₹2,416), which is what the
# charge-aware breakeven lock in monitor.py now stops leaking.
#
# `_MIN_PREMIUM` alone could not catch this: it was {mcx:50, stock:50, **index:0**},
# and index is exactly where these trades live. A flat premium floor is also the
# wrong shape — what matters is NOTIONAL (premium × lot), not unit price.
#
# So: the move to target must clear charges by `MIN_CHARGE_MULTIPLE`. Fails OPEN
# on unreadable size — a sizing quirk must never wedge the book.
CHARGES_PER_TRADE_INR = float(os.getenv("ITB_CHARGES_PER_TRADE_INR", "250"))
MIN_CHARGE_MULTIPLE = float(os.getenv("ITB_MIN_CHARGE_MULTIPLE", "2.5"))
CHARGES_FLOOR_ON = os.getenv("ITB_CHARGES_FLOOR", "1") == "1"


def _charges_floor_check(kind: str, candidate: dict[str, Any],
                         prem: float) -> dict[str, Any]:
    """Refuse a trade whose target move cannot clear its own costs."""
    if not CHARGES_FLOOR_ON:
        return {"ok": True}
    try:
        lot = int(candidate.get("lotSize") or 0)
        if lot <= 0 or prem <= 0:
            return {"ok": True}                 # unknown size -> other gates judge
        notional = prem * lot
        tgt_pct = float(candidate.get("targetPct") or 0) or 30.0   # live default
        gross_at_target = notional * (tgt_pct / 100.0)
        need = CHARGES_PER_TRADE_INR * MIN_CHARGE_MULTIPLE
        if gross_at_target < need:
            return {"ok": False,
                    "reason": (f"cannot cover costs: Rs {prem:.2f} x {lot} = Rs {notional:,.0f} "
                               f"notional, a {tgt_pct:.0f}% target yields Rs {gross_at_target:,.0f} "
                               f"gross vs Rs {need:,.0f} needed "
                               f"({MIN_CHARGE_MULTIPLE:g}x round-trip charges) — "
                               f"unwinnable even if the thesis is right")}
    except (TypeError, ValueError):
        return {"ok": True}
    return {"ok": True}


# LIQUIDITY GATE (2026-08-11). The book checked whether the SIGNAL was right,
# never whether the CONTRACT was tradeable. A wide bid-ask means entering
# 1.5-2.5% underwater on a move whose MEDIAN best excursion is +6.9% — a fifth
# to a third of the whole edge paid before the thesis gets a vote, and part of
# why an 8% stop kept "hitting too quickly". Thin open interest means the exit
# itself moves the price.
#
# Depth comes from the ARYA feed (Quote.depth bids/asks + open_interest) — the
# Samco overview quote returns ONLY ltp, probed 2026-08-11. Verified live the
# same evening: 573882_MFO bid 172.95 / ask 173.60 = 0.38%, OI 105,300.
#
# FAILS OPEN everywhere: arya down, token unknown to the feed, empty depth, or
# OI unreported (0) must never wedge an entry — this gate only refuses when it
# has POSITIVE evidence the contract is illiquid.
MAX_SPREAD_PCT = float(os.getenv("ITB_MAX_SPREAD_PCT", "2.0"))
MIN_OPEN_INTEREST = int(os.getenv("ITB_MIN_OPEN_INTEREST", "500"))
LIQUIDITY_GATE_ON = os.getenv("ITB_LIQUIDITY_GATE", "1") == "1"


async def _liquidity_check(candidate: dict[str, Any]) -> dict[str, Any]:
    """Refuse a contract that is expensive to enter or hard to leave."""
    if not LIQUIDITY_GATE_ON:
        return {"ok": True}
    from config.config_context import config as _cfg_liq
    if not _cfg_liq.arya.enabled:          # depth comes from arya only
        return {"ok": True}
    sym = candidate.get("optionSymbol") or candidate.get("symbol") or ""
    if not sym:
        return {"ok": True}
    try:
        from app.services.grpc import grpc_client as _G
        import app.services.grpc.generated.arya_pb2 as _pb
        stub = await _G._ensure_stub()
        r = await stub.GetQuotes(_pb.GetQuotesRequest(symbols=[str(sym)]), timeout=3)
        if not r.quotes:
            return {"ok": True, "reason": "no arya quote — liquidity unchecked"}
        q = r.quotes[0]
        bid = q.depth.bids[0].price if q.depth.bids else 0.0
        ask = q.depth.asks[0].price if q.depth.asks else 0.0
        if bid > 0 and ask > bid:
            spread = (ask - bid) / ((ask + bid) / 2) * 100.0
            if spread > MAX_SPREAD_PCT:
                return {"ok": False,
                        "reason": (f"spread {spread:.2f}% (bid {bid} / ask {ask}) > "
                                   f"{MAX_SPREAD_PCT:g}% cap — entering this wide starts "
                                   f"the trade that far underwater")}
        oi = int(q.open_interest or 0)
        if 0 < oi < MIN_OPEN_INTEREST:
            return {"ok": False,
                    "reason": (f"open interest {oi} < {MIN_OPEN_INTEREST} — too thin "
                               f"to exit without moving the price")}
        return {"ok": True}
    except Exception as e:  # noqa: BLE001 — FAIL OPEN, always
        log.debug("liquidity_check_skipped", err=str(e)[:80])
        return {"ok": True}


# PAPER TAKES A LOWER PREMIUM FLOOR THAN LIVE (2026-08-18).
#
# Live keeps Rs 20 on stock options. Paper drops to Rs 10, which unblocks the
# Rs 10-20 band the live floor refuses — a band the book's own backtest scores
# at +3.5 edge over 321,815 simulated trades.
#
# It stops at 10 rather than 0 deliberately. The SAME study measured Rs 0-10 at
# -6.9 edge, the worst cohort in the book: a stop of any width on a contract
# that cheap sits inside the spread and fires on noise. Sampling that band again
# would spend the week's paper volume re-confirming a result already held to
# 321k trades, and the flat-exit experiment needs those samples elsewhere.
# Set ITB_PAPER_MIN_PREMIUM_STOCK=0 to admit it anyway.
PAPER_MIN_PREMIUM_STOCK = float(os.getenv("ITB_PAPER_MIN_PREMIUM_STOCK", "10"))


def _premium_floor_check(kind: str, candidate: dict[str, Any],
                         book: str = "live") -> dict[str, Any]:
    """Refuse contracts too cheap for a percentage stop to mean anything."""
    # The per-CONTRACT stop, for the message only. NOT MAX_LOSS_PER_TRADE_PCT
    # (1.5%) — that is the corpus risk cap, a different quantity, and using it
    # made this reason read "a 1%-style stop" once the dashboard began showing
    # it. Read lazily: a message string must never add an import-time edge.
    try:
        from app.services.monitor import DEFAULTS as _MON_DEF
        _sl_pct = float(_MON_DEF["slPct"])
    except Exception:  # noqa: BLE001
        _sl_pct = 30.0
    floor = _MIN_PREMIUM.get(kind, 0.0)
    if book == "paper" and kind == "stock":
        # May only LOWER: an account already running a floor under 10 keeps it.
        floor = min(floor, PAPER_MIN_PREMIUM_STOCK)
    if floor <= 0:
        return {"ok": True}
    try:
        prem = float(candidate.get("premium") or candidate.get("estPremium")
                     or candidate.get("entry") or 0)
    except (TypeError, ValueError):
        return {"ok": True}          # unreadable price -> let the other gates judge
    if prem <= 0 or prem >= floor:
        return _charges_floor_check(kind, candidate, prem)
    return {"ok": False,
            "reason": (f"premium Rs {prem:.2f} below the {kind} floor of Rs {floor:.0f} — "
                       f"a {_sl_pct:.0f}%-style stop on a contract this "
                       f"cheap sits inside the spread and fires on noise")}


def _segment_kind(candidate: dict[str, Any]) -> str:
    """'index' | 'stock' | 'mcx' — the axis the new gates are configured on.

    `segment` alone is not enough: index and stock options are both "FNO", and
    the whole point of the 2026-08-07 change is that they now trade on
    different clocks.
    """
    seg = (candidate.get("segment") or candidate.get("exchange") or "").upper()
    if seg in ("MCX", "MFO"):
        return "mcx"
    und = ((candidate.get("underlying") or "").upper()
           or (candidate.get("symbol") or "").split()[0].upper())
    for root in _INDEX_UNDERLYINGS:
        if und.startswith(root):
            return "index"
    return "stock"


def _hhmm(v: str, default: tuple[int, int]) -> tuple[int, int]:
    try:
        h, _, m = str(v).partition(":")
        return max(0, min(23, int(h))), max(0, min(59, int(m or 0)))
    except Exception:  # noqa: BLE001 — a bad setting must not break the gate
        return default


async def _index_window_check(uid: str) -> dict[str, Any]:
    """Is NOW inside the user's index-entry window?"""
    try:
        from app.repositories import users as _u
        prof = await _u.get_profile(uid) or {}
        sh, sm = _hhmm(prof.get("indexEntryStart") or "12:00", (12, 0))
        eh, em = _hhmm(prof.get("indexEntryEnd") or "12:30", (12, 30))
        now = datetime.now(IST)
        cur = now.hour * 60 + now.minute
        lo, hi = sh * 60 + sm, eh * 60 + em
        if lo <= cur <= hi:
            return {"ok": True}
        return {"ok": False,
                "reason": (f"index options trade only {sh:02d}:{sm:02d}-{eh:02d}:{em:02d} IST "
                           f"(now {now:%H:%M}) — the first hour of the session was the "
                           f"book's largest loss pool")}
    except Exception as e:  # noqa: BLE001 — FAIL OPEN: a settings read must never
        log.debug("index_window_check_skipped", err=str(e)[:90])
        return {"ok": True}


# PAPER TAKES A LOWER CONVICTION FLOOR THAN LIVE (2026-08-18, operator
# directive: "for the paper trade take trades once the conviction crossed 45%").
#
# Paper is the MEASUREMENT book — its job is to generate evidence, and a floor
# that refuses the 45-55 band means that band is never measured. Live keeps the
# profile's floor (55 by default) because real money is not a sampling exercise.
#
# The two books share this function, and sharing a gate between them is exactly
# how a paper relaxation has silently reached real money here before. So the
# book is an EXPLICIT argument that defaults to live's behaviour: a new caller
# that forgets to pass it gets the strict floor, never the loose one.
PAPER_CONVICTION_MIN = float(os.getenv("ITB_PAPER_CONVICTION_MIN", "45"))
# LOOSE ARM of the bounce-news A/B (2026-11-17, operator choice "gap 3 -> A").
# bounce-news took ZERO trades from 18-Sep: every stock candidate since then was
# refused, and news_not_specific is the LAST gate in the chain, so ~107
# stock/day setups passed everything else and died there. Accounts listed here
# get the 45 conviction floor back and skip news_not_specific; every other gate
# (stale, halted, llm_judge record, premium floor, entry window ...) still
# applies. The other books keep every gate, so booked P&L — with the REAL exits,
# which the shadow resolver cannot model — says whether these gates earn their
# place. Paper only; auto_trader never mirrors these accounts to live.
PAPER_LOOSE_UIDS = frozenset(u.strip() for u in
                             os.getenv("ITB_PAPER_LOOSE_UIDS", "").split(",") if u.strip())
PAPER_LOOSE_CONVICTION_MIN = float(os.getenv("ITB_PAPER_LOOSE_CONVICTION_MIN", "45"))

# PAPER-ONLY conviction CEILING override (2026-09-24) — exact mirror of the
# floor above, including the "may only LOOSEN paper" rule.
#
# WHY: shadow counterfactuals (every refused candidate is resolved and recorded)
# reversed the story the 60% ceiling was built on. Clean window >= 27-Aug,
# resolved rows:
#
#     seg           band      n   win%   avg_pnl%
#     MCX           60-85   146   45.2      -0.64
#     MCX           85+     105   72.4     +14.48   <- BEST MCX cohort
#     TAKEN (MCX)            48   60.4      +1.83   <- the baseline it beats
#
# and on adverse excursion, 85+ trips an 8% stop only 30.5% of the time vs
# 51.4% for 60-85, with a shallower drawdown (-12.3% vs -16.2%) and more upside
# (+23.5% vs +17.6%). The gate's own refusal text ("85+ band: -145,755 over 60
# trades") describes a SIZING artifact, not the signal: at high conviction the
# size multiplier handed out ~3x budget while stops realised near -20.9%. That
# failure mode is capped as of today (ITB_PAPER_MCX_RISK_CAP_INR), so the
# ceiling is now refusing the book's best MCX signals for a fixed reason.
#
# SCOPED TO MCX ON PURPOSE. The same query puts stock/index 60-85 at +11.90%,
# which is BELOW the taken stock baseline of +18.10% — no evidence to loosen
# there, so it is left alone.
#
# PAPER ONLY, structurally: `convictionWindow` in the profile is read by BOTH
# books, so raising it there would move real money too. This override is applied
# only when book == "paper", and only ever RAISES the ceiling. Live keeps 60.
#
# Format: "100" (every segment) or "mcx:100,index:90" (per segment). Empty = off.
def _parse_paper_conv_max(raw: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if ":" in part:
                seg, val = part.split(":", 1)
                out[seg.strip().lower()] = float(val)
            else:
                out["all"] = float(part)
        except ValueError:
            continue            # a typo must never widen a gate
    return out


PAPER_CONVICTION_MAX = _parse_paper_conv_max(os.getenv("ITB_PAPER_CONVICTION_MAX", ""))


async def _conviction_window_check(uid: str, kind: str,
                                   candidate: dict[str, Any],
                                   book: str = "live") -> dict[str, Any]:
    """Conviction must sit INSIDE [min, max] for this segment."""
    try:
        conv = candidate.get("convictionPct")
        if conv is None:
            return {"ok": True}          # nothing to judge
        conv = float(conv)
        from app.repositories import users as _u
        prof = await _u.get_profile(uid) or {}
        win = (prof.get("convictionWindow") or {}).get(kind) or {}
        lo = float(win.get("min", 55))
        hi = float(win.get("max", 100))
        if book == "paper":
            # Never RAISE the paper floor above live's — this may only loosen.
            lo = min(lo, PAPER_CONVICTION_MIN)
            if uid in PAPER_LOOSE_UIDS:
                lo = min(lo, PAPER_LOOSE_CONVICTION_MIN)
            # Same rule on the ceiling: may only RAISE it, never lower it, so a
            # mis-set value cannot tighten paper below live. See the note above.
            _pmax = PAPER_CONVICTION_MAX.get(kind)
            if _pmax is None:
                _pmax = PAPER_CONVICTION_MAX.get("all")
            if _pmax is not None:
                hi = max(hi, float(_pmax))
        if conv < lo:
            return {"ok": False,
                    "reason": f"conviction {conv:.1f}% below the {kind} floor of {lo:.0f}%"}
        if conv > hi:
            return {"ok": False,
                    "reason": (f"conviction {conv:.1f}% above the {kind} ceiling of {hi:.0f}% — "
                               f"the highest-scoring signals lost the most money "
                               f"(85+ band: -145,755 over 60 trades)")}
        return {"ok": True}
    except Exception as e:  # noqa: BLE001 — FAIL OPEN
        log.debug("conviction_window_skipped", err=str(e)[:90])
        return {"ok": True}


def _check_entry_window(segment: str | None = None) -> dict[str, Any]:
    t = _ist_now()
    if t["weekday"] in ("Sat", "Sun"):
        return {"ok": False, "reason": f"weekend ({t['weekday']}) — markets closed"}
    seg = (segment or "FNO").upper()

    # SCHEDULED-EVENT BLACKOUT (2026-08-05). Hold new entries either side of a
    # known high-impact release. Two events drive this:
    #
    #   RBI monetary policy — traded blind on 05-08. The three SENSEX calls taken
    #   that morning within 30 minutes of the 10:00 decision returned +219, -1,506
    #   and -84 on the SAME reading: an unpredictable tape being read as a trend.
    #
    #   EIA weekly crude inventory — every Wednesday 10:30 US Eastern (20:00 IST
    #   in summer), when WTI routinely moves $1-3 in seconds. That instant sits
    #   inside the MCX evening session, the book running a 17.2% win rate and
    #   -Rs 27,602, roughly 70% of all losses.
    #
    # Fails OPEN: an unreadable calendar never blocks a trade.
    try:
        from . import event_calendar as _ec
        _held, _why = _ec.blackout(seg)
        if _held:
            return {"ok": False, "reason": _why}
    except Exception as e:  # noqa: BLE001 — never let this wedge entries
        log.warning("event_blackout_check_failed", err=str(e)[:110])

    if seg in _SEGMENT_WINDOWS:
        lo, hi = _SEGMENT_WINDOWS[seg]
    else:
        lo, hi = MIN_ENTRY_MINUTES, MAX_ENTRY_MINUTES
    # HARD entry cutoff before EOD square-off (user rule 2026-07-23, STRICT;
    # parity with live_sleeve.market_hours): no new entry after 14:10 IST for
    # equity/index/stock, 22:10 for MCX — entering near square-off just books an
    # instant EOD flatten (a real POWERGRID entry fired at 15:00). Env-overridable
    # with the SAME vars as the live sleeve.
    _is_mcx = "MCX" in seg or "MFO" in seg
    # PAPER-ONLY WINDOW (2026-08-03). This function gates the PAPER book and the
    # signal-card display; real money is gated separately by
    # live_sleeve.market_hours.entry_allowed(). They must NOT share a knob:
    # ITB_MCX_ENTRY_CUTOFF is read by BOTH, so setting it to relax paper would
    # silently relax live too.
    #
    # Paper MCX now runs the FULL session (09:35-23:30) by default. The 13:00
    # cutoff stays on LIVE, where it is justified — MCX entries before 13:00 won
    # 74.2% over 62 trades vs 40.6% over 101 after. But paper is the MEASUREMENT
    # book: clamping it stops recording the afternoon trades that produce the
    # very statistic the live cutoff rests on, so the evidence could never be
    # refreshed or refuted. Paper measures; live restricts.
    #
    # ITB_PAPER_MCX_ENTRY_CUTOFF ("HH:MM") re-imposes a paper cutoff if wanted.
    if _is_mcx:
        _paper_cut = os.getenv("ITB_PAPER_MCX_ENTRY_CUTOFF")
        if _paper_cut:
            try:
                _ch, _cm = str(_paper_cut).split(":")
                hi = min(hi, int(_ch) * 60 + int(_cm))
            except Exception:  # noqa: BLE001 — a bad value must not close the window
                pass
        else:
            # Last new MCX entry 22:00 (user rule 2026-08-03), matching the live
            # sleeve, so every position can be flat by the 23:20 square-off with
            # a real buffer instead of minutes. Paper and live must agree here —
            # they are separate gates and a divergence is what let a card read
            # "eligible to fire" while live refused.
            hi = min(hi, 22 * 60)
        #
        # MCX MIDDAY BLACKOUT (2026-08-03, user rule): entries pause 13:00-14:00
        # and RESUME after. Same window as the live sleeve so paper and real
        # money agree — they are separate gates and previously diverged, which is
        # how a card could read "eligible to fire" while live refused.
        # Shares ITB_MCX_BLACKOUT with live_sleeve.market_hours; "" disables.
        _bl = (os.getenv("ITB_MCX_BLACKOUT", "13:00-14:00") or "").strip()
        if _bl:
            try:
                _a, _b = _bl.split("-")
                _ah, _am = _a.split(":")
                _bh, _bm = _b.split(":")
                _s, _e = int(_ah) * 60 + int(_am), int(_bh) * 60 + int(_bm)
            except Exception:  # noqa: BLE001 — bad value ⇒ default window
                _s, _e = 13 * 60, 14 * 60
            if _s <= t["mins"] < _e:
                return {"ok": False, "reason":
                        f"{seg} midday pause {_bl} IST — entries resume at "
                        f"{_e // 60:02d}:{_e % 60:02d}"}
    else:
        _cut_raw = os.getenv("ITB_EQ_ENTRY_CUTOFF")
        try:
            _ch, _cm = str(_cut_raw).split(":")
            _cut = int(_ch) * 60 + int(_cm)
        except Exception:  # noqa: BLE001
            _cut = 14 * 60 + 10
        hi = min(hi, _cut)
    if t["mins"] < lo:
        hh, mm = lo // 60, lo % 60
        return {"ok": False, "reason":
                f"before entry window — {seg} entries open at {hh:02d}:{mm:02d} IST "
                f"(now {t['hh']:02d}:{t['mm']:02d})"}
    if t["mins"] >= hi:
        hh, mm = hi // 60, hi % 60
        # Say "for the day" explicitly (2026-08-03). The old wording — "after
        # entry window" — read as a PAUSE that would lift later, and it collides
        # with the FNO midday blackout, which really does reopen (13:00-14:00).
        # Both start at 13:00, so an MCX candidate blocked here looked like it
        # was merely waiting for 14:00. It is not: this is a hard stop until the
        # next session.
        return {"ok": False, "reason":
                f"{seg} entries closed for the day at {hh:02d}:{mm:02d} IST "
                f"(hard cutoff, not a pause)"}
    return {"ok": True}


async def place_entry(candidate: dict[str, Any],
                      judgment: dict[str, Any] | None = None,
                      context: dict[str, Any] | None = None,
                      strategy_id: int | None = None) -> dict[str, Any]:
    """Place a paper entry.

    ``strategy_id`` attributes the resulting position to a strategy row
    (BRD section 4.2). When omitted, the caller is presumed to be
    legacy auto-trader; the seed agentic strategy is resolved on-the-fly
    via ``strategies.active_strategy_for`` so historical attribution
    still holds while broader callers are migrated.
    """
    judgment = judgment or {}
    context = context or {}
    uid = require_uid()
    # Resolve strategy if caller didn't pass one. Late import to dodge
    # any service-layer circular-import surprise (strategies depends on
    # repositories, not on entry).
    if strategy_id is None:
        try:
            from . import strategies as strat_svc
            s = await strat_svc.active_strategy_for(uid)
            strategy_id = s.get("id") if s else None
        except Exception:
            strategy_id = None

    # ITB_THRESHOLD_ONLY=1 — user directive 2026-05-11: "if conviction
    # crosses the user threshold, execute the trade." Bypasses every
    # decision-level gate (cooldown, already_moved, fights_index, risk
    # budget, confirmation candle, 18-gate checklist) so only the
    # SYSTEM-level guards remain — entry window, max-per-underlying
    # (the user's own non-negotiable cap), phantom-strike, concurrent
    # cap, and margin.
    threshold_only = os.getenv("ITB_THRESHOLD_ONLY") == "1"

    # 0. Window gate — segment-aware so MCX commodity trades can fire
    # outside NSE hours (commodity session is 09:00-23:30 IST).
    win = _check_entry_window(candidate.get("segment"))
    if not win["ok"]:
        return {"placed": False, "rejected": "entry_window", "reasons": [win["reason"]]}

    # 0.0a SEGMENT KIND — index options are gated differently from stock options
    # from 2026-08-07. Both are "FNO" by segment, so they must be told apart by
    # the underlying, not the segment field.
    _seg_kind = _segment_kind(candidate)

    # 0.0b INDEX ENTRY WINDOW (user directive 2026-08-07). Index options trade
    # ONLY inside the configured window — nothing before, nothing after.
    #
    # From 1,353 closed trades: NFO's 09:30 slot was the single largest loss
    # pool in the book (202 trades, -202,447) and the first hour cost -341,600,
    # over half of NFO's total losses, while 12:00-12:30 was the one clearly
    # positive window (+100,074). Stock options are deliberately exempt and keep
    # their 09:30 start — this finding is about the index book.
    if _seg_kind == "index":
        _iw = await _index_window_check(uid)
        if not _iw["ok"]:
            return {"placed": False, "rejected": "index_entry_window",
                    "reasons": [_iw["reason"]]}

    # 0.0c CONVICTION WINDOW (user directive 2026-08-07) — a floor AND a
    # ceiling, per segment, user-configurable in Goal settings. Raising the
    # floor alone measurably made things worse; the losses sit at the top of the
    # range. See users._conviction_window for the numbers.
    _cw = await _conviction_window_check(uid, _seg_kind, candidate, book="paper")
    if not _cw["ok"]:
        return {"placed": False, "rejected": "conviction_window",
                "reasons": [_cw["reason"]]}

    # 0.0d PREMIUM FLOOR — a percentage stop is meaningless on a cheap contract.
    _pf = _premium_floor_check(_seg_kind, candidate, book="paper")
    if not _pf["ok"]:
        return {"placed": False, "rejected": "premium_floor",
                "reasons": [_pf["reason"]]}

    # 0.1 Midday blackout — SYSTEM gate, FNO only (MCX trades its own clock).
    if (candidate.get("segment") or "FNO").upper() != "MCX":
        midday = _check_midday_blackout()
        if not midday["ok"]:
            return {"placed": False, "rejected": "midday_blackout",
                    "reasons": [midday["reason"]]}

    # 0.5 Max-trades-per-day SYSTEM cap. Was previously buried in the
    # 18-gate checklist (via corpus.can_trade), so ITB_THRESHOLD_ONLY=1
    # bypassed it — the user saw fires exceed their stated max. Moved
    # to the SYSTEM tier so it's honoured regardless of bypass flags.
    # Source: trades_today on corpus_accounts (incremented at fire-time).
    # User directive 2026-05-21: "even when threshold is set, respect
    # the max trades/day".
    day_cap = await _check_max_trades_per_day(uid, book="paper")
    if not day_cap["ok"]:
        return {"placed": False, "rejected": "max_trades_per_day",
                "reasons": [day_cap["reason"]]}

    # 0.6 Day-peak P&L lock — SYSTEM gate, must run regardless of bypass
    # flags. Blocks entries entirely once the day's peak total-PnL has
    # bled off past the user envelope. Allows re-entry only on the side
    # OPPOSITE to the dominant book at trip, and only after NIFTY bias
    # has flipped — the "reverse CE↔PE if signals are reversing"
    # behaviour the user asked for 2026-05-25. See
    # app/services/day_peak_lock.py.
    # MCX commodities are a separate book + an after-hours (16:00-23:30) session;
    # the equity day's peak-PnL give-back shouldn't halt commodity trading (and
    # the lock's CE/PE "dominant side" logic is meaningless for BUY/SELL futures).
    from . import day_peak_lock
    lock = ({"allow": True} if (candidate.get("segment") or "").upper() == "MCX"
            else await day_peak_lock.preferred_side_after_trip(uid))
    if not lock.get("allow"):
        return {"placed": False, "rejected": "day_peak_lock",
                "reasons": [lock.get("reason") or "day-peak lock tripped"]}
    only_side = lock.get("only_side")
    if only_side and (candidate.get("side") or "") != only_side:
        return {"placed": False, "rejected": "day_peak_lock_side",
                "reasons": [f"day-peak lock active: only {only_side} entries "
                            f"allowed (candidate is {candidate.get('side')})"]}

    # 0.7 Day-PROFIT lock — REMOVED FROM PAPER by user directive (2026-07-24).
    # It was the reason only MCX traded: the lock ALREADY exempted MCX, so once
    # MCX banked the daily target (+₹192k vs a ₹25k target) it locked INDEX and
    # STOCK out for the day while MCX kept firing — "only MCX trading". Paper must
    # trade every ON segment all day, so this gate is off for paper by default.
    # LIVE keeps its OWN profit lock (live_settings.dayProfitLockInr, checked in
    # trader.preflight) — untouched. Re-enable for paper via ITB_PAPER_DAY_PROFIT_LOCK=1.
    if (os.getenv("ITB_PAPER_DAY_PROFIT_LOCK", "").strip().lower() in ("1", "true", "yes", "on")
            and (candidate.get("segment") or "").upper() != "MCX"):
        from . import day_profit_lock
        if await day_profit_lock.is_locked(uid):
            return {"placed": False, "rejected": "day_profit_lock",
                    "reasons": ["daily profit target already banked — "
                                "no new entries today"]}

    # 0.8 Day-LOSS lock — SYSTEM gate (2026-07-03). Once the daily max loss
    # trips, the book is flat and STAYS flat — all segments, MCX included:
    # a blown day doesn't get a second act on a different exchange.
    from . import day_loss_lock
    if await day_loss_lock.is_locked(uid):
        return {"placed": False, "rejected": "day_loss_lock",
                "reasons": ["daily max loss hit — book flattened, "
                            "no new entries today"]}

    # 0.9 Falling-knife re-entry guard — SYSTEM gate (2026-07-15). Block a fresh
    # entry into a contract whose last N closes were consecutive losses. Runs
    # regardless of ITB_THRESHOLD_ONLY (the per-signal cooldown below is bypassed
    # by it, which is how the same losing contract got re-bought all day).
    if _cooldowns_apply("paper"):
        knife = await _check_consec_sl_cooldown(uid, candidate.get("optionSymbol", ""))
        if not knife["ok"]:
            return {"placed": False, "rejected": "consec_loss_cooldown",
                    "reasons": [knife["reason"]]}

    # 0.95 Portfolio concentration cap — SYSTEM gate (2026-07-15, Section A3). One
    # underlying drove the tail losses (FINNIFTY spreads 12-16 deep; CRUDEOIL
    # options stacked). Cap simultaneous OPEN positions per underlying across the
    # options book so no single name can dominate the risk.
    _pos_cap = int(os.getenv("ITB_MAX_POS_PER_UNDERLYING", "3"))
    if PAPER_RELAX_GATES:
        _pos_cap = max(_pos_cap, 10)   # paper: allow more names to accumulate
    if _pos_cap > 0:
        try:
            from . import reversal_shadow as _rs
            _cand_und = (_rs._underlying_of(
                candidate.get("optionSymbol") or candidate.get("symbol") or "", None)
                or (candidate.get("underlying") or candidate.get("symbol") or "").upper())
            if _cand_und:
                _open = await paper_broker.get_positions()
                _same = sum(1 for p in _open
                            if _rs._underlying_of(p.get("symbol") or "", None) == _cand_und)
                if _same >= _pos_cap:
                    return {"placed": False, "rejected": "concentration_cap",
                            "reasons": [f"already {_same} open on {_cand_und} "
                                        f"(cap {_pos_cap}) — concentration guard"]}
        except Exception as e:  # noqa: BLE001 — guard must never crash a fire
            log.debug("concentration_cap_skipped", err=str(e))

    # 0.96 Reversal-entry filter — SYSTEM gate, OFF by default (2026-07-15,
    # Section A2). The shadow harness captures 3 confirmation signals per entry;
    # once /api/reversal-shadow/report proves which one separates winners from
    # losers, set ITB_REVERSAL_FILTER_SIGNAL to that name (e.g. "two_bar_mom") to
    # ENFORCE it. Until then it stays dark — we never enforce an unproven filter.
    _rev_sig = os.getenv("ITB_REVERSAL_FILTER_SIGNAL", "").strip()
    if _rev_sig:
        try:
            from . import reversal_shadow as _rs2
            _sigs = await _rs2.live_signal(candidate, uid)
            if _sigs.get(_rev_sig) is False:
                return {"placed": False, "rejected": "reversal_filter",
                        "reasons": [f"reversal filter '{_rev_sig}' failed — would be "
                                    f"entering against the {candidate.get('side')} confirmation"]}
        except Exception as e:  # noqa: BLE001
            log.debug("reversal_filter_skipped", err=str(e))

    if not threshold_only:
        # 0a. Same-symbol cooldown (per-signal — fall through to next eligible)
        cooldown = await _check_same_symbol_cooldown(uid, candidate.get("optionSymbol", ""))
        if not cooldown["ok"]:
            return {"placed": False, "rejected": "cooldown",
                    "reasons": [cooldown["reason"]]}

        # 0b. Already-moved guard (per-signal — fall through to next eligible)
        moved = await _check_already_moved(candidate)
        if not moved["ok"]:
            return {"placed": False, "rejected": "already_moved",
                    "reasons": [moved["reason"]]}

    # 0c. Max-2-per-underlying-per-day cap (Standing Directive 2026-05-08).
    # KEPT ON even in threshold-only mode — user marked this non-negotiable.
    per_under = await _check_max_per_underlying(uid, candidate)
    if not per_under["ok"]:
        return {"placed": False, "rejected": "max_per_underlying",
                "reasons": [per_under["reason"]]}

    # 0c-bis. Anti-whipsaw — never re-enter a name that already stopped out today.
    #
    # ENFORCED FOR PAPER ON NFO SINCE 2026-09-01, decoupled from the blanket
    # `ITB_PAPER_NO_COOLDOWNS=1` directive that had been switching it off with
    # every other cooldown. The counterfactual, on 14 clean days (no phantom
    # rows, no overnight-carry rows), replaying this gate's exact semantics:
    #
    #     refused 624 trades netting -Rs 278,057   (upper bound on the saving)
    #     NFO: 548 refused, -Rs 218,087
    #     MCX:  76 refused,  -Rs 59,970  BUT the 36 winners inside are worth
    #                                    +Rs 473,899 (avg Rs 13,164 vs NFO's 950)
    #
    # So the two exchanges want opposite answers, and blanket enforcement would
    # delete the mcx-momentum re-entry behaviour that makes it the only
    # positive-edge generator. MCX stays exempt via `_WHIPSAW_MCX` (still 0)
    # inside `_check_recent_stopout`; this switch only un-gates NFO.
    #
    # Treat -Rs 278k as an UPPER BOUND, not a forecast: it assumes the refused
    # slots stay empty, when freed capital would have gone to other signals.
    # ITB_PAPER_STOPOUT_GATE=0 restores the previous behaviour.
    if _cooldowns_apply("paper") or PAPER_STOPOUT_GATE:
        stopout = await _check_recent_stopout(uid, candidate)
        if not stopout["ok"]:
            return {"placed": False, "rejected": "stopped_out_today",
                    "reasons": [stopout["reason"]]}

    # 0c-ter. MCX options-only — block single-contract MCX futures (brokerage).
    mcx_gate = await _check_mcx_options_only(candidate)
    if not mcx_gate["ok"]:
        return {"placed": False, "rejected": "mcx_futures_disabled",
                "reasons": [mcx_gate["reason"]]}

    # 0d. Don't-fight-the-index gate — SYSTEM safety, KEPT ON even in
    # threshold-only mode (moved out of the threshold_only block 2026-06-25
    # after a relaxed gate let 55 counter-trend puts fire into a +1.08%
    # NIFTY rally, −₹51k). Still individually disable-able for testing via
    # ITB_RELAX_FIGHTS_INDEX=1, but that should stay 0 in any live run.
    fight = await _check_dont_fight_index(candidate)
    if not fight["ok"]:
        return {"placed": False, "rejected": "fights_index",
                "reasons": [fight["reason"]]}

    # 0d-bis. NO TREND-CHASING CE ON THE BOUNCE BOOK (2026-09-21, PAPER ONLY).
    #
    # Deliberately inline here, not added to _check_dont_fight_index: that
    # helper is also called by entry.run_live_gates, so changing it would move
    # real money. This block is on the paper path only.
    #
    # Shadow record, taken trades, by regime x side:
    #     TRENDING_UP   CE   42 tr   31.0% win   -9.61% avg   <- refused here
    #     TRENDING_UP   PE   18 tr   61.1% win   +5.43% avg
    #     TRENDING_DOWN CE   32 tr   62.5% win   +3.42% avg
    #     TRENDING_DOWN PE   24 tr   54.2% win   +6.40% avg
    # TRENDING_UP x CE is the only losing cell — a mean-reversion book buying
    # calls into a confirmed rally is chasing, not bouncing. Combined with the
    # existing fights_index veto (which drops PE in TRENDING_UP), bounce-news
    # now sits out TRENDING_UP entirely on paper.
    #
    # NOTE the data also says the PE veto is backwards (the winning side). That
    # veto runs at signal GENERATION in signals.py, which feeds live too, so it
    # is left alone here and flagged as a follow-up rather than changed on
    # paper-only grounds. Fails OPEN on a regime read error.
    if (str(candidate.get("generator") or "").lower() in ("bounce-news",)
            and (candidate.get("side") or "").upper() == "CE"
            and os.getenv("ITB_ALLOW_TREND_CHASE_CE") != "1"):
        try:
            from app.services import regime as _trend_rg
            _trc = await _trend_rg.classify()
            if (_trc.get("regime") or "").upper() == "TRENDING_UP":
                return {"placed": False, "rejected": "trend_chase_ce",
                        "reasons": ["bounce-news CE in a confirmed TRENDING_UP market "
                                    "— historically 31% win, -9.6% avg (chasing, "
                                    "not bouncing)"]}
        except Exception as e:  # noqa: BLE001 — never block an entry on this
            log.warning("trend_chase_gate_failed_open", err=str(e)[:110])

    # 0d-ter. THE NEWS MUST BE ABOUT THE STOCK (2026-09-21, PAPER ONLY,
    # bounce-news). A "news" trade whose only news is a market-wide headline is a
    # technical bounce with a label on it — and that is where this book loses.
    # Backtest of the exact matcher used here (news_specificity.names_underlying),
    # bounce-news 01-Aug..18-Sep, phantom-price days excluded:
    #
    #     names the traded stock     224 tr      +₹9,267   56.2% win   R:R 0.84
    #     generic / no stock named 1,405 tr    −₹735,606   39.9% win   R:R 0.56
    #
    # Read it honestly: stock-specific news is roughly BREAKEVEN, not a strong
    # edge. The value of this gate is avoidance — it removes ~98% of the losses
    # by not taking the generic-headline trades at all.
    #
    # The backtest could only see the stored thesis; here every driver headline
    # is checked too, so this gate is slightly more permissive than the numbers
    # above. Refusals are labelled news_not_specific, which the shadow book
    # records like any other gate — so what this turns away gets measured.
    # Paper only: live stock entries copy paper, but run_live_gates does not
    # carry this check. ITB_REQUIRE_SPECIFIC_NEWS=0 disables it. Fails OPEN.
    if (str(candidate.get("generator") or "").lower() == "bounce-news"
            and os.getenv("ITB_REQUIRE_SPECIFIC_NEWS", "1") == "1"
            and uid not in PAPER_LOOSE_UIDS):          # the A/B's loose arm skips it
        try:
            from app.services import news_specificity as _ns
            _ns_sym = candidate.get("symbol") or candidate.get("optionSymbol") or ""
            if not _ns.names_underlying(_ns_sym, _ns.candidate_texts(candidate)):
                return {"placed": False, "rejected": "news_not_specific",
                        "reasons": [f"no news driver names {_ns.underlying_of(_ns_sym)} "
                                    "— market-wide headlines only (historically "
                                    "39.9% win, -₹524/trade)"]}
        except Exception as e:  # noqa: BLE001 — never block an entry on this
            log.warning("news_specific_gate_failed_open", err=str(e)[:110])

    # 0d-ii. Fighting-the-tape SL-streak breaker + directional concentration
    # cap — SYSTEM safeties, always on (added 2026-06-25). Stop pouring
    # capital into a side that's repeatedly stopping out / over-concentrating.
    # The SL-streak breaker is a consecutive-loss pause, so it falls under the
    # same 18-Aug directive as the other cooldowns: paper does not get paused
    # for losing. It is triggered BY stop-outs, which on a measurement book
    # suppresses sampling exactly where the book is losing. Live keeps it —
    # run_live_gates passes book="live" explicitly.
    if _cooldowns_apply("paper"):
        streak = await _check_side_sl_streak(uid, candidate)
        if not streak["ok"]:
            return {"placed": False, "rejected": "side_sl_streak",
                    "reasons": [streak["reason"]]}
    concentration = await _check_directional_cap(uid, candidate)
    if not concentration["ok"]:
        return {"placed": False, "rejected": "directional_cap",
                "reasons": [concentration["reason"]]}
    delta_budget = await _check_net_delta_budget(uid, candidate)
    if not delta_budget["ok"]:
        return {"placed": False, "rejected": "net_delta_budget",
                "reasons": [delta_budget["reason"]]}

    # 0d-iii. Relative-strength gate — the stock's OWN move must agree with the
    # option side (catches index-aligned but stock-diverging losers).
    #
    # SKIPPED FOR bounce-news ON PAPER (2026-09-21). For a mean-reversion book
    # this gate refuses the setup itself: it rejects a CE on any stock that is
    # down on the day, and "down on the day" is exactly what a bounce buys
    # (see the rs-gate-fights-bounce finding). Shadow record: 149 bounce
    # candidates refused here won 80.5% at +26.7% avg — the worst-scoring gate in
    # the audit. Caveats, stated so nobody over-reads the saving: most of those
    # refusals predate 27-Aug (the gate barely fires on clean dates), so the
    # expected impact is modest; the case rests on the mechanism more than the
    # number. Live keeps the gate — run_live_gates calls it independently.
    # ITB_RS_GATE_BOUNCE_NEWS=1 restores it for paper.
    if (str(candidate.get("generator") or "").lower() != "bounce-news"
            or os.getenv("ITB_RS_GATE_BOUNCE_NEWS") == "1"):
        rs = await _check_relative_strength(candidate)
        if not rs["ok"]:
            return {"placed": False, "rejected": "relative_strength",
                    "reasons": [rs["reason"]]}

    # 0d-iv. Edge-profile selectivity gate — only take setups the analyst has
    # learned win >= the floor. The lesson→selectivity loop toward the goal.
    edge = await _check_edge_profile(uid, candidate)
    if not edge["ok"]:
        if PAPER_RELAX_GATES:
            log.info("paper_relax_gate", gate="edge_filter", uid=uid,
                     symbol=candidate.get("symbol"), was=edge["reason"][:120])
        else:
            return {"placed": False, "rejected": "edge_filter",
                    "reasons": [edge["reason"]]}

    # 0d-v. Shadow-only demotion — long options carry no capital until their
    # setup bucket has proven itself (2026-07-02; lifetime −₹788k SL bucket).
    shadow_gate = await _check_shadow_only(uid, candidate)
    if not shadow_gate["ok"]:
        return {"placed": False, "rejected": "shadow_only",
                "reasons": [shadow_gate["reason"]]}

    # 0d-vi. Asymmetric-payoff gate — planned reward must be ≥ floor × risk.
    payoff = await _check_payoff_ratio(uid, candidate)
    if not payoff["ok"]:
        if PAPER_RELAX_GATES:
            log.info("paper_relax_gate", gate="payoff_ratio", uid=uid,
                     symbol=candidate.get("symbol"), was=payoff["reason"][:120])
        else:
            return {"placed": False, "rejected": "payoff_ratio",
                    "reasons": [payoff["reason"]]}

    if not threshold_only:
        # 0e. Per-trade risk-budget gate (max-loss-INR ≤ 1.5% of corpus)
        risk = await _check_trade_risk(uid, candidate)
        if not risk["ok"]:
            return {"placed": False, "rejected": "trade_risk_budget",
                    "reasons": [risk["reason"]]}

    # 1. Phantom-strike guard — SYSTEM gate, always on, HARD-FAIL.
    # For futures (MCX commodities), the equivalent check is: verify
    # the future symbol resolves to a Samco token via get_quote. If
    # the quote doesn't come back with an LTP, the contract doesn't
    # exist or isn't tradeable today.
    if (candidate.get("instrumentType") or "option") == "future":
        future_sym = candidate.get("optionSymbol") or candidate.get("symbol") or ""
        try:
            q = await samco3.get_quote(future_sym)
        except Exception as e:
            return {"placed": False, "rejected": "phantom_strike",
                    "reasons": [f"quote unavailable for {future_sym}: {e}"]}
        if not q or not q.get("ltp"):
            return {"placed": False, "rejected": "phantom_strike",
                    "reasons": [f"{future_sym} did not return a tradeable quote"]}
        # Update the candidate's premium to the live LTP so SL/Target
        # math uses the current market rather than the stale signal-
        # generation snapshot.
        candidate["premium"] = float(q["ltp"])
        candidate["fillPrice"] = float(q["ltp"])
        # Skip the option-chain branch below; jump straight to the
        # order-placement section.
        return await _place_future_entry(uid, candidate, judgment, context,
                                         strategy_id=strategy_id)

    # Pulls the chain for the candidate's expiry and verifies the strike+side
    # actually exists. Samco 3.0 returns strikes under ``res.strPr[]`` with
    # ``ce``/``pe`` sub-rows that carry their own option ``sym`` — presence
    # of a non-empty sym is the existence proof we need.
    #
    # 2026-05-21 hardening: the chain-fetch used to soft-fail (try/except
    # that swallowed the error and let the order through). That's how
    # phantom contracts like SRF 2610 CE got filled — the verification
    # call errored and the guard fell open. Now: any inability to prove
    # the contract exists -> reject. Better to miss a trade than to fill
    # a contract that doesn't exist on Samco.
    # Existence proof splits by VENUE. MCX commodity options already carry a
    # chain-resolved Samco token from signal generation (commodity_signals
    # fetched the MCX chain and pinned opt_sym as optionSymbol). The equity
    # chain-verify below hardcodes the exchange to NFO/BFO — so for CRUDEOIL /
    # NATURALGAS it fetches an EMPTY chain (wrong exchange) and false-rejected
    # EVERY commodity fire (bug found 2026-07-13). For MCX, prove existence by
    # quoting the already-resolved token; equity/index keep the chain lookup.
    match_token: str | None = None
    exp_for_samco = candidate.get("expiryISO") or ""
    _is_mcx = (candidate.get("segment") or candidate.get("exchange") or "").upper() == "MCX"
    if _is_mcx:
        tok = candidate.get("optionSymbol") or candidate.get("samcoToken")
        if not tok:
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"MCX {candidate['symbol']} carries no resolved option "
                            f"token — refusing to fire."],
            }
        try:
            _mq = await samco3.get_quote(tok)
            _mltp = float((_mq or {}).get("ltp") or 0)
        except Exception as e:  # noqa: BLE001
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"MCX chain verify failed for {candidate['symbol']} "
                            f"({tok}): {type(e).__name__}: {e}. Refusing to fire."],
            }
        if _mltp <= 0:
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"MCX {candidate['symbol']} token {tok} has no live quote "
                            f"— refusing to fire a possibly-dead contract."],
            }
        match_token = tok
    else:
        exp_iso = candidate.get("expiryISO") or ""
        exp_for_samco = exp_iso
        if exp_iso and "-" in exp_iso:
            from datetime import datetime as _dt
            try:
                exp_for_samco = _dt.fromisoformat(exp_iso).strftime("%d%b%Y").upper()
            except ValueError:
                exp_for_samco = exp_iso
        chain_exc = "BFO" if candidate["symbol"] == "SENSEX" else "NFO"
        try:
            res = await samco3.get_option_chain(
                candidate["symbol"], exp_for_samco, chain_exc)
        except Exception as e:
            log.warning("phantom_strike_guard_chain_failed",
                        symbol=candidate.get("symbol"),
                        expiry=exp_for_samco, err=str(e))
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"Chain verification failed for {candidate['symbol']} "
                            f"{candidate['strike']} {candidate['side']} on "
                            f"{exp_for_samco} ({type(e).__name__}: {e}). "
                            f"Refusing to fire without proof the contract exists."],
            }
        if not isinstance(res, dict):
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"Chain for {candidate['symbol']} {exp_for_samco} "
                            f"returned non-dict ({type(res).__name__}). "
                            f"Refusing to fire without verifiable chain."],
            }
        strikes = (res or {}).get("strPr") or []
        if not strikes:
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"Chain for {candidate['symbol']} {exp_for_samco} "
                            f"returned an EMPTY strike list. Almost always means "
                            f"the expiry is wrong (e.g. computed Thursday for a "
                            f"stock that now expires Tuesday). Refusing to fire."],
            }
        side_key = "ce" if candidate["side"] == "CE" else "pe"
        for row in strikes:
            try:
                if abs(float(row.get("prc") or 0) - float(candidate["strike"])) < 0.01:
                    side_row = row.get(side_key) or {}
                    sym_tok = side_row.get("sym")
                    if sym_tok:
                        match_token = sym_tok
                        break
            except (ValueError, TypeError):
                continue
        if not match_token:
            return {
                "placed": False, "rejected": "phantom_strike",
                "reasons": [f"Strike {candidate['symbol']} {candidate['strike']} "
                            f"{candidate['side']} not listed on Samco 3.0 chain "
                            f"for {exp_for_samco}. Refusing to fire — would be "
                            f"a phantom position."],
            }
    # Pin the resolved Samco token onto the candidate so downstream code
    # (paper_broker.place_order, monitor) can use it directly instead of
    # re-deriving it from the symbol string at every tick.
    candidate["samcoToken"] = match_token

    # Refresh ``candidate["premium"]`` with the LIVE option LTP before
    # the budget gate runs below. signals.py seeds premium as a rough
    # estimate (``spot_ltp × 0.02``) — sometimes 1.5–2× off from the
    # actual option price. Using that estimate in the per-trade budget
    # math undersized per_lot_cost and produced trades that cost
    # ~1.7× the declared budget (incident 2026-05-27). One extra
    # quote call per fire, cached by samco3 — negligible vs accuracy.
    try:
        live_q = await samco3.get_quote(match_token)
        live_ltp = float(live_q.get("ltp") or 0)
        if live_ltp > 0:
            candidate["premium"] = live_ltp
    except Exception as _e:
        log.debug("premium_refresh_failed",
                   token=match_token, err=str(_e))

    # 3.5b Strategy budget sizing (per-trade + total cap). Moved here
    # from before the chain fetch so we now size against the REAL fill
    # price, not the cheap signal estimate. Mirrors the logic of the
    # original 3.5/3.6 block above; that earlier block is unreachable
    # for option fires because it runs before this point with the
    # estimate. Keeping the earlier block for the futures path (which
    # has its own premium-resolution branch at _place_future_entry).
    effective_qty = int(candidate["lotSize"])
    if strategy_id:
        try:
            from app.repositories import strategies as _strat_repo
            s_row = await _strat_repo.get_by_id(strategy_id)
            if s_row and s_row.get("allocation_mode") == "fixed_rupee":
                per_lot_cost = float(candidate["lotSize"]) * float(candidate.get("premium") or 0)
                per_trade_budget = float(s_row.get("allocation_value") or 0)
                if per_lot_cost > 0 and per_trade_budget > 0:
                    num_lots = int(per_trade_budget // per_lot_cost)
                    if num_lots <= 0:
                        return {
                            "placed": False, "rejected": "per_trade_budget_too_small",
                            "perTradeBudget": per_trade_budget,
                            "perLotCost": per_lot_cost,
                            "reasons": [
                                f"per-trade budget ₹{per_trade_budget:,.0f} < per-lot "
                                f"cost ₹{per_lot_cost:,.0f} ({candidate['lotSize']}× "
                                f"₹{candidate['premium']}) — raise the budget or pick a "
                                f"signal with a smaller lot cost.",
                            ],
                        }
                    effective_qty = num_lots * int(candidate["lotSize"])

            if s_row and s_row.get("total_budget_inr") is not None:
                total_cap = float(s_row["total_budget_inr"])
                from app.database import client as _db
                used_row = await _db.query_one(
                    """SELECT COALESCE(SUM(qty * entry_price), 0) AS used
                         FROM paper_positions
                        WHERE strategy_id = :sid AND status = 'OPEN'""",
                    {"sid": strategy_id},
                )
                used_now = float((used_row or {}).get("used") or 0)
                this_trade_cost = float(effective_qty) * float(candidate.get("premium") or 0)
                if used_now + this_trade_cost > total_cap + 0.01:
                    return {
                        "placed": False, "rejected": "strategy_budget_exhausted",
                        "totalBudget": total_cap, "usedNow": used_now,
                        "thisTradeCost": this_trade_cost,
                        "reasons": [
                            f"strategy total cap ₹{total_cap:,.0f} reached: "
                            f"already deployed ₹{used_now:,.0f}, this trade "
                            f"adds ₹{this_trade_cost:,.0f} — wait for an exit "
                            f"to free capacity or raise the cap.",
                        ],
                    }
        except Exception as _e:
            log.warning("budget_sizing_failed_post_chain",
                         strategy_id=strategy_id, err=str(_e))

    # ``checklist`` is consumed by the success return at the bottom. Under
    # ITB_THRESHOLD_ONLY=1 we skip the 18-gate run entirely — initialise
    # the placeholder here so the success path can always reference
    # ``checklist["gates"]`` without UnboundLocalError. Past incident
    # (2026-05-25): every auto-fire crashed with "cannot access local
    # variable 'checklist'" the moment the entry window opened, silently
    # killing the entire auto-trader tick. Single source of truth: this
    # variable is always defined before any code path that reads it.
    checklist: dict[str, Any] = {"gates": [], "failed": [], "passed": True}

    if not threshold_only:
        # 1b. 5-min confirmation candle (active only in the first 30 min of
        # the session, stocks only — indices handled by index_intel timing).
        confirmation = await _check_confirmation_candle(candidate)
        if not confirmation["ok"]:
            return {
                "placed": False,
                "rejected": "confirmation_pending",
                "reasons": [confirmation["reason"]],
            }

        # 2. 18-gate checklist
        checklist = await run_checklist(uid, candidate, judgment, context)
        if not checklist["passed"]:
            return {
                "placed": False, "rejected": "gates",
                "gates": checklist["gates"],
                "reasons": [f"#{g['id']} {g['name']}: {g['reason']}" for g in checklist["failed"]],
            }

    # 3. Concurrent-position cap. Convention: `<= 0` means unlimited —
    # set `trading.max_concurrent_positions: 0` in the profile YAML to
    # disable the gate entirely. The buying-power gate below is the
    # natural ceiling once the headcount limit is off.
    if MAX_CONCURRENT_POSITIONS > 0:
        open_list = await paper_broker.get_positions()
        if len(open_list) >= MAX_CONCURRENT_POSITIONS:
            return {
                "placed": False, "rejected": "max_concurrent_positions",
                "openPositions": len(open_list), "cap": MAX_CONCURRENT_POSITIONS,
                "reasons": [f"{len(open_list)}/{MAX_CONCURRENT_POSITIONS} concurrent positions "
                            f"already open — cap reached. Wait for an exit (SL/Target/EOD) to free a slot."],
            }

    # 3.5 Strategy budget sizing for OPTIONS lives further down (§ 3.5b)
    # — AFTER the phantom-strike guard fetches the live option chain
    # and refreshes ``candidate["premium"]`` to the real fill price.
    # The earlier-position check that used the signal-side estimate
    # produced trades costing ~1.7× the stated budget (2026-05-27).
    # ``effective_qty`` defaults to one lot here; § 3.5b may scale it.
    effective_qty = int(candidate["lotSize"])

    # § 3.5b — Conviction-weighted sizing (2026-06-29). Tilt size toward A+
    # setups, HARD-bounded by the per-trade risk budget (the same
    # MAX_LOSS_PER_TRADE_PCT the risk gate enforces) so blow-up risk NEVER
    # rises — high conviction just fills more of the already-permitted budget,
    # marginal conviction stays at one lot. Concentrating capital on the
    # highest-probability trades is the core expectancy lever toward the goal.
    try:
        from app.repositories import corpus as _corpus_d, users as _users_d
        lot = int(candidate["lotSize"]) or 1
        premium = float(candidate.get("premium") or 0)
        conv = float(candidate.get("convictionPct") or 0)
        prof = await _users_d.get_profile(uid) or {}
        sl_pct = float(prof.get("slPct") or 7) / 100
        ctot = float((await _corpus_d.get_corpus(uid) or {}).get("current_corpus") or 0)
        if lot > 0 and premium > 0 and sl_pct > 0 and ctot > 0:
            # Lift the budget with conviction — confident trades spend more.
            budget = ctot * MAX_LOSS_PER_TRADE_PCT / 100 * _conviction_budget_mult(conv)
            risk_max_lots = max(1, int(budget / (lot * premium * sl_pct)))
            frac = min(1.0, max(0.0, (conv - 75) / 20))   # 75→1 lot, 95+→full (lifted) budget
            conv_lots = max(1, min(risk_max_lots, 1 + round((risk_max_lots - 1) * frac)))
            # The ceiling applies AFTER conviction sizing, so it bounds the
            # result rather than the intent — see MAX_TRADE_NOTIONAL_INR.
            conv_lots = _cap_lots_to_notional(
                conv_lots, lot, premium,
                symbol=str(candidate.get("optionSymbol") or ""))
            effective_qty = conv_lots * lot
            if conv_lots > 1:
                log.info("conviction_sized", symbol=candidate.get("optionSymbol"),
                         conv=conv, lots=conv_lots, risk_max_lots=risk_max_lots,
                         budget_mult=round(_conviction_budget_mult(conv), 2))
    except Exception as e:  # noqa: BLE001 — sizing is best-effort; fall back to 1 lot
        log.debug("conviction_sizing_skipped", err=str(e))

    # § 3.5b-MCX — FIXED lot count on commodities (user directive 2026-08-05:
    # "for mcx we used to buy 10 lot for every trade").
    #
    # Conviction-weighted sizing is wrong for this book. `frac` only starts
    # lifting size above 75 conviction, and the bounce generator caps its own
    # conviction at 85 — so mcx-bounce could never exceed ~40% of the permitted
    # size while mcx-momentum, which scores higher, sized bigger. That would
    # have structurally under-weighted the house strategy against the very
    # generator it was built to displace.
    #
    # The ₹2L trade-cost ceiling and available funds STILL bind: this sets the
    # intended lot count, it does not license spending past the cap. If even one
    # lot breaches the cap the contract is refused upstream, as before.
    if (candidate.get("segment") or "").upper() == "MCX":
        try:
            _lot = int(candidate["lotSize"]) or 1
            _prem = float(candidate.get("premium") or candidate.get("estPremium") or 0)
            if _lot > 0 and _prem > 0:
                _cash = await paper_broker.get_available_cash()
                _avail = float((_cash or {}).get("available_cash") or 0)
                _cap = min(MCX_MAX_TRADE_COST, max(0.0, _avail))
                _afford = max(1, int(_cap / (_lot * _prem))) if _cap > 0 else 1
                _lots = max(1, min(MCX_FIXED_LOTS, _afford))
                # OPTIONAL PER-TRADE RISK CAP (2026-09-21) — OFF BY DEFAULT.
                #
                # Fixed lots make one commodity trade outweigh a day of stock
                # trades. First ladder week (11–18 Sep):
                #     mcx-bounce    avg notional ₹263,054   avg loss −₹25,972
                #     bounce-news   avg notional  ₹13,130   avg loss  −₹1,323
                # Setting ITB_PAPER_MCX_RISK_CAP_INR to a rupee figure trims the
                # lot count so (lots x lot x premium x stop) stays under it. It
                # only ever REDUCES size, never adds.
                #
                # Off by default because it reverses the operator's standing
                # directive of 2026-08-05 ("for mcx we used to buy 10 lot for
                # every trade") — that is the operator's call, not this code's.
                # Deliberately NOT built on corpus x MAX_LOSS_PER_TRADE_PCT: on a
                # ₹9.18M paper corpus that is a ₹137k budget, which would RAISE
                # MCX size rather than bound it.
                try:
                    _mcx_risk_cap = float(os.getenv("ITB_PAPER_MCX_RISK_CAP_INR", "0") or 0)
                except ValueError:
                    _mcx_risk_cap = 0.0
                if _mcx_risk_cap > 0:
                    from app.services import exit_experiment as _xe
                    _mcx_sl = max(0.01, float(_xe.SL_PCT) / 100)
                    _risk_lots = max(1, int(_mcx_risk_cap / (_lot * _prem * _mcx_sl)))
                    if _risk_lots < _lots:
                        log.info("mcx_risk_capped", symbol=candidate.get("optionSymbol"),
                                 fixed_lots=_lots, risk_lots=_risk_lots,
                                 risk_cap=_mcx_risk_cap, stop_pct=round(_mcx_sl * 100, 1))
                        _lots = _risk_lots
                effective_qty = _lots * _lot
                if _lots < MCX_FIXED_LOTS:
                    # Say so rather than quietly filling small — a short fill on
                    # a fixed-size book is a funding/cap signal, not a detail.
                    log.warning("mcx_fixed_lots_capped",
                                symbol=candidate.get("optionSymbol"),
                                wanted=MCX_FIXED_LOTS, filled=_lots,
                                cap=round(_cap), cost_per_lot=round(_lot * _prem))
                else:
                    log.info("mcx_fixed_lots", symbol=candidate.get("optionSymbol"),
                             lots=_lots, qty=effective_qty,
                             cost=round(effective_qty * _prem))
        except Exception as e:  # noqa: BLE001 — never block an entry on sizing
            log.warning("mcx_fixed_lots_failed", err=str(e)[:110])

    # § 3.5b-RISK — FIXED-RISK base size (2026-11-17). See PAPER_RISK_PER_TRADE_INR.
    # Overrides every base size above; the mandate and index equal-weight blocks
    # below stand down while it is on. Trim-only layers still follow.
    _fixed_risk = False
    _fixed_lot: int | None = None
    if PAPER_RISK_PER_TRADE_INR > 0:
        try:
            from app.repositories import users as _users_r3
            from app.services import exit_experiment as _xe2
            from app.live_sleeve.execute import contract_meta as _cm3
            _tok3 = candidate.get("samcoToken") or candidate.get("optionSymbol") or ""
            _lot3 = (int((_cm3(_tok3) or {}).get("lotSiz") or 0)
                     or int(candidate.get("lotSize") or 0))
            _prem3 = float(candidate.get("premium") or candidate.get("entry")
                           or candidate.get("estPremium") or 0)
            _stop3 = _xe2.stop_pct_for(candidate.get("generator"))
            if _stop3 is None:   # package not governing: the profile stop applies
                _prof3 = await _users_r3.get_profile(uid) or {}
                _stop3 = float(_prof3.get("slPct") or 7)
            # The premium may have been refreshed since the floor gate ran on the
            # signal's estimate — a dust price must not reach the sizer.
            _pf3 = _premium_floor_check(_seg_kind, {**candidate, "premium": _prem3}, book="paper")
            if not _pf3["ok"]:
                return {"placed": False, "rejected": "premium_floor",
                        "reasons": [_pf3["reason"] + " (refreshed price, fixed-risk sizing)"]}
            if _lot3 > 0 and _prem3 > 0 and _stop3 > 0:
                _lots3 = fixed_risk_lots(PAPER_RISK_PER_TRADE_INR, _lot3, _prem3, _stop3 / 100)
                _cash3 = await paper_broker.get_available_cash()
                _afford3 = int(float((_cash3 or {}).get("available_cash") or 0) // (_lot3 * _prem3))
                if _afford3 >= 1:
                    _lots3 = min(_lots3, _afford3)
                _lots3 = _cap_lots_to_notional(_lots3, _lot3, _prem3,
                                               symbol=str(candidate.get("optionSymbol") or ""))
                effective_qty = _lots3 * _lot3
                _fixed_lot = _lot3
                _fixed_risk = True
                _risk3 = _lots3 * _lot3 * _prem3 * _stop3 / 100
                log.info("paper_fixed_risk_sized", uid=uid, symbol=candidate.get("optionSymbol"),
                         generator=candidate.get("generator"), lots=_lots3, lot=_lot3,
                         premium=_prem3, stop_pct=_stop3, risk_inr=round(_risk3),
                         budget=PAPER_RISK_PER_TRADE_INR)
                if _risk3 > 2 * PAPER_RISK_PER_TRADE_INR:
                    log.warning("paper_fixed_risk_one_lot_over_budget",
                                symbol=candidate.get("optionSymbol"), risk_inr=round(_risk3),
                                budget=PAPER_RISK_PER_TRADE_INR,
                                detail="a single lot already risks over 2x the budget")
        except Exception as e:  # noqa: BLE001 — never block an entry on sizing
            log.warning("paper_fixed_risk_failed", err=str(e)[:110])

    # § 3.5c — Regime size multiplier (2026-06-29, Tier 2). In a VOLATILE
    # session the classifier halves size; in MIXED it trims. Only ever scales
    # DOWN (never up), so risk stays bounded. Lean out when the tape is hostile.
    try:
        from app.services import regime as _regime
        _rp = await _regime.regime_params()
        _smult = float(_rp.get("size_mult", 1.0))
        lot = int(candidate["lotSize"]) or 1
        if _smult < 1.0 and effective_qty > lot:
            reg_lots = max(1, round((effective_qty // lot) * _smult))
            if reg_lots * lot < effective_qty:
                effective_qty = reg_lots * lot
                log.info("regime_sized", symbol=candidate.get("optionSymbol"),
                         regime=_rp.get("regime"), size_mult=_smult, qty=effective_qty)
    except Exception as e:  # noqa: BLE001
        log.debug("regime_sizing_skipped", err=str(e))

    # § 3.5d — LLM judge size verdict (Theme 3). Trim-only (cap at 1.0) so the
    # judge can shrink a marginal trade but never push size past the
    # risk-bounded conviction sizing above.
    try:
        jm = min(1.0, float(candidate.get("judge_size_mult") or 1.0))
        lot = int(candidate["lotSize"]) or 1
        if jm < 1.0 and effective_qty > lot:
            jl = max(1, round((effective_qty // lot) * jm))
            if jl * lot < effective_qty:
                effective_qty = jl * lot
                log.info("judge_sized", symbol=candidate.get("optionSymbol"),
                         size_mult=jm, qty=effective_qty)
    except Exception:  # noqa: BLE001
        pass

    # § 3.5e — Drawdown-adaptive throttle (Theme 6). Size down as the day gives
    # back its peak profit — a smooth de-risk vs the binary day-peak halt.
    try:
        from app.services import risk as _risk
        tm = float((await _risk.drawdown_throttle(uid)).get("mult", 1.0))
        lot = int(candidate["lotSize"]) or 1
        if tm < 1.0 and effective_qty > lot:
            tl = max(1, round((effective_qty // lot) * tm))
            if tl * lot < effective_qty:
                effective_qty = tl * lot
                log.info("drawdown_throttled", symbol=candidate.get("optionSymbol"),
                         mult=tm, qty=effective_qty)
    except Exception:  # noqa: BLE001
        pass

    # Re-snap to whole lots after the trims (2026-11-17). Fixed-risk sizing uses
    # the contract master's lot (_fixed_lot); the trims above divide by
    # candidate["lotSize"]. Where the two differ, a trim could leave a quantity
    # that is not a multiple of the real lot.
    if _fixed_risk and _fixed_lot:
        effective_qty = max(1, effective_qty // _fixed_lot) * _fixed_lot

    # Per-user PAPER lot mandate (user directive 2026-07-13). Showcase accounts
    # (AB10003 → 10) buy a fixed lot COUNT at the REAL ScripMaster exchange lot
    # so low-premium options aren't dust — capped by available cash so a
    # huge-lot commodity (SILVER lot ≈ ₹2.1L) can't exceed the corpus. This is a
    # MANDATE: it overrides the conviction/regime/judge down-scaling above.
    _row_lot_override: int | None = _fixed_lot   # the real lot fixed-risk sized with
    # Per-segment lot preference (2026-07-16) — the lot size the user chose for
    # THIS trade type (MCX / index option / stock option) drives paper sizing,
    # taking precedence over the showcase lot mandate. Same preference the live
    # sleeve reads, so paper and real money size identically.
    _seg_lots = 0
    try:
        from . import segment_prefs as _segp
        _segname = _segp.classify(symbol=candidate.get("optionSymbol") or "",
                                  segment=candidate.get("segment") or "",
                                  underlying=candidate.get("symbol") or "")
        _sp = await _segp.resolve(uid, _segname)
        if _sp.get("customised"):
            _seg_lots = int(_sp.get("lots") or 0)
    except Exception as e:  # noqa: BLE001 — never break a fire on a prefs read
        log.debug("segment_lots_skipped", err=str(e))
    _mandate = _seg_lots or PAPER_LOT_MANDATE.get((uid or "").upper())
    if _mandate and not _fixed_risk:     # fixed-risk sizing supersedes lot-count mandates
        from app.live_sleeve.execute import contract_meta as _cm
        _tok = candidate.get("samcoToken") or candidate.get("optionSymbol") or ""
        _real_lot = int((_cm(_tok) or {}).get("lotSiz") or 0) or int(candidate.get("lotSize") or 1)
        _prem = float(candidate.get("premium") or 0)
        _cash0 = await paper_broker.get_available_cash()
        _avail0 = float(_cash0.get("available_cash") or 0)
        _afford = int(_avail0 // (_real_lot * _prem)) if (_real_lot * _prem) > 0 else _mandate
        _lots = max(1, min(_mandate, _afford))
        effective_qty = _lots * _real_lot
        _row_lot_override = _real_lot
        log.info("paper_lot_mandate", uid=uid, target=_mandate, lots=_lots,
                 real_lot=_real_lot, qty=effective_qty, symbol=candidate.get("symbol"))

    # EQUAL-WEIGHT INDEX SIZING — PAPER ONLY (2026-08-12, user directive).
    #
    # Paper sized by LOT COUNT, so "one lot" meant wildly different money per
    # contract and the book's result was decided by which contract happened to
    # be expensive rather than by the strategy. Measured on today's paper book:
    #
    #   notional < ₹5k    24 trades   +₹3,660
    #   ₹5k-15k           19 trades   +₹5,567
    #   > ₹15k             3 trades   −₹5,940   <- all three stop-outs
    #
    # BANKNIFTY at ₹645 × lot 30 = ₹19,350 carried NINE TIMES the risk of
    # SENSEX at ₹221 × lot 10 = ₹2,210, yet both counted as "1 lot": a +36.6%
    # winner made ₹767 while a −15.6% loser cost ₹3,070. Re-running the same
    # trades, entries and exits at one equal notional turns the day from
    # +₹3,287 into +₹17,926 — the strategy was fine; the weighting was not.
    #
    # So every INDEX paper entry is sized to a fixed rupee budget instead: at
    # ₹20,000 that is 1 lot of BANKNIFTY and ~9 of SENSEX, i.e. equal weight
    # per contract. Rounds to the NEAREST whole lot (never below 1) and is
    # capped by available cash.
    #
    # PAPER ONLY, by construction: this is `place_entry`, and the live mirror
    # re-sizes independently from `perTradeRiskInr` in trader.mirror(), so real
    # money is untouched. INDEX ONLY: stocks and MCX keep their existing sizing
    # (MCX has its own notional cap immediately below).
    _underlying = (candidate.get("symbol") or "").upper()
    if PAPER_INDEX_BUDGET_INR > 0 and _underlying in _INDEX_SET and not _fixed_risk:
        from app.live_sleeve.execute import contract_meta as _cm2
        _tok2 = candidate.get("samcoToken") or candidate.get("optionSymbol") or ""
        _lot2 = int((_cm2(_tok2) or {}).get("lotSiz") or 0) or int(candidate.get("lotSize") or 0)
        _prem2 = float(candidate.get("premium") or candidate.get("entry")
                       or candidate.get("estPremium") or 0)
        if _lot2 > 0 and _prem2 > 0:
            _per_lot = _lot2 * _prem2
            _want = max(1, round(PAPER_INDEX_BUDGET_INR / _per_lot))
            _cash2 = await paper_broker.get_available_cash()
            _afford2 = int(float(_cash2.get("available_cash") or 0) // _per_lot)
            _lots2 = max(1, min(_want, _afford2)) if _afford2 >= 1 else 1
            effective_qty = _lots2 * _lot2
            _row_lot_override = _lot2
            log.info("paper_index_equal_weight", uid=uid,
                     symbol=_underlying, budget=PAPER_INDEX_BUDGET_INR,
                     per_lot=round(_per_lot), lots=_lots2, qty=effective_qty,
                     notional=round(_lots2 * _per_lot))

    # MCX single-trade notional cap (2026-07-15, AB10003 loss review). A flat
    # 10-lot mandate on MCX's huge lot sizes produced catastrophic single-trade
    # losses (569355 25000-qty → −₹1.36L on 07-14; 569982/983 −₹35k each on
    # 07-15). Cap the per-trade MCX notional (qty × premium) so one commodity
    # option can't dominate the book — re-derive lots under the cap. PAPER MCX only.
    _is_mcx_seg = (candidate.get("segment") or candidate.get("exchange") or "").upper() == "MCX"
    if _is_mcx_seg:
        _cap = float(os.getenv("ITB_MCX_MAX_NOTIONAL_INR", "100000"))
        _prem = float(candidate.get("premium") or candidate.get("entry")
                      or candidate.get("estPremium") or 0)
        _lot_u = _row_lot_override or int(candidate.get("lotSize") or 1) or 1
        if _cap > 0 and _prem > 0 and effective_qty * _prem > _cap:
            _max_lots = max(1, int(_cap // (_lot_u * _prem)))
            _new_qty = _max_lots * _lot_u
            if _new_qty < effective_qty:
                log.info("mcx_notional_capped", uid=uid, symbol=candidate.get("symbol"),
                         was=effective_qty, now=_new_qty, cap_inr=_cap, prem=_prem)
                effective_qty = _new_qty

    # Mistake-ledger enforcement — turn captured learning into fewer red trades.
    # The Learner records losing patterns (segment/underlying/side/regime); here
    # the REAL fire path consults them: an escalated/`avoid` lesson vetoes, a soft
    # one downsizes. Placed AFTER the lot mandate so a proven loser is stopped or
    # trimmed even when mandated. Never crashes a fire (best-effort).
    if LEDGER_ENFORCE:
        try:
            from app.orchestration import mistake_ledger as _ml
            from app.services import regime as _reg
            _reg_now = (await _reg.regime_params()).get("regime")
            _und = ((candidate.get("underlying") or "").upper()
                    or (candidate.get("symbol") or "").split(" ")[0].upper())
            _lv = await _ml.guard_candidate(
                uid, segment=candidate.get("segment"), underlying=_und,
                side=candidate.get("side"), regime=_reg_now)
            if _lv.get("block"):
                log.info("ledger_veto", uid=uid, symbol=candidate.get("symbol"),
                         reason=_lv.get("reason"))
                return {"placed": False, "rejected": "mistake_ledger",
                        "reasons": [_lv.get("reason")
                                    or "matched a hardened losing pattern in the mistake ledger"]}
            _sm = float(_lv.get("size_mult") or 1.0)
            _lot = _row_lot_override or int(candidate["lotSize"]) or 1
            if _sm < 1.0 and effective_qty > _lot:
                _dl = max(1, round((effective_qty // _lot) * _sm))
                if _dl * _lot < effective_qty:
                    effective_qty = _dl * _lot
                    log.info("ledger_downsized", uid=uid, symbol=candidate.get("symbol"),
                             size_mult=_sm, qty=effective_qty, reason=_lv.get("reason"))
        except Exception as e:  # noqa: BLE001 — enforcement must never break a fire
            log.debug("ledger_enforce_skipped", err=str(e))

    # 3b. STRICT no-re-entry (2026-07-24): never re-enter a contract already
    # open. One open position per contract — no scaling/averaging/duplicate,
    # paper or live. Rejects BEFORE any order fires (clean; no phantom order,
    # no monitor/counter side-effects). paper_broker.open_position enforces the
    # same rule as an un-bypassable backstop.
    if await paper_broker.is_contract_open(candidate["optionSymbol"]):
        return {
            "placed": False, "rejected": "duplicate_open_contract",
            "reasons": [
                f"Already holding an open position in {candidate['optionSymbol']} — "
                f"re-entry of the same contract is blocked (strict one-position-"
                f"per-contract rule)."
            ],
        }

    # 4. Buying-power gate
    side = "BUY"  # paper builds CE/PE long-side only
    trade_cost = paper_broker.trade_cost_for(
        side=side, qty=effective_qty, price=candidate["premium"],
    )
    cash = await paper_broker.get_available_cash()
    if trade_cost > cash["available_cash"]:
        return {
            "placed": False, "rejected": "insufficient_margin",
            "buyingPower": cash, "tradeCost": round(trade_cost, 2),
            "reasons": [
                f"Need ₹{round(trade_cost)} ({side} {effective_qty} @ "
                f"₹{candidate['premium']}) — available cash ₹{round(cash['available_cash'])} "
                f"(corpus ₹{round(cash['current_corpus'])} minus "
                f"₹{round(cash['locked'])} locked across {cash['open_positions']} open positions)."
            ],
        }

    # 5. place_order — through the execution gate (2026-07-03): paper
    # unless the three live keys turn. Same virtual fill today.
    from . import execution
    order = await execution.place_order(
        uid,
        symbol=candidate["optionSymbol"], exchange="NFO",
        side="BUY", qty=effective_qty,
        price=round(float(candidate.get("premium") or 0), 2),
        order_type="LIMIT", product="MIS", opening=True,
    )
    if not order.get("orderNumber"):
        return {"placed": False, "rejected": "order_failed",
                "raw": order,
                "reasons": [order.get("statusMessage") or "Order rejected"]}

    # 6. Open the position — attribute to strategy_id (BRD 4.2).
    # Pass the signal's per-contract lot size so the position row knows
    # "this is 6 lots × 2,075 = 12,450 contracts" — UI displays both.
    # Tag MCX options as MCX/NRML (2026-07-15): they were booked NFO/MIS, so the
    # 15:15 MIS cutoff + 15:25 equity EOD flattened them at the equity close (8h
    # before MCX's 23:30) AND the 23:25 MCX sweep (filters exchange=MCX) couldn't
    # find them. Correct tagging makes the equity cutoffs skip them and the MCX
    # sweep own them, so commodity trades run their full session.
    _is_mcx_pos = (candidate.get("segment") or candidate.get("exchange") or "").upper() == "MCX"
    _pos_exchange = "MCX" if _is_mcx_pos else "NFO"
    _pos_product = "NRML" if _is_mcx_pos else "MIS"
    position = await paper_broker.open_position(
        symbol=candidate["optionSymbol"], exchange=_pos_exchange, product=_pos_product,
        side="BUY", qty=effective_qty,
        entry_price=order["fillPrice"], order_id=order["orderNumber"],
        thesis=judgment.get("thesis", ""),
        # NEWS EVIDENCE PERSISTED (2026-08-11). The strategy is news-driven, yet
        # no trade recorded WHAT the news said at entry — meta held only
        # strike/expiry/premium, so "do news-backed trades outperform?" — the
        # question that validates the entire premise — was unanswerable over
        # 1,400+ trades. Recorded from here on; cohort analysis becomes possible
        # once enough rows carry it.
        meta={"strike": candidate["strike"],
              "expiryISO": candidate.get("expiryISO"),
              "premium": candidate.get("premium"),
              "newsBearing": candidate.get("newsBearing"),
              "newsNet": candidate.get("newsNet"),
              # Minutes since the freshest driver at entry (2026-09-30) — the
              # "were we late?" measurement. See signals._aggregate_from_news.
              "newsAgeMin": candidate.get("newsAgeMin"),
              "drivers": (candidate.get("drivers") or [])[:6]},
        strategy_id=strategy_id,
        lot_size=_row_lot_override or int(candidate["lotSize"]),
        conviction_pct=candidate.get("convictionPct"),
        generator=candidate.get("generator"),
    )

    # 7. Register in monitor
    from . import monitor   # late import — monitor depends on paper_broker which depends on us via signals
    trade = await monitor.register_trade(
        symbol=candidate["optionSymbol"], entry_price=order["fillPrice"],
        qty=effective_qty, order_id=order["orderNumber"],
        side="BUY", thesis=judgment.get("thesis", ""),
        # The MAIN options path — this is where the bounce family's exits are set.
        generator=candidate.get("generator"),
    )

    # 8. Bump trades_today counter.
    await corpus_data.increment_trades_today(uid)

    # 9. SHADOW-ONLY: capture reversal-confirmation signals at entry (candles are
    # fresh now; post-hoc is impossible — Samco keeps only ~9h of 1-min bars).
    # Never blocks the fire (best-effort). Measures which signal best predicts
    # the immediate-adverse losers before we ever enforce a filter.
    try:
        from . import reversal_shadow
        await reversal_shadow.record_at_entry(
            uid, candidate, order["fillPrice"], order_id=order.get("orderNumber"))
    except Exception:  # noqa: BLE001
        pass

    # 9b. SHADOW-ONLY: per-contract geometry (2026-08-31). Computes what a
    # noise-scaled stop/target/qty WOULD have been for this exact fire and
    # records it next to the actual geometry — the measurement the blanket-%
    # regime never had (the 08-10 time stop died for lack of exactly this).
    # Same contract as reversal_shadow above: candles are only fresh NOW, and
    # a failure here must never touch the fire.
    try:
        from . import trade_geometry
        await trade_geometry.record_at_entry(
            uid, candidate, order["fillPrice"], qty=effective_qty,
            trade=trade, order_id=order.get("orderNumber"))
    except Exception:  # noqa: BLE001
        pass

    return {
        "placed": True, "trade": trade, "position": position,
        "fillPrice": order["fillPrice"], "gates": checklist["gates"],
    }


# ─────────────────────────────────────────────────────────────────────────
# THE SHARED LIVE GATE STACK (2026-08-10)
# ─────────────────────────────────────────────────────────────────────────
# Real money used to run a DIFFERENT, much shorter list of checks than paper.
# `place_entry` (paper) enforced ~20 learned rules; `place_live` enforced the
# broker-facing ones plus, from today, three windows. Everything the desk had
# LEARNED — don't chase a whipsaw, don't re-buy a falling knife, don't stack one
# directional bet — applied only to the practice book.
#
# Two rules govern what may be added here:
#
#   1. A gate may only appear if it can answer about the LIVE book. Anything
#      reading trade history takes `book="live"` and goes through `book_scope`.
#      A paper-scoped gate on real money is WORSE than no gate: on 10-Aug all
#      seven returned PASS ("NIFTY no stop-out today") while the live book had
#      stopped out of NIFTY twice that morning.
#   2. Gates whose live equivalent already exists elsewhere are DELIBERATELY
#      excluded, because two caps with two counters is a new kind of drift:
#        • _check_trade_risk       — place_live already risk-sizes off real funds
#        • _check_max_trades_per_day — trader.py owns maxOrdersPerDay
#        • _check_edge_profile / _check_payoff_ratio / _check_shadow_only
#              — these are PAPER_RELAX_GATES-tunable and paper-corpus-shaped;
#                wiring them would let a paper experiment loosen real money,
#                the exact trap recorded in the paper-vs-live memory.
#
# Every gate FAILS OPEN. A settings read or a DB hiccup must never wedge a live
# order — but it logs at WARNING (not debug), because a silently skipped gate on
# real money is precisely how this class of bug stayed invisible for months.

async def run_live_gates(uid: str, candidate: dict[str, Any],
                         operator_approved: bool = False) -> dict[str, Any]:
    """Every learned entry rule that can speak for the LIVE book.

    `operator_approved` is True when a human pressed Buy (admin/manual) or
    approved on the phone. The 2026-09-21 advisory gates below judge the
    ENGINE's picks, so they step aside for those — the same contract the manual
    Buy already has for the LLM judge and conviction threshold.

    Returns {"ok": True} or {"ok": False, "reason": ..., "gate": ...}.
    """
    kind = _segment_kind(candidate)
    opt_sym = candidate.get("optionSymbol") or candidate.get("symbol") or ""

    # SEGMENT ON/OFF comes first. trader.py checks this for the paths it owns,
    # but orchestration/executor.py calls place_live directly and never did —
    # so a segment the operator switched OFF for real money could still be
    # entered through that path. Checked HERE so it covers every caller.
    try:
        from app.live_sleeve import settings as _lset
        _ls = await _lset.get(uid) or {}
        _flag = {"index": "enableIndexOptions", "stock": "enableStockOptions",
                 "mcx": "enableMcx"}.get(kind)
        if _flag and _ls.get(_flag) is not None and not bool(_ls.get(_flag)):
            return {"ok": False, "gate": "segment_disabled",
                    "reason": f"{kind} is switched OFF for real money"}
    except Exception as e:  # noqa: BLE001
        log.warning("live_gate_failed_open", gate="segment_disabled", uid=uid,
                    err=str(e)[:120])

    # ── 2026-09-21 PAPER CHANGES, APPLIED TO REAL MONEY (bounce-news) ─────────
    # Operator directive: "implement the same in real trade too". Evidence and
    # reasoning live with the paper copies in place_entry (0d-bis / 0d-ter).
    # Inlined here rather than added to shared helpers, and each has its OWN live
    # switch — a knob shared with paper is how relaxing paper silently relaxes
    # real money. Stock entries usually arrive via the mirror, where paper has
    # already applied these; this copy covers every other route to place_live.
    _gen_l = str(candidate.get("generator") or "").lower()
    if _gen_l == "bounce-news" and not operator_approved:
        # News must name the stock. Fails OPEN when the candidate carries no news
        # text at all: that is a data-path gap, and refusing every real entry on
        # it would silently switch bounce-news off for real money.
        if os.getenv("ITB_LIVE_REQUIRE_SPECIFIC_NEWS", "1") == "1":
            try:
                from app.services import news_specificity as _ns_l
                _texts = _ns_l.candidate_texts(candidate)
                _sym_l = candidate.get("symbol") or opt_sym
                if not _texts:
                    log.warning("live_news_gate_no_text_failed_open", uid=uid,
                                symbol=_sym_l)
                elif not _ns_l.names_underlying(_sym_l, _texts):
                    return {"ok": False, "gate": "news_not_specific",
                            "reason": f"no news driver names {_ns_l.underlying_of(_sym_l)} "
                                      "— market-wide headlines only"}
            except Exception as e:  # noqa: BLE001
                log.warning("live_gate_failed_open", gate="news_not_specific",
                            uid=uid, err=str(e)[:120])
        # No trend-chasing CE: bounce-news CE in a confirmed TRENDING_UP market.
        if ((candidate.get("side") or "").upper() == "CE"
                and os.getenv("ITB_LIVE_ALLOW_TREND_CHASE_CE") != "1"):
            try:
                from app.services import regime as _trend_rg_l
                if ((await _trend_rg_l.classify()).get("regime") or "").upper() == "TRENDING_UP":
                    return {"ok": False, "gate": "trend_chase_ce",
                            "reason": "bounce-news CE in a confirmed TRENDING_UP market"}
            except Exception as e:  # noqa: BLE001
                log.warning("live_gate_failed_open", gate="trend_chase_ce",
                            uid=uid, err=str(e)[:120])

    checks: list[tuple[str, Any]] = [
        # ── windows / price floors (no book read) ──
        ("index_window",       (lambda: _index_window_check(uid)) if kind == "index" else None),
        ("conviction_window",  lambda: _conviction_window_check(uid, kind, candidate)),
        ("midday_blackout",    lambda: _check_midday_blackout()),
        ("mcx_options_only",   lambda: _check_mcx_options_only(candidate)),
        # ── setup quality (candidate-only) ──
        ("dont_fight_index",   lambda: _check_dont_fight_index(candidate)),
        ("already_moved",      lambda: _check_already_moved(candidate)),
        ("confirmation_candle", lambda: _check_confirmation_candle(candidate)),
        # Skipped for bounce-news on real money (2026-09-21, operator directive to
        # mirror the paper change). The weakest-evidence live change of the set:
        # it LOOSENS entries, the case is mechanism (the gate refuses the bounce
        # setup itself) more than numbers, and the gate barely fires on clean
        # dates. ITB_LIVE_RS_GATE_BOUNCE_NEWS=1 restores it for real money.
        ("relative_strength",  (lambda: _check_relative_strength(candidate))
                               if (_gen_l != "bounce-news"
                                   or os.getenv("ITB_LIVE_RS_GATE_BOUNCE_NEWS") == "1")
                               else None),
        ("liquidity",          lambda: _liquidity_check(candidate)),
        # ── history-aware: MUST be live-scoped ──
        ("recent_stopout",     lambda: _check_recent_stopout(uid, candidate, book="live")),
        ("max_per_underlying", lambda: _check_max_per_underlying(uid, candidate, book="live")),
        ("same_symbol_cooldown", lambda: _check_same_symbol_cooldown(uid, opt_sym, book="live")),
        ("consec_sl_cooldown", lambda: _check_consec_sl_cooldown(uid, opt_sym, book="live")),
        ("side_sl_streak",     lambda: _check_side_sl_streak(uid, candidate, book="live")),
        ("directional_cap",    lambda: _check_directional_cap(uid, candidate, book="live")),
        ("net_delta_budget",   lambda: _check_net_delta_budget(uid, candidate, book="live")),
    ]

    for name, fn in checks:
        if fn is None:
            continue
        try:
            res = fn()
            if hasattr(res, "__await__"):
                res = await res
            if res and not res.get("ok"):
                return {"ok": False, "gate": name,
                        "reason": res.get("reason") or name}
        except Exception as e:  # noqa: BLE001 — FAIL OPEN, but say so loudly.
            log.warning("live_gate_failed_open", gate=name, uid=uid,
                        symbol=opt_sym, err=str(e)[:140])

    # The premium floor is sync and returns the same shape.
    try:
        pf = _premium_floor_check(kind, candidate)
        if not pf["ok"]:
            return {"ok": False, "gate": "premium_floor", "reason": pf["reason"]}
    except Exception as e:  # noqa: BLE001
        log.warning("live_gate_failed_open", gate="premium_floor", uid=uid,
                    err=str(e)[:120])

    return {"ok": True}
