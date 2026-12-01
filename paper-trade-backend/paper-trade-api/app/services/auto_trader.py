"""
Auto-trader — fires `place_entry()` on every qualifying signal, every tick.

Always on. There is no toggle. During the IST entry window the scheduler
calls `auto_tick()` every 30s for each authenticated, onboarded user;
we read the freshest signals, filter to those that:

  • are not stale
  • have convictionPct ≥ profile.successThreshold (default 75)
  • haven't been flagged by halts
  • don't duplicate an already-open position (same option symbol)

…and fire `place_entry()` on the highest-conviction match. One entry
per tick per user — the concurrent-position cap, IST entry window and
buying-power gate inside `place_entry()` are the natural rate limits.

Per-uid asyncio Lock prevents two ticks racing for the same uid (matches
the Node `runAgenticAuto` mutex contract — non-negotiable per
feedback_concurrent_cap_and_agent_mutex.md).
"""

from __future__ import annotations

import asyncio as _aio
import asyncio
import os
import time as _time
from typing import Any

import structlog

from . import entry
from . import paper_broker
from . import signals as signals_mod
from .user_context import using_uid
from app.repositories import users as users_data

log = structlog.get_logger("auto-trader")

DEFAULT_THRESHOLD = 75.0  # convictionPct floor; user profile may override

# MCX commodity momentum runs on its own conviction scale (2026-07-07). The
# scoring is driven by the % move + intraday range, and commodities move in
# smaller % terms than a leveraged option setup, so scores cluster BELOW the
# equity/FNO bar — a clean CRUDEOIL trend tops out ~60. Applying the 60 stock
# floor meant MCX signals kissed the bar (59.97) and never cleared: zero MCX
# option entries, ever. Give MCX its own lower pre-filter (mirrors how indices
# already get `indexThreshold`); the real protection is downstream — the LLM
# judge, payoff-ratio, and delta-budget gates still vet each MCX option before
# it fires. Overridable per-user (`mcxThreshold`) or via env.
DEFAULT_MCX_THRESHOLD = float(os.getenv("ITB_MCX_THRESHOLD", "50"))
# Whether the regime's conviction surcharge applies to the PAPER auto-trader.
# Off by default: paper measures, it does not need to be selective. See the
# note at the _regime_delta read below.
REGIME_DELTA_ON_PAPER = os.getenv("ITB_REGIME_DELTA_ON_PAPER", "0") == "1"

# Momentum → credit-spread conversion (2026-07-02). The momentum brain's
# INDEX reads stop buying options and start selling direction-matched
# defined-risk spreads instead: same signal, same gates upstream, but the
# position profits on "right OR flat" instead of only "right AND fast".
# 14 gap-up CEs on 2026-07-02 rode +₹27k to −₹45k realized; the equivalent
# bull-put book would have ended green.
MOMENTUM_AS_SPREADS = os.getenv("ITB_MOMENTUM_AS_SPREADS", "1") == "1"

# A tick must never outlive its own interval. The scheduler fires every 30s; a
# generous multiple of that bounds a hung broker call without cutting short a
# legitimately slow pass.
TICK_TIMEOUT_S = float(os.getenv("ITB_AUTO_TICK_TIMEOUT_S", "90"))

# PAPER ignores a `skip` verdict from the LLM judge (2026-09-23, operator:
# "remove the blocker from paper trade"). The judge was the last gate standing
# between 50-59% stock candidates and a paper fill — NAUKRI 59% "weak conviction
# and premium rich against a mixed regime", BAJAJ-AUTO 51% "mixed regime and thin
# conviction on a counter-trend trade". Paper is the MEASUREMENT book, and a
# qualitative veto that is never overridden can never be scored: taking the trade
# is how we find out whether the judge's skips were right.
#
# THE JUDGE STILL RUNS and its verdict is still recorded (decision `skipped`,
# reason_code `llm_judge`) — so the counterfactual stays queryable and this can
# be evaluated later. Only the paper `continue` is lifted.
#
# REAL MONEY IS DELIBERATELY NOT AFFECTED. This gate sits UPSTREAM of the fork:
# paper fills at place_entry, then the live sleeve MIRRORS that fill. So simply
# dropping the `continue` would push judge-vetoed trades into the mirror and onto
# real money — the split-gate hazard this codebase keeps rediscovering (a paper
# relaxation silently relaxing live). To prevent it, a vetoed candidate is tagged
# `_judge_vetoed` and BOTH mirror sites (single leg + spread) skip it, so the
# trade exists on paper only. Live therefore still honours every judge skip.
PAPER_IGNORE_JUDGE = os.getenv("ITB_PAPER_IGNORE_JUDGE", "0") == "1"

# ── PAPER-ONLY EVIDENCE GATES (2026-09-30) — see the gate block in the tick ──
#
# CONTROL ACCOUNT. The three paper books run identical generators on identical
# signals, so one book that SKIPS the new gates is a true counterfactual with
# the real exit machinery — something the shadow resolver cannot give (it
# scores direction on 10-minute samples with no trail/ladder/breakeven). Any
# uid listed here still gets every pre-existing gate; only the gates in that
# block are bypassed. Compare booked P&L across books to judge each gate.
PAPER_GATE_EXEMPT_UIDS = {u.strip() for u in
                          os.getenv("ITB_PAPER_GATE_EXEMPT_UIDS", "").split(",") if u.strip()}
# Loose arm of the bounce-news A/B (2026-11-17) — see entry.PAPER_LOOSE_UIDS.
# Its fills are taken with gates that real money still enforces, so NOTHING from
# these accounts is mirrored to the live sleeve (same rule as _judge_vetoed).
PAPER_LOOSE_UIDS = frozenset(u.strip() for u in
                             os.getenv("ITB_PAPER_LOOSE_UIDS", "").split(",") if u.strip())

# Refuse a bounce-news CE when NIFTY's day change is at or above this percent.
# Evidence, 30d to 2026-09-30, bounce-news CE by nifty_chg_pct_at_entry:
#   NIFTY < -0.5%   n=89    49.4% win    -10,723
#   -0.5 .. 0       n=225   44.4%        -78,781
#    0 .. +0.5      n=215   29.3%       -212,611   <- 70% of all CE loss
# A CE bought into a flat or rising index is not a bounce; it is a momentum
# chase wearing the bounce label, and mean-reversion needs a dislocation to
# revert from. Empty string disables the gate entirely.
_ce_env = os.getenv("ITB_PAPER_CE_NEEDS_NIFTY_BELOW_PCT", "0")
CE_NEEDS_NIFTY_BELOW_PCT: float | None = (float(_ce_env) if _ce_env.strip() != "" else None)

# IST hours in which bounce-news takes NO new paper entries. Evidence, 30d:
#   09h 49.1% win  -49,889      12h 40.0%  -107,089
#   10h 42.2%      -64,205      13h 38.5%   -79,340
#   11h 46.7%      -91,704      14h 53.3%   +12,992
# 12h-13h is -186k on 361 trades. Real money is already windowed to
# 09:20-10:15; paper was wide open. Empty string disables.
PAPER_NO_ENTRY_HOURS = {int(h) for h in
                        os.getenv("ITB_PAPER_NO_ENTRY_HOURS", "12,13").split(",")
                        if h.strip().isdigit()}

# Regimes in which bounce-news takes NO new paper entries. Evidence, 30d,
# booked exits joined to the shadow book's regime label:
#   MIXED          n=433   48.3% win   avg   -319
#   RANGE          n=215   45.6%       avg   -342
#   TRENDING_DOWN  n=67    34.3%       avg   -563
#   TRENDING_UP    n=31    16.1%       avg -1,620   <- 5x MIXED's loss per trade
# Bounce is mean-reversion; the strategy's own premise says it is a RANGE
# strategy, and the two trending buckets are the two that lose. UNKNOWN (34.7%,
# n=147) is deliberately NOT listed — that is a classifier failure, and gating
# on it would refuse trades because the regime code broke. Empty disables.
PAPER_REGIME_REFUSE = {r.strip().upper() for r in
                       os.getenv("ITB_PAPER_REGIME_REFUSE", "TRENDING_UP,TRENDING_DOWN").split(",")
                       if r.strip()}

# A SEPARATE, higher conviction floor for bounce-news CE — DEFAULT OFF.
# Evidence, 30d: CE 39.0% win / -304k vs PE 49.9% / -75k; PE also peaks higher
# (+7.31% vs +6.02%) and stops out less (44% vs 52%). But the CE conviction
# bands are NOT monotonic (50-55 38.9%, 55-60 43.0%, 60+ 26.1%), so no floor
# the data supports exists yet — raising it would cut the 55-60 band that does
# best along with the 50-55 band that does worst. `ce_on_flat_index` already
# removes most of the CE deficit by CONTEXT rather than by score; enable this
# only if CE still trails PE once that gate has run a few weeks. "" disables.
_ce_conv_env = os.getenv("ITB_PAPER_CE_MIN_CONVICTION", "")
CE_MIN_CONVICTION: float | None = (float(_ce_conv_env) if _ce_conv_env.strip() != "" else None)

_locks: dict[str, asyncio.Lock] = {}
# uid -> monotonic timestamp when the lock was taken, for stuck-lock detection.
_lock_held_since: dict[str, float] = {}


def _lock_for(uid: str) -> asyncio.Lock:
    lock = _locks.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        _locks[uid] = lock
    return lock


async def auto_tick(uid: str) -> dict[str, Any]:
    """One auto-trade pass for `uid`. Returns a structured result so the
    scheduler can log/aggregate without crashing on individual failures."""
    # Product gate (2026-07-03): no active subscription → no trading.
    # Open-position management (monitor, stops, locks) is NOT gated —
    # a lapsed card must never orphan risk. Read-only dashboard remains.
    from . import entitlements
    if not await entitlements.can_trade(uid):
        return {"skipped": True, "reason": "subscription inactive"}
    lock = _lock_for(uid)
    if lock.locked():
        # Held-lock diagnostics (2026-08-05). This branch used to return silently,
        # which made a WEDGED tick indistinguishable from a healthy busy one.
        held = _lock_held_since.get(uid)
        if held is not None:
            stuck_s = _time.monotonic() - held
            if stuck_s > TICK_TIMEOUT_S * 1.5:
                log.error("auto_tick_lock_stuck", uid=uid, held_for_s=round(stuck_s),
                          msg="a previous tick has held this uid's lock far longer "
                              "than the timeout — entries are silently not firing")
        return {"skipped": True, "reason": "another tick is in flight"}
    async with lock:
        _lock_held_since[uid] = _time.monotonic()
        try:
            # HARD TIMEOUT (2026-08-05). Without one, a single hung await inside
            # the tick — a Samco call that never returns, which is exactly what a
            # broker-side outage produces — holds this per-uid lock FOREVER. Every
            # later tick then hits the `lock.locked()` branch above and returns
            # "another tick is in flight" with no error, no attempt, and no
            # APScheduler warning, because the JOB itself completes fine. The book
            # simply stops trading and everything looks healthy.
            #
            # Observed live: auto_fire_attempt stopped at 10:39 IST and produced
            # nothing for 90 minutes while DLF sat at 95 conviction; one manual
            # auto_tick in a fresh process (fresh lock) fired instantly.
            #
            # A tick is worth at most one interval; beyond that its signals are
            # stale anyway, so abandoning it costs nothing and releasing the lock
            # restores trading on the very next tick.
            with using_uid(uid):
                return await _aio.wait_for(_auto_tick_inner(uid),
                                           timeout=TICK_TIMEOUT_S)
        except _aio.TimeoutError:
            log.error("auto_tick_timeout", uid=uid, timeout_s=TICK_TIMEOUT_S,
                      msg="tick abandoned so the lock is released — the next tick "
                          "will run normally")
            return {"skipped": True, "reason": f"tick timed out after {TICK_TIMEOUT_S}s"}
        finally:
            _lock_held_since.pop(uid, None)


_INDEX_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY", "BANKEX"}

# Longest-first so BANKNIFTY wins over NIFTY and BANKEX over the shorter roots —
# a plain `startswith` scan would file BANKNIFTY25AUG2657100CE under NIFTY and
# let a real BANKNIFTY duplicate through.
_INDEX_ROOTS = tuple(sorted(_INDEX_SYMBOLS, key=len, reverse=True))


def _index_root_of(option_symbol: str) -> str | None:
    """The index underlying an option symbol belongs to, or None for stocks and
    commodities. Works off the symbol text because open positions carry only the
    contract name, not the signal's `symbol` field."""
    s = (option_symbol or "").upper()
    return next((r for r in _INDEX_ROOTS if s.startswith(r)), None)


# MCX mini/micro contracts are the SAME commodity bet at a smaller notional —
# CRUDEOILM is crude oil, NATURALGASMINI is natural gas. ScripMaster reports them
# as separate underlyings, so the concentration guard counted CRUDEOIL 3 and
# CRUDEOILM 4 as two unrelated names and let SEVEN crude positions stack on
# 2026-07-29. Longest-first, so CRUDEOILM is matched before CRUDEOIL.
_MCX_FAMILY_SUFFIXES = ("MIC", "MICRO", "MINI", "M")
_MCX_BASE_COMMODITIES = (
    "CRUDEOIL", "NATURALGAS", "SILVER", "GOLD", "COPPER", "ZINC", "LEAD",
    "NICKEL", "ALUMINIUM", "COTTON", "MENTHAOIL",
)


def _mcx_family_of(underlying: str) -> str | None:
    """Collapse an MCX underlying to its commodity family: CRUDEOILM →
    CRUDEOIL, NATURALGASMINI → NATURALGAS, SILVERMIC → SILVER. Returns None
    when the name isn't a known commodity, so equity never routes through here."""
    u = (underlying or "").upper()
    if not u:
        return None
    for base in sorted(_MCX_BASE_COMMODITIES, key=len, reverse=True):
        if u == base:
            return base
        if u.startswith(base):
            tail = u[len(base):]
            if tail in _MCX_FAMILY_SUFFIXES:
                return base
    return None


def _dedup_family_of(option_symbol: str) -> str | None:
    """The exposure family a contract belongs to, for the one-open-position rule.

    Index → its index root. MCX → its commodity family (mini/micro folded into
    the parent). Stocks → None; they stay under the per-underlying concentration
    cap in entry.place_entry rather than this stricter one-at-a-time rule.

    MCX positions are stored as opaque `<token>_MFO` symbols, so the commodity
    name has to come from ScripMaster rather than the string itself."""
    s = (option_symbol or "").upper()
    if not s:
        return None
    idx = _index_root_of(s)
    if idx:
        return idx
    if s.endswith("_MFO") or "_MFO" in s:
        try:
            from . import reversal_shadow as _rs
            und = _rs._underlying_of(s, None)
        except Exception:  # noqa: BLE001 — a ScripMaster hiccup must not wedge a tick
            return None
        return _mcx_family_of(und or "")
    return _mcx_family_of(s)


def _threshold_for(sig: dict[str, Any], stock_threshold: float,
                   index_threshold: float | None,
                   mcx_threshold: float | None = None) -> float:
    """Per-segment conviction bars. MCX commodity momentum runs on its own
    (lower) scale, so it's checked first by the signal's `segment`. Otherwise
    indices (NIFTY / BANKNIFTY / FINNIFTY / SENSEX and the BSE equivalents) get
    their own threshold when the user has set one — else the main stock
    threshold. Source-of-truth for the index list is the underlying `symbol`,
    not the option symbol."""
    if mcx_threshold is not None and (sig.get("segment") or "").upper() == "MCX":
        return float(mcx_threshold)
    if index_threshold is None:
        return stock_threshold
    underlying = (sig.get("symbol") or "").upper()
    return float(index_threshold) if underlying in _INDEX_SYMBOLS else stock_threshold


async def _auto_tick_inner(uid: str) -> dict[str, Any]:
    profile = await users_data.get_profile(uid) or {}
    threshold = float(profile.get("successThreshold") or DEFAULT_THRESHOLD)
    raw_idx_thr = profile.get("indexThreshold")
    index_threshold = float(raw_idx_thr) if raw_idx_thr is not None else None
    raw_mcx_thr = profile.get("mcxThreshold")
    mcx_threshold = float(raw_mcx_thr) if raw_mcx_thr is not None else DEFAULT_MCX_THRESHOLD
    # Per-user segment switches (2026-07-03): what this user allows the
    # auto-trader to touch. Missing key = enabled (backwards compatible).
    allow_mcx = profile.get("enableMcx", True) is not False
    allow_index = profile.get("enableIndexOptions", True) is not False
    allow_stock = profile.get("enableStockOptions", True) is not False

    # Resolve EVERY active agentic strategy — multi-asset routing means
    # FNO (equity options) and MCX (commodity futures) fire under
    # different strategy_ids. Each strategy filters the signal list by
    # its `segment` field; we attempt one fire per strategy per tick so
    # both asset classes get a fair shot every cron.
    from app.services import strategies as strat_svc
    strategies = await strat_svc.active_agentic_strategies_for(uid)
    if not strategies:
        return {"placed": False, "reason": "no active agentic strategy"}

    payload = await signals_mod.get_signals(uid)
    all_sigs = payload.get("signals") or []
    if not all_sigs:
        return {"placed": False, "reason": "no signals"}

    open_positions = await paper_broker.get_positions()
    held_option_syms = {p.get("symbol") for p in open_positions}

    # Regime-aware conviction bar (Tier 2, 2026-06-29): raise the threshold in
    # hostile regimes (VOLATILE +10, MIXED +5) so the agent is more selective
    # when the tape is unfavorable. Computed once per tick.
    try:
        from app.services import regime as _regime
        _regime_delta = float((await _regime.regime_params()).get("conviction_delta", 0))
        # THE REGIME SURCHARGE DOES NOT APPLY TO PAPER (2026-08-18).
        #
        # It raises the conviction bar in hostile regimes (VOLATILE +10,
        # MIXED +5) so the agent is more selective with money. Paper has no
        # money to be selective with — its job is to MEASURE, and a surcharge
        # that quietly turned an operator's "take trades from 45%" into an
        # effective 50% is the kind of hidden addition that makes a setting
        # look ignored. It was: today's regime is MIXED, so 45 became 50.
        #
        # Live is unaffected — the mirror still has to clear convictionWindow
        # (55 stock/index, 65 MCX), which no paper setting can lower.
        if REGIME_DELTA_ON_PAPER is False:
            _regime_delta = 0.0
        _regime_label = (await _regime.classify()).get("regime")
    except Exception:  # noqa: BLE001
        _regime_delta = 0.0
        _regime_label = None

    # Tick-level context for the paper evidence gates (2026-09-30). Fetched ONCE
    # per tick, not per candidate. NIFTY's `changePct` here is the SAME field
    # monitor.register_trade stores as nifty_chg_pct_at_entry, so the gate
    # decides on exactly the number the evidence was measured on. A missing
    # quote leaves it None and the gate fails OPEN — a feed hiccup must never
    # silently switch the book's entry policy.
    _nifty_chg: float | None = None
    try:
        from app.services import samco3 as _s3
        _nq = await _s3.get_quote("-21")
        if _nq and _nq.get("changePct") is not None:
            _nifty_chg = float(_nq["changePct"])
    except Exception:  # noqa: BLE001
        _nifty_chg = None
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    _now_hr_ist = _dt.now(_tz(_td(hours=5, minutes=30))).hour
    _gates_exempt = uid in PAPER_GATE_EXEMPT_UIDS
    if _gates_exempt:
        log.debug("paper_evidence_gates_bypassed", uid=uid, why="control account")

    # Record skip decisions for every signal we filter out. Powers the
    # BRD's "skip reasons grouped by RMS rule" view on the strategy
    # detail page (4.2.2). Best-effort — log failures are swallowed in
    # the repo layer. ``users_data`` is already imported at module top;
    # importing it locally would shadow it and break the earlier
    # ``profile = await users_data.get_profile(uid)`` line above.
    from app.repositories import strategies as strat_repo
    user_id_for_log = await users_data.ensure_user(uid)

    GLOBAL_REJECTIONS = {
        "max_concurrent_positions",
        "insufficient_margin",
        "max_trades_per_day",
    }
    # entry_window and midday_blackout are SEGMENT-scoped, not user-global:
    # FNO closes at 15:00 IST but MCX trades until 23:30. Until 2026-07-02
    # entry_window sat in GLOBAL_REJECTIONS, so every evening the first
    # stale FNO signal aborted the whole tick and Commodity Momentum never
    # got its turn — zero MCX entries after 15:00, session after session.
    # These now end only the CURRENT strategy's loop and move on.
    STRATEGY_REJECTIONS = {"entry_window", "midday_blackout"}
    per_strategy_results: list[dict[str, Any]] = []

    # Try each active agentic strategy in turn, filtering the signal
    # list by its segment. One successful fire per strategy per tick;
    # global rejections (daily cap, margin) stop ALL strategies because
    # they apply at user-level not strategy-level.
    seen_in_tick: set[str] = set()
    held = set(held_option_syms)
    abort_all = False
    abort_payload: dict[str, Any] | None = None

    for strategy in strategies:
        if strategy["status"] != "active":
            continue
        strategy_id = int(strategy["id"])
        strategy_segment = (strategy.get("segment") or "").upper()

        # User segment switch — MCX is a whole strategy, skip it outright.
        if strategy_segment == "MCX" and not allow_mcx:
            per_strategy_results.append({
                "strategyId": strategy_id, "name": strategy["name"],
                "segment": strategy_segment, "placed": False,
                "reason": "MCX disabled in user's segment settings",
            })
            continue

        # Filter signals down to ones this strategy owns. FNO strategy
        # gets equity option signals, MCX strategy gets commodity
        # futures, etc. Unknown segments match nothing.
        strategy_sigs = [
            s for s in all_sigs
            if (s.get("segment") or "FNO").upper() == strategy_segment
        ]
        if not strategy_sigs:
            per_strategy_results.append({
                "strategyId": strategy_id, "name": strategy["name"],
                "segment": strategy_segment, "placed": False,
                "reason": "no signals for this segment",
            })
            continue

        async def _log_decision(s: dict, decision: str,
                                 code: str | None = None,
                                 text: str | None = None,
                                 sid: int = strategy_id) -> None:
            try:
                await strat_repo.record_signal_decision(
                    strategy_id=sid, user_id=user_id_for_log,
                    signal_id=s.get("dbId"),
                    symbol=s.get("optionSymbol") or s.get("symbol") or "?",
                    side=s.get("side") or "?",
                    conviction_pct=s.get("convictionPct"),
                    decision=decision, reason_code=code, reason_text=text,
                )
            except Exception:
                pass

        eligible: list[dict[str, Any]] = []
        # Gate-quality counterfactuals (2026-07-02): candidates a gate
        # refused get shadow-recorded WITH the gate's name, so resolved
        # outcomes show whether each gate blocks losers or winners.
        gate_by_sym: dict[str, str] = {}
        gate_refused: list[dict[str, Any]] = []

        def _tag_gate(s: dict, gate: str) -> None:
            opt = s.get("optionSymbol")
            if opt and opt not in gate_by_sym:
                gate_by_sym[opt] = gate
                gate_refused.append(s)

        for s in strategy_sigs:
            if s.get("stale"):
                # Record WHICH reality check tripped, not just "stale" (2026-07-29).
                # `stale` is the single biggest filter on the stock book — 315 of
                # 411 skips on 2026-07-29 — but every one logged the same opaque
                # "signal marked stale", so there was no way to tell a
                # move-played-out from a max-pain pin from a PCR conflict, and no
                # way to know which rule to tune. Same failure mode as the spread
                # rejection that masked the shadow-only gate for weeks: the
                # decision was recorded, the REASON was thrown away.
                _why = "; ".join(s.get("staleReasons") or []) or "signal marked stale"
                await _log_decision(s, "skipped", "stale", _why[:500])
                # SHADOW-LOG IT (2026-09-25). This branch was the ONLY gate that
                # skipped `_tag_gate`, so `stale` never reached the shadow
                # recorder — it is absent from `shadow_trades` while
                # below_threshold, llm_judge, conviction_window, premium_floor,
                # entry_window, halted and the rest all have counterfactuals.
                # The single biggest filter on the stock book (315 of 411 skips
                # on 2026-07-29) has therefore NEVER been measured, so there was
                # no way to answer "does it earn its place" the way
                # ops/../shadow-gate-report does for every other gate.
                #
                # What that cost: on 24-Sep it refused POLICYBZR puts at -15%
                # with "PE move likely played out" and kept refusing to -33.4%,
                # 3,735 decisions, with no record of how those trades resolved.
                #
                # The move-played-out rule is split into its own gate label so it
                # is separable from the PCR / max-pain / already-open reasons that
                # share the `stale` flag — tuning one on the other's evidence is
                # exactly the mistake the 2026-07-29 note above describes.
                _tag_gate(s, "stale_move_played_out"
                          if "likely played out" in _why else "stale")
                continue
            # User segment switch — FNO splits into index vs stock options.
            if strategy_segment == "FNO":
                is_index = (s.get("symbol") or "").upper() in _INDEX_SYMBOLS
                if is_index and not allow_index:
                    await _log_decision(s, "skipped", "segment_disabled",
                                        "index options disabled in user settings")
                    continue
                if not is_index and not allow_stock:
                    await _log_decision(s, "skipped", "segment_disabled",
                                        "stock options disabled in user settings")
                    continue
            if s.get("halts"):
                await _log_decision(s, "skipped", "halted",
                                     "; ".join(s.get("halts") or [])[:200])
                _tag_gate(s, "halted")
                continue
            effective_threshold = _threshold_for(s, threshold, index_threshold, mcx_threshold) + _regime_delta
            if (s.get("convictionPct") or 0) < effective_threshold:
                await _log_decision(s, "skipped", "below_threshold",
                                     f"{s.get('convictionPct')}% < {effective_threshold}%")
                _tag_gate(s, "below_threshold")
                continue
            opt = s.get("optionSymbol") or ""
            if opt in held:
                await _log_decision(s, "skipped", "already_held",
                                     f"position open in {opt}")
                continue
            # One open position per exposure FAMILY (user 2026-07-29). The
            # `held` check above keys on the exact option symbol, so different
            # strikes of one bet each looked new: SENSEX30JUL2677500CE and
            # …77600CE both filled on the same batch, and the MCX book stacked
            # SEVEN crude positions (CRUDEOIL 7950/7900/7850 +
            # CRUDEOILM 7950/7900/7850/7800) — one commodity, one direction.
            #
            # Index collapses to its root; MCX collapses to its commodity family
            # so mini/micro count as the parent. Stocks return None and keep the
            # per-underlying concentration cap in place.entry instead — this
            # stricter one-at-a-time rule is for the names that were actually
            # stacking. Re-arms only once the open position closes.
            if opt:
                und = _dedup_family_of(opt) or (
                    (s.get("symbol") or "").upper()
                    if (s.get("symbol") or "").upper() in _INDEX_SYMBOLS else None)
                if und:
                    open_same = next(
                        (h for h in held if _dedup_family_of(h) == und), None)
                    if open_same:
                        await _log_decision(
                            s, "skipped", "underlying_already_open",
                            f"{und} already open in {open_same} — one position "
                            f"per underlying until it closes")
                        _tag_gate(s, "underlying_already_open")
                        continue

            # ── PAPER-ONLY EVIDENCE GATES (2026-09-30) ──────────────────────
            # Scoped to bounce-news: that is where the evidence came from, and
            # index-trend buys CE into a rising NIFTY BY DESIGN — a segment-wide
            # CE gate would delete that generator's whole premise.
            #
            # They sit AFTER every pre-existing gate on purpose. `_tag_gate`
            # keeps only the FIRST gate per symbol, so placing these earlier
            # would re-attribute every low-conviction CE on a flat day to them
            # and quietly rewrite the gate report the shadow analysis relies on.
            #
            # Both fail OPEN (missing context ⇒ no refusal) and both are skipped
            # for the control account so they can be judged on booked exits.
            _gen = (s.get("generator") or "").lower()
            if _gen == "bounce-news" and not _gates_exempt:
                if (CE_NEEDS_NIFTY_BELOW_PCT is not None
                        and (s.get("side") or "").upper() == "CE"
                        and _nifty_chg is not None
                        and _nifty_chg >= CE_NEEDS_NIFTY_BELOW_PCT):
                    await _log_decision(
                        s, "skipped", "ce_on_flat_index",
                        f"NIFTY {_nifty_chg:+.2f}% at entry — a CE bounce needs the "
                        f"index below {CE_NEEDS_NIFTY_BELOW_PCT:+.1f}% (flat/up CE "
                        f"won 29% over 215 trades)")
                    _tag_gate(s, "ce_on_flat_index")
                    continue
                if _now_hr_ist in PAPER_NO_ENTRY_HOURS:
                    await _log_decision(
                        s, "skipped", "midday_window",
                        f"no bounce-news entries in hour {_now_hr_ist:02d} IST "
                        f"(12h-13h: 38-40% win, -186k over 30d)")
                    _tag_gate(s, "midday_window")
                    continue
                if _regime_label and str(_regime_label).upper() in PAPER_REGIME_REFUSE:
                    await _log_decision(
                        s, "skipped", "regime_trending",
                        f"bounce-news is off in {_regime_label} — mean-reversion "
                        f"in a trend (TRENDING_UP won 16% over 31 trades)")
                    _tag_gate(s, "regime_trending")
                    continue
                if (CE_MIN_CONVICTION is not None
                        and (s.get("side") or "").upper() == "CE"
                        and (s.get("convictionPct") or 0) < CE_MIN_CONVICTION):
                    await _log_decision(
                        s, "skipped", "ce_conviction_floor",
                        f"CE {s.get('convictionPct')}% below the bounce-news CE "
                        f"floor of {CE_MIN_CONVICTION:.0f}%")
                    _tag_gate(s, "ce_conviction_floor")
                    continue

            if opt and opt in seen_in_tick:
                await _log_decision(s, "skipped", "duplicate_in_tick",
                                     f"another signal in this tick already targets {opt}")
                continue
            seen_in_tick.add(opt)
            eligible.append(s)

        if not eligible:
            per_strategy_results.append({
                "strategyId": strategy_id, "name": strategy["name"],
                "segment": strategy_segment, "placed": False,
                "reason": f"0 of {len(strategy_sigs)} signals clear threshold",
            })
            continue

        eligible.sort(key=lambda s: -(s.get("convictionPct") or 0))
        rejections: list[dict[str, Any]] = []
        fired = False
        taken_sym: str | None = None
        for target in eligible:
            candidate = {
                "symbol": target.get("symbol"),
                "side": target.get("side"),
                "optionSymbol": target.get("optionSymbol"),
                "strike": target.get("strike"),
                "expiryISO": target.get("expiryISO"),
                "lotSize": target.get("lotSize"),
                "premium": target.get("entry") or target.get("estPremium"),
                # Segment + exchange propagate so entry / broker /
                # monitor route the trade to the right venue.
                "segment": target.get("segment") or strategy_segment,
                "exchange": target.get("exchange") or _exchange_for_segment(strategy_segment),
                "instrumentType": target.get("instrumentType") or "option",
                # Attribution (fixed 2026-08-04). This dict is an explicit
                # WHITELIST, so any field not named here is silently dropped on
                # the way to place_entry — which is what made every trade land
                # with generator=NULL despite the signal carrying the tag and the
                # whole persistence chain being correct. 17 of 17 trades on
                # 04-08 were unattributed for this reason alone.
                "generator": target.get("generator"),
                "convictionPct": target.get("convictionPct"),
            }
            judgment = {"thesis": (target.get("drivers") or [{}])[0].get("title", "")}
            context = {"pcr": target.get("pcr"), "iv": target.get("iv"),
                       "vix": None, "delta": None}

            # LLM pre-trade judge (Theme 3) — the last, smartest filter: GPT
            # weighs the candidate against the playbook + edge map + regime and
            # returns take/skip/size. Skip → try the next eligible candidate.
            from app.services import judge as _judge
            verdict = await _judge.judge_trade(target, uid)
            if verdict.get("verdict") == "skip":
                await _log_decision(target, "skipped", "llm_judge", verdict.get("reason", "")[:200])
                _tag_gate(target, "llm_judge")
                if not PAPER_IGNORE_JUDGE:
                    rejections.append({"symbol": target.get("symbol"),
                                       "reason": "llm_judge: " + verdict.get("reason", "")})
                    continue
                # PAPER-ONLY override (see PAPER_IGNORE_JUDGE). Take it on paper,
                # but mark it so neither mirror sends it to real money.
                target["_judge_vetoed"] = True
                log.warning("llm_judge_overridden_on_paper",
                            uid=uid, symbol=target.get("symbol"),
                            side=target.get("side"),
                            conv=target.get("convictionPct"),
                            reason=(verdict.get("reason") or "")[:160],
                            detail=("paper takes it to measure the judge; the "
                                    "live mirror is suppressed for this row"))
            candidate["judge_size_mult"] = float(verdict.get("size_mult", 1.0))

            log.info("auto_fire_attempt", uid=uid, symbol=target.get("symbol"),
                     side=target.get("side"), conv=target.get("convictionPct"),
                     optionSymbol=target.get("optionSymbol"),
                     strategy_id=strategy_id, segment=strategy_segment)
            # Index option signals become credit spreads (defined-risk
            # premium selling in the signal's direction); everything else
            # takes the classic long-option path and its gates.
            as_spread = (MOMENTUM_AS_SPREADS
                         and strategy_segment == "FNO"
                         and (candidate.get("instrumentType") or "option") == "option"
                         and (target.get("symbol") or "").upper() in _INDEX_SYMBOLS
                         and target.get("side") in ("CE", "PE"))
            # Tracks whether the PAPER index buy-fallback actually filled, so the
            # live mirror below can follow it. Without this, `as_spread` alone
            # suppressed the mirror for every index candidate — including the
            # plain option BUYS enabled on 2026-07-29 — so paper opened index
            # positions that real money never saw (user 2026-07-30: "make sure
            # the orders will fire on both paper and real trade").
            _index_buy_placed = False
            if as_spread:
                result = await _fire_as_spread(uid, target, strategy_id)
                _spread_rejected = result.get("rejected")
                _spread_placed = bool(result.get("placed"))
                # PAPER index long-option leg (user 2026-07-29: "if there is
                # spread we can take index option calls too"). This started life
                # as a FALLBACK — it only ran when the spread was refused for
                # no_qualifying_spread / duplicate_spread. Now it runs on EVERY
                # index candidate, so a placed (or already-open) spread and a
                # directional option buy coexist on the same signal: the spread
                # earns on "right OR flat", the long call earns on "right AND
                # fast". `as_spread` stays True so neither leg is mirrored to the
                # live sleeve — real money keeps its spreads-only posture.
                #
                # Sizing is NOT doubled blindly: place_entry still runs the full
                # paper gate stack, and the correlated-index cap
                # (ITB_MAX_CORRELATED_INDEX, default 4) counts every same-side
                # index option as one slot of a single directional bet. That cap
                # is what bounds the combined exposure.
                if entry.PAPER_RELAX_GATES:
                    _fb = await entry.place_entry(candidate, judgment, context,
                                                  strategy_id=strategy_id)
                    _index_buy_placed = bool(_fb.get("placed"))
                    if _fb.get("placed"):
                        log.info("paper_index_buy", uid=uid,
                                 symbol=target.get("symbol"),
                                 alongside_spread=_spread_placed,
                                 spread_rejected=_spread_rejected,
                                 fill=_fb.get("fillPrice"))
                    else:
                        # Report the BUY's rejection, not the spread's (2026-07-29).
                        # Keeping the spread result meant the decision log and the
                        # Signals UI both showed "none clears the credit/RoR bar
                        # yet" while the real blocker was the shadow-only gate
                        # inside place_entry — the reason index never fired went
                        # unseen for weeks.
                        log.info("paper_index_buy_rejected", uid=uid,
                                 symbol=target.get("symbol"),
                                 alongside_spread=_spread_placed,
                                 spread_rejected=_spread_rejected,
                                 rejected=_fb.get("rejected"),
                                 reason=(_fb.get("reasons") or [None])[0])
                    # A placed spread is still a fill even if the buy leg is
                    # refused — don't let the buy's rejection erase it.
                    if _spread_placed:
                        result = {**result, "indexBuy": _fb}
                    else:
                        result = {**_fb, "spreadRejected": _spread_rejected}
            else:
                result = await entry.place_entry(candidate, judgment, context,
                                                 strategy_id=strategy_id)
            if result.get("placed"):
                log.info("auto_fire_filled", uid=uid, symbol=target.get("symbol"),
                         fill=result.get("fillPrice"),
                         strategy_id=strategy_id)
                # LIVE SLEEVE mirror (2026-07-08) — isolated, opt-in. When the
                # user's live sleeve is OFF (default) this is a pure no-op, so
                # paper behaves exactly as before. When ON, it places the SAME
                # disciplined trade for REAL on their account (its own caps +
                # real funds). Never raises.
                #
                # Spreads are mirrored by _fire_as_spread's own multi-leg path
                # (mirror_spread), so they're excluded here to avoid a double
                # order. But the index BUY fallback is a plain single leg and was
                # being excluded too, purely because `as_spread` was still True —
                # so from 2026-07-29 paper opened index options that real money
                # never mirrored. `_index_buy_placed` distinguishes "this fill was
                # a spread" from "this fill was an option buy on an index".
                #
                # The live segment kill switch inside place_live still governs
                # whether the order is actually sent, so this can never fire a
                # segment the user has turned off for real money.
                # `_judge_vetoed` — the judge said skip and PAPER_IGNORE_JUDGE
                # let paper take it anyway. Real money must still honour the
                # judge, so the mirror is skipped entirely for this row.
                if (((not as_spread) or _index_buy_placed) and not target.get("_judge_vetoed")
                        and uid not in PAPER_LOOSE_UIDS):
                    try:
                        from app.live_sleeve import trader as _live
                        _m = await _live.mirror(uid, target, strategy=strategy.get("name"))
                        # Surface mirror outcome next to the paper fill so a
                        # paper/live divergence is visible in one line instead of
                        # needing a cross-check against live_orders.
                        log.info("paper_fill_mirrored", uid=uid,
                                 symbol=target.get("symbol"),
                                 index_buy=_index_buy_placed,
                                 live_placed=bool(_m.get("placed")),
                                 live_reason=(_m.get("reason") or "")[:120])
                    except Exception:  # noqa: BLE001 — paper must never break
                        pass
                # Carry any ADVISORY flag into the decision row (2026-08-03) so
                # flagged vs unflagged fills can be compared later. Advisories
                # never block — this is how we find out whether they should.
                #
                # NOTE (2026-08-03): do NOT add resulting_trade_id here. The
                # column is bigint, but position["id"] is the varchar
                # position_key ("PAPER_…"), and close_position() DELETEs the
                # paper_positions row on exit — so a row id would vanish exactly
                # when P&L appears. The durable join is
                # paper_trades.trade_key, which is already 100% populated, and
                # paper_trades.nifty_chg_pct_at_entry already carries the index
                # move at entry. Nothing extra needs logging here.
                _adv = target.get("advisoryReasons") or []
                await _log_decision(target, "fired",
                                    "filled_advisory" if _adv else "filled",
                                    (f"fill @ ₹{result.get('fillPrice')}"
                                     + (f" · ADVISORY: {'; '.join(_adv)}" if _adv else "")))
                # Regime-router shadow (2026-07-20) — log this fill's trend
                # alignment so report() can prove whether with-trend beats
                # counter-trend before we ever enforce it. Best-effort.
                try:
                    from app.services import regime_router as _rr
                    _tid = str((result.get("position") or {}).get("id")
                               or (result.get("trade") or {}).get("id") or "")
                    await _rr.record(uid, _tid, target.get("symbol") or "",
                                     target.get("side") or "")
                except Exception:  # noqa: BLE001
                    pass
                per_strategy_results.append({
                    "strategyId": strategy_id, "name": strategy["name"],
                    "segment": strategy_segment, "placed": True,
                    "result": result,
                })
                # Add the filled option symbol to `held` so the next
                # strategy in this tick doesn't try to also fire it.
                held.add(target.get("optionSymbol"))
                fired = True
                taken_sym = target.get("optionSymbol")
                break

            rejected = result.get("rejected")
            _tag_gate(target, rejected or "unknown")
            log.info("auto_fire_rejected", uid=uid, symbol=target.get("symbol"),
                     rejected=rejected,
                     reason=(result.get("reasons") or [None])[0])
            await _log_decision(target, "rejected", rejected or "unknown",
                                (result.get("reasons") or [None])[0])
            rejections.append({"symbol": target.get("symbol"),
                                "rejected": rejected,
                                "reasons": result.get("reasons")})
            if rejected in STRATEGY_REJECTIONS:
                # Segment window closed for THIS strategy — its remaining
                # candidates share the same clock, so stop here, but let
                # the next strategy (different segment) take its turn.
                break
            if rejected in GLOBAL_REJECTIONS:
                # Global cap / margin failure — stop ALL strategies, not
                # just this one. The next tick re-evaluates.
                abort_all = True
                abort_payload = {
                    "placed": False, "rejected": rejected,
                    "reasons": result.get("reasons"),
                    "rejections": rejections,
                    "strategyId": strategy_id, "name": strategy["name"],
                }
                break

        # Shadow-log every evaluated candidate (taken + rejected) so the analyst
        # learns from the trades we DIDN'T take — the honest "train faster" lever.
        try:
            from app.services import shadow as _shadow
            seen_opts = {c.get("optionSymbol") for c in eligible}
            extras = [c for c in gate_refused if c.get("optionSymbol") not in seen_opts]
            await _shadow.record_batch(uid, eligible + extras, strategy_id,
                                       regime=_regime_label, taken_sym=taken_sym,
                                       gate_by_sym=gate_by_sym)
        except Exception:  # noqa: BLE001
            pass

        if abort_all:
            break

        if not fired:
            per_strategy_results.append({
                "strategyId": strategy_id, "name": strategy["name"],
                "segment": strategy_segment, "placed": False,
                "rejected": "all_eligibles_rejected",
                "rejections": rejections,
            })

    if abort_all and abort_payload is not None:
        abort_payload["perStrategy"] = per_strategy_results
        return abort_payload

    # If any strategy fired this tick, surface its result at the top
    # level for backwards-compat callers; perStrategy holds the full
    # multi-strategy breakdown.
    fired_results = [r for r in per_strategy_results if r.get("placed")]
    if fired_results:
        top = fired_results[0]["result"]
        return {**top, "perStrategy": per_strategy_results}
    return {"placed": False, "reason": "no fires across strategies",
            "perStrategy": per_strategy_results}


async def _fire_as_spread(uid: str, target: dict[str, Any],
                          strategy_id: int) -> dict[str, Any]:
    """Express an index momentum signal as a credit spread. Returns the
    same shape as entry.place_entry so the firing loop treats both paths
    identically (placed / rejected / reasons)."""
    from . import day_peak_lock, day_profit_lock, spread_broker, spread_engine, spread_signals

    win = entry._check_entry_window("FNO")
    if not win["ok"]:
        return {"placed": False, "rejected": "entry_window", "reasons": [win["reason"]]}
    # Midday blackout was calibrated on LONG OPTIONS (11% lunch-chop win rate —
    # buyers decay in range-bound chop). Credit spreads are the OPPOSITE trade:
    # premium SELLERS profit from that same theta decay + range-bound tape, and
    # the loss is defined/capped. So spreads are exempt by default (2026-07-08).
    # Set ITB_BLACKOUT_EXEMPT_SPREADS=0 to re-apply the blackout to spreads too.
    if os.getenv("ITB_BLACKOUT_EXEMPT_SPREADS", "1") != "1":
        midday = entry._check_midday_blackout()
        if not midday["ok"]:
            return {"placed": False, "rejected": "midday_blackout", "reasons": [midday["reason"]]}
    lock = await day_peak_lock.preferred_side_after_trip(uid)
    if not lock.get("allow"):
        return {"placed": False, "rejected": "day_peak_lock",
                "reasons": [lock.get("reason") or "day-peak lock tripped"]}
    # Same switch as the option-entry lock (entry.py 0.7): the day-profit lock
    # was removed from PAPER entries on 2026-07-24 by user directive, but this
    # spread path kept checking it unconditionally — on 19-Nov a lock tripped by
    # stale-chain spread P&L refused AB10003/AB10001 spreads all afternoon.
    if (os.getenv("ITB_PAPER_DAY_PROFIT_LOCK", "").strip().lower() in ("1", "true", "yes", "on")
            and await day_profit_lock.is_locked(uid)):
        return {"placed": False, "rejected": "day_profit_lock",
                "reasons": ["daily profit target already banked"]}
    from . import day_loss_lock
    if await day_loss_lock.is_locked(uid):
        return {"placed": False, "rejected": "day_loss_lock",
                "reasons": ["daily max loss hit — no new entries today"]}
    event = await spread_engine.high_impact_event_today()
    if event:
        return {"placed": False, "rejected": "event_day",
                "reasons": [f"high-impact event today ({event}) — premium "
                            f"selling skips event gaps"]}

    underlying = (target.get("symbol") or "").upper()
    side = target.get("side")
    want_type = "bull_put" if side == "CE" else "bear_call"
    open_spreads = await spread_broker.list_open_spreads(uid)
    cap = await spread_engine.max_open_spreads()
    if len(open_spreads) >= cap:
        return {"placed": False, "rejected": "max_open_spreads",
                "reasons": [f"{len(open_spreads)} open spreads ≥ cap {cap}"]}
    if any((s.get("underlying") or "").upper() == underlying
           and s.get("type") == want_type for s in open_spreads):
        return {"placed": False, "rejected": "duplicate_spread",
                "reasons": [f"already short a {want_type} on {underlying}"]}

    sp = await spread_signals.spread_for_direction(underlying, side)
    if not sp:
        return {"placed": False, "rejected": "no_qualifying_spread",
                "reasons": [f"no {want_type} on {underlying} clears the "
                            f"credit/RoR bars right now"]}
    lots = await spread_engine.sleeve_lots(uid)
    res = await spread_broker.open_spread(uid, sp, lots=lots, strategy_id=strategy_id)
    if not res.get("ok"):
        return {"placed": False, "rejected": "spread_margin",
                "reasons": [res.get("reason") or "spread margin refused"]}
    log.info("momentum_spread_opened", uid=uid, underlying=underlying,
             signal_side=side, type=sp["type"], credit=sp["credit"],
             lots=lots, key=res.get("spread_key"))
    # LIVE SLEEVE spread mirror (2026-07-08) — isolated, opt-in. No-op when the
    # sleeve is OFF (paper unchanged); when ON, places this SAME spread for real
    # multi-leg on the user's account (its own caps + real funds). Never raises.
    #
    # `_judge_vetoed` (2026-09-23) — same rule as the single-leg mirror: when
    # PAPER_IGNORE_JUDGE let paper take a candidate the judge skipped, real money
    # still honours the judge, so this spread is paper-only.
    if target.get("_judge_vetoed") or uid in PAPER_LOOSE_UIDS:
        log.info("live_spread_mirror_skipped_judge_veto", uid=uid,
                 underlying=underlying, type=sp["type"],
                 loose_arm=uid in PAPER_LOOSE_UIDS)
    else:
        try:
            from app.live_sleeve import trader as _live
            await _live.mirror_spread(uid, sp, lots, strategy=f"spread:{sp['type']}")
        except Exception:  # noqa: BLE001 — paper must never break
            pass
    return {"placed": True, "spread": True, "spreadKey": res.get("spread_key"),
            "fillPrice": sp["credit"], "type": sp["type"], "lots": lots,
            "maxLoss": res.get("max_loss"), "maxProfit": res.get("max_profit")}


def _exchange_for_segment(segment: str) -> str:
    s = (segment or "").upper()
    if s == "MCX":
        return "MCX"
    if s == "CDS":
        return "CDS"
    return "NFO"
