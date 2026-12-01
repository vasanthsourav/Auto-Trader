"""
APScheduler wiring — replaces the Node node-cron jobs in `src/core/cron.js`.

Phase-1 jobs (most critical first):
  09:14 IST  pre_market_scan          — refresh F&O universe
  09:15 IST  generate_signals_all     — first signal batch of the day
  09:15-15:00 IST every 5 min         — refresh signals
  09:15-15:25 IST every 1 min         — auto-trader tick (LLM-guarded)
  every 5 min                         — refresh macro snapshot
  15:10 IST                            — EOD squareoff
  every 30 s                          — autosave canary (heartbeat)

Full 12-job set + agent runner lands incrementally.
"""

from __future__ import annotations

import asyncio   # NOT optional: _job_live_exit_monitor gathers per-account
                # exit ticks and this module had no module-level import, so
                # that one line raised NameError EVERY SECOND and the entire
                # real-money stop loop was dead. See test_scheduler_jobs_run.
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any

# Module-level IST — cron_analyst_review used `datetime.now(IST)` with IST never
# defined (NameError, caught by its try/except → the daily analyst review silently
# failed every run). Defined here to match app/repositories/corpus.py (2026-07-21).
IST = ZoneInfo("Asia/Kolkata")

# Scan the FULL F&O universe on every 5-minute pass instead of splitting it into
# a 5-min tier-1 (52 liquid names) and a 15-min tier-2 (163 tail names).
# Operator directive 2026-09-25 after the POLICYBZR/IRDAI miss: a tier that
# decides which stocks are allowed to be NOTICED quickly is the wrong shape for
# a news-driven book. See _job_generate_signals for the full rationale and the
# API-quota caveat. Default OFF so the code's behaviour is unchanged without it.
SCAN_ALL_SYMBOLS = os.getenv("ITB_SCAN_ALL_SYMBOLS", "0") == "1"

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import auto_trader
from . import eod
from . import macro
from . import news as news_mod
from . import samco_auth
from . import scanner
from . import signals as signals_mod
from .user_context import using_uid
from app.repositories import users as users_data

log = structlog.get_logger("scheduler")

_scheduler: AsyncIOScheduler | None = None
_canary_count = 0


# ── Job bodies ──────────────────────────────────────────────────────────

async def _ensure_session(uid: str) -> bool:
    """Bind a Samco session so the cron can fetch quotes for ``uid``.

    Paper trading needs a bound session ONLY for quotes — fills are
    simulated per-user in the DB, and quotes are account-agnostic (the
    same NIFTY price for everyone). So (2026-07-03): a user with their
    OWN broker token uses it; everyone else falls back to the shared
    SERVICE quote-session. This is what lets ANY onboarded paper user
    auto-trade without connecting a broker — BYO-broker is only for LIVE
    (gated off). Before this, the cron skipped every user but the founder
    (the only one with a stored token), so a colleague's account showed
    the dashboard but never traded."""
    from . import samco3
    sid = await samco_auth.get_token_for(uid)
    if (sid and await samco_auth.session_is_fresh(uid)
            and not samco3.recently_rejected(sid, "quote")):   # outcome, not just timestamp (2026-11-19)
        # Also bind the user's OWN trading session (jSessId) when present, so
        # real orders on THEIR account can go through the broker order API. Absent for
        # users who logged in before jSessId capture landed (re-login fixes it).
        jsid = await samco_auth.get_order_token_for(uid)
        samco3.set_session(uid, sid, jsid)
        return True
    # Own session missing or STALE (2026-11-17): read quotes through the service
    # account rather than a dead login. No order session is bound on this path.
    q = await samco_auth.quote_session_for(uid)
    if q:
        samco3.set_session(*q)        # bound under the session's OWNER (see samco_auth)
        return True
    # Shared service quote-session, even if not refreshed today. Bound under the
    # SERVICE uid (2026-11-17): Samco 401s a header uid that does not own the
    # session, so binding it under this user's uid — as this did before — never
    # worked. The paper book still belongs to `uid` via using_uid.
    svc_uid = os.getenv("ITB_SERVICE_QUOTE_UID", "AB10001")
    if svc_uid and svc_uid != uid:
        svc_sid = await samco_auth.get_token_for(svc_uid)
        if svc_sid:
            samco3.set_session(svc_uid, svc_sid)
            return True
    # RETURNING FALSE HERE STOPS A WHOLE SCAN, SILENTLY (2026-08-15).
    #
    # Every caller does `if not await _ensure_session(uid): continue`, so when
    # this returns False the user is skipped with no signal, no refusal and no
    # log line — the account simply goes quiet. That is indistinguishable from
    # "the market offered nothing", which is why MCX producing no candidates
    # after 19:19 on 14-Aug could not be diagnosed after the fact: there was
    # nothing recorded either way.
    #
    # A scan that cannot run must say so.
    log.warning("session_bind_failed_scan_skipped", uid=uid,
                service_uid=svc_uid,
                detail="no user token and no service quote-session — this "
                       "account will be skipped by every cron that needs "
                       "quotes, producing silence rather than an error")
    return False


async def _job_pre_market_scan() -> None:
    log.info("cron_pre_market_scan_start")
    try:
        await scanner.pre_market_scan()
    except Exception as e:
        log.error("cron_pre_market_scan_failed", err=str(e))


async def _job_generate_signals(tier: str = "tier1") -> None:
    """Generate signals for every authenticated user, then immediately
    auto-fire on the freshest cache. Tied together so we never wait for
    the next 30s auto tick after a fresh batch lands — matches the
    Node convention (feedback_immediate_fire_on_threshold_cross.md).

    ``tier`` is passed through to generate_signals: the 5-min cron uses
    "tier1" (top-50 liquid names — see fno_universe_seed.NSE_FNO_TIER_1)
    and a separate 15-min cron uses "tier2" (the ~164 tail). Splitting
    this way cuts the bounce-detector fan-out across the morning by ~70 %
    with no signal-quality loss on the names traders actually use.

    TIERING OVERRIDDEN (2026-09-25, operator: "make sure we are doing the news
    scan for 5 minutes for all the stocks... dont classify tier wise").
    ITB_SCAN_ALL_SYMBOLS=1 makes EVERY 5-minute pass scan the full universe, and
    the 15-minute tier-2 sibling becomes a no-op so the tail is not swept twice.

    WHY: on 2026-09-24 IRDAI's draft rules took PB Fintech down 33%. The news was
    sourced in 2 minutes and the analyst scored it -7.2 bearish/regulatory within
    seconds — but POLICYBZR sits in TIER 2, swept only at :04/:19/:34/:49, and
    the first signal appeared 19 minutes later with the stock already -15%. The
    whole insurance complex the story was about (POLICYBZR, HDFCLIFE, SBILIFE,
    ICICIGI) is tier-2. A tier that decides which stocks are allowed to be
    NOTICED quickly is the wrong shape for a news-driven book: the move is in
    whichever name the news hits, not in whichever name is liquid.

    COST: the tier split exists because the bounce detector's fan-out dominates
    Samco call volume in the 09:15-11:00 spike, and token resolution is already
    the throughput bottleneck. This trades that quota for reaction time — watch
    `rate_limiter_throttled` and the tick duration after enabling, and revert by
    unsetting the flag if the sweep starts overrunning its 5-minute interval."""
    if SCAN_ALL_SYMBOLS:
        tier = "all"
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        try:
            with using_uid(uid):
                await signals_mod.generate_signals(uid, tier=tier)
                # inject with-trend index-option signals so the chains trade on
                # trending days (when the bounce book goes quiet).
                # NOTE 2026-08-31: self-gated OFF by default now
                # (ITB_INDEX_TREND_GENERATORS) — the call stays so the empty
                # refresh CLEARS stale IDXTREND_* candidates from the cache.
                from . import trend_signals
                await trend_signals.refresh_trend_signals_for(uid)
                # The mean-reversion replacement, measured in the seat the
                # killed generator vacated (2026-08-31): SHADOW-only — records
                # confirmed index bounces to index_bounce_shadow, emits NO
                # tradable signal. Throttled + deduped inside; needs the bound
                # session this block provides. ITB_INDEX_BOUNCE_SHADOW=0 stops it.
                from . import index_bounce
                await index_bounce.record_shadow()
        except Exception as e:
            log.error("cron_generate_signals_failed", tier=tier, uid=uid, err=str(e))
            continue
        # Fire immediately on the new batch.
        try:
            await auto_trader.auto_tick(uid)
        except Exception as e:
            log.error("cron_auto_tick_after_signals_failed", tier=tier, uid=uid, err=str(e))


async def _job_gap_fade_record() -> None:
    """Record the gap-fade rule's picks for today. SHADOW ONLY — writes one
    table and places nothing. Off unless ITB_GAP_FADE_SHADOW=1.

    Needs a bound session for the quote API but is account-independent: the rule
    reads the NIFTY-50, not anyone's book, so it runs ONCE against whichever
    session is available rather than per account."""
    from . import gap_fade_shadow as _gf
    if not _gf.ENABLED:
        return
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid) or not await _ensure_session(uid):
            continue
        try:
            await _gf.record_picks()
        except Exception as e:  # noqa: BLE001 — a shadow book must never break the tick
            log.error("cron_gap_fade_record_failed", err=str(e)[:150])
        return


async def _rocket_uids() -> list[str]:
    """Onboarded accounts with a session, and the FIRST one's session left bound.

    THE SAMCO SESSION IS ONE TASK-LOCAL SLOT, NOT PER ACCOUNT (2026-11-17).
    `_ensure_session` -> `samco3.set_session` overwrites a single context var,
    and `using_uid()` does NOT switch it. Callers do `with using_uid(uids[0])`
    and expect uids[0]'s login, but the loop below leaves the LAST account
    bound. On 17-Nov that was AB10003, whose stored login had died: every
    rocket scan (104) and every CAS recorder tick (432) on a NIFTY expiry
    failed with 401 while AB10001's own session was healthy. Re-binding the
    first account makes the bound session match the uid the caller names.
    """
    out = []
    for uid in await users_data.list_users():
        if await users_data.is_onboarded(uid) and await _ensure_session(uid):
            out.append(uid)
    if out:
        await _ensure_session(out[0])
    return out


async def _job_expiry_rocket_scan() -> None:
    """Expiry-day rocket entries. PAPER ONLY; no-op unless ITB_EXPIRY_ROCKET=1
    and some contract expires today. Never raises."""
    from . import expiry_rocket as _er
    if not _er.ENABLED or not _er.contracts_expiring_today():
        return
    try:
        uids = await _rocket_uids()
        if uids:
            with using_uid(uids[0]):          # quotes need a bound session
                await _er.scan(uids)
    except Exception as e:  # noqa: BLE001
        log.error("cron_expiry_rocket_scan_failed", err=str(e)[:160])


async def _job_expiry_rocket_manage() -> None:
    """Expiry-day rocket exits: target or hard exit. Never raises."""
    from . import expiry_rocket as _er
    if not _er.ENABLED or not _er.contracts_expiring_today():
        return
    try:
        uids = await _rocket_uids()
        if uids:
            with using_uid(uids[0]):
                await _er.manage(uids)
    except Exception as e:  # noqa: BLE001
        log.error("cron_expiry_rocket_manage_failed", err=str(e)[:160])


async def _job_cas_settle_tick() -> None:
    """Closing-auction recorder + paper leg on index-expiry days. Never raises."""
    from . import cas_settlement as _cas
    if not _cas.ENABLED:
        return
    try:
        uids = await _rocket_uids()
        if uids:
            with using_uid(uids[0]):          # quotes need a bound session
                await _cas.tick(uids)
    except Exception as e:  # noqa: BLE001
        log.error("cron_cas_settle_tick_failed", err=str(e)[:160])


async def _job_entry_watch(label: str) -> None:
    """No paper entry by `label` on a day the market traded → page. Never raises."""
    from . import entry_watch as _ew
    try:
        uids = await _rocket_uids()
        if uids:
            with using_uid(uids[0]):          # the market check needs a quote
                await _ew.check_no_entries(label)
        else:
            await _ew.check_no_entries(label)
    except Exception as e:  # noqa: BLE001
        log.error("cron_entry_watch_failed", err=str(e)[:160])


async def _job_generator_silence() -> None:
    """A generator that stopped trading for SILENT_DAYS book days → page."""
    from . import entry_watch as _ew
    try:
        await _ew.check_silent()
    except Exception as e:  # noqa: BLE001
        log.error("cron_generator_silence_failed", err=str(e)[:160])


async def _job_expiry_day_report() -> None:
    """15:50 on any day an INDEX option expires: run the same-day expiry report.

    Samco's chart API drops an expired weekly's candles by the next morning, so
    the rocket would-have numbers and the near-strike archive exist only on the
    day. Until 2026-11-17 this ran from a hand-made one-shot launchd job per
    expiry — which nobody made for most expiries. Runs the study script as a
    subprocess (it owns its own DB/session setup) with this process's env, so
    the Keychain secrets are already present. Never raises."""
    from . import expiry_rocket as _er
    try:
        if not any(_er.is_index(c["underlying"]) for c in _er.contracts_expiring_today()):
            return
        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
        api = os.path.join(repo, "paper-trade-backend", "paper-trade-api")
        script = os.path.join(repo, "ops", "studies", "expiry_day_report.py")
        day = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
        env = {**os.environ, "PYTHONPATH": api}
        proc = await asyncio.create_subprocess_exec(
            os.path.join(api, ".venv", "bin", "python"), script, "--day", day,
            cwd=api, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=900)
        tail = (out or b"").decode("utf-8", "replace")[-300:]
        if proc.returncode == 0:
            log.info("expiry_day_report_written", day=day,
                     path=f"~/.greenbook/expiry-report-{day}.md")
        else:
            log.error("expiry_day_report_failed", day=day, rc=proc.returncode, tail=tail)
    except Exception as e:  # noqa: BLE001
        log.error("cron_expiry_day_report_failed", err=str(e)[:160])


async def _job_trend_orb_shadow() -> None:
    """15:25 weekdays: record what the index opening-range breakout rule would
    have done today, with the real ATM option prices. Places nothing. Never raises."""
    from . import trend_orb_shadow
    try:
        svc = os.getenv("ITB_SERVICE_QUOTE_UID", "AB10001")
        if not await _ensure_session(svc):     # bind LAST, right before the calls
            log.warning("trend_orb_shadow_no_session")
            return
        with using_uid(svc):
            await trend_orb_shadow.record_day()
    except Exception as e:  # noqa: BLE001
        log.error("cron_trend_orb_shadow_failed", err=str(e)[:160])


async def _job_promotion_scorecard() -> None:
    """Fridays 16:10: write the promotion scorecard (ops/studies/
    promotion_scorecard.py) — the stated bar for real money, per generator, in R.
    Same subprocess pattern as _job_expiry_day_report. Never raises."""
    try:
        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
        api = os.path.join(repo, "paper-trade-backend", "paper-trade-api")
        script = os.path.join(repo, "ops", "studies", "promotion_scorecard.py")
        proc = await asyncio.create_subprocess_exec(
            os.path.join(api, ".venv", "bin", "python"), script, "--days", "45",
            cwd=api, env={**os.environ, "PYTHONPATH": api},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
        text = (out or b"").decode("utf-8", "replace")
        passed = [ln.split("|")[1].strip() for ln in text.splitlines()
                  if ln.startswith("| ") and ln.rstrip().endswith("| PASS |")]
        log.info("promotion_scorecard_written", rc=proc.returncode, passed=passed)
        if passed:
            from . import ops_alert
            await ops_alert.alert("promotion_scorecard", "Green Book: generator passed the live bar",
                                  f"PASS this week: {', '.join(passed)}. Eligible for a small, "
                                  "engine-exits-only live trial — nothing switched on.")
    except Exception as e:  # noqa: BLE001
        log.error("cron_promotion_scorecard_failed", err=str(e)[:160])


async def _job_gap_fade_resolve() -> None:
    """Settle today's gap-fade picks at the close. Shadow only."""
    from . import gap_fade_shadow as _gf
    if not _gf.ENABLED:
        return
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid) or not await _ensure_session(uid):
            continue
        try:
            await _gf.resolve_day()
        except Exception as e:  # noqa: BLE001
            log.error("cron_gap_fade_resolve_failed", err=str(e)[:150])
        return


async def _job_orb_equity() -> None:
    """One ORB pass per account. Never raises: a strategy job that can throw
    takes the whole scheduler tick with it, and a silent dead job looks exactly
    like a quiet market (the failure mode the 1-second exit loop already taught
    us). Shadow-only today, so the worst case is a missing log line."""
    from . import orb_equity as _orb
    if not _orb.ENABLED:
        return
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        try:
            with using_uid(uid):
                res = await _orb.scan(uid)
            if res.get("orders"):
                log.warning("orb_pass", uid=uid, mode=res.get("mode"),
                            bias=res.get("bias"), orders=len(res["orders"]))
        except Exception as e:  # noqa: BLE001
            log.error("cron_orb_equity_failed", uid=uid, err=str(e)[:150])
            continue


async def _job_generate_signals_tier2() -> None:
    """15-min sibling of _job_generate_signals — scans the F&O tail
    (~164 names) so mid/small-cap bounce patterns still surface, just
    less often. Doesn't auto-fire on tier-2 alone; the tier-1 cron
    already fires every 5 min on the merged cache.

    NO-OP while ITB_SCAN_ALL_SYMBOLS=1: the 5-minute pass already covers the
    full universe, so running this too would sweep the tail a second time and
    double the very API cost the tier split existed to avoid."""
    if SCAN_ALL_SYMBOLS:
        log.debug("tier2_skipped_scan_all", detail="5-min pass already covers all symbols")
        return
    await _job_generate_signals(tier="tier2")


async def _job_generate_commodity_signals() -> None:
    """MCX-specific refresh — runs every 5 min during the extended
    commodity session (Mon-Fri 09:00-23:30 IST). Independent from the
    equity ``_job_generate_signals`` cron which stops at 15:00 IST,
    so commodity signals stay fresh across the full MCX day.

    Merge-safe: only the MCX slice of signals_cache is rewritten;
    equity (FNO) entries are preserved. After each refresh, kicks the
    auto-trader so Commodity Momentum can fire immediately on the new
    batch — same immediate-fire pattern as the equity cron."""
    from . import commodity_signals
    _scanned = _skipped_session = _failed = 0
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            _skipped_session += 1
            continue
        _scanned += 1
        try:
            with using_uid(uid):
                await commodity_signals.refresh_commodity_signals_for(uid)
        except Exception as e:
            _failed += 1
            log.error("cron_commodity_signals_failed", uid=uid, err=str(e))
            continue
        try:
            await auto_trader.auto_tick(uid)
        except Exception as e:
            log.error("cron_auto_tick_after_commodity_failed", uid=uid, err=str(e))

    # ONE LINE PER RUN, ALWAYS (2026-08-15). "The scan found nothing" and "the
    # scan never ran" produce identical silence otherwise, and on 14-Aug MCX
    # stopped producing candidates after 19:19 with no way to tell which had
    # happened. The MCX slice of signals_cache is counted here so the answer is
    # recorded at the moment it is true rather than reconstructed later.
    try:
        from app.database import client as _db   # local: `db` is not module-scope here
        row = await _db.query_one(
            "SELECT COUNT(*) n FROM signals_cache "
            "WHERE generated_at > DATE_SUB(NOW(), INTERVAL 10 MINUTE)", {})
        fresh = int((row or {}).get("n") or 0)
    except Exception:  # noqa: BLE001 — never let the counter break the cron
        fresh = -1
    log.info("cron_commodity_signals_done", scanned=_scanned,
             skipped_no_session=_skipped_session, failed=_failed,
             fresh_signal_caches=fresh,
             detail="scanned=0 means the scan did not run for anyone; "
                    "scanned>0 with no entries means the market offered nothing")


async def _job_auto_trader() -> None:
    """30s auto-trader sweep across every authenticated user. Always on
    during IST entry window — there is no off switch (per directive)."""
    # OBSERVABILITY (2026-08-05). Every skip below used to be a silent
    # `continue`, and auto_tick's own early-returns are silent too. The result:
    # entries stopped firing at 10:39 IST with DLF sitting at 95 conviction, and
    # NOTHING in the logs said why — no error, no attempt, no scheduler warning.
    # Diagnosing it needed a hand-run tick in a separate process.
    #
    # A sweep that decides to do nothing must SAY so. One compact line per sweep:
    # cheap at 30s cadence, and it turns "why did nothing fire?" into a grep.
    _summary: list[str] = []
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            _summary.append(f"{uid}:not_onboarded")
            continue
        if not await _ensure_session(uid):
            _summary.append(f"{uid}:no_session")
            continue
        try:
            _res = await auto_trader.auto_tick(uid) or {}
            if _res.get("placed"):
                _summary.append(f"{uid}:PLACED")
            elif _res.get("skipped"):
                _summary.append(f"{uid}:skip[{str(_res.get('reason'))[:40]}]")
            else:
                _rej = _res.get("rejections") or []
                _first = ""
                if _rej:
                    _r0 = _rej[0]
                    _first = str(_r0.get("reason") if isinstance(_r0, dict) else _r0)[:50]
                if _rej:
                    _summary.append(f"{uid}:none[{len(_rej)}rej {_first}]")
                else:
                    # THE SUMMARY WAS READING THE WRONG KEY (fixed 2026-09-02).
                    #
                    # auto_tick's multi-strategy path returns
                    #   {"placed": False, "reason": "no fires across strategies",
                    #    "perStrategy": [...]}
                    # with NO "rejections" key at all — the per-strategy reasons
                    # live inside perStrategy. So this branch printed a bare
                    # `uid:none[0rej ]` for every sweep, which reads as "nothing
                    # to say" when in fact every reason was sitting one level
                    # down, unlogged.
                    #
                    # That is exactly the failure this summary was written to
                    # prevent (see the note at the top of this function): on
                    # 02-Sep no paper trade fired all morning, no real order
                    # mirrored, and the log said `none[0rej]` 24 times without
                    # naming a single cause. Surface the per-strategy verdicts.
                    _ps = _res.get("perStrategy") or []
                    if _ps:
                        _bits = []
                        for _s in _ps[:4]:
                            _seg = str(_s.get("segment") or _s.get("name") or "?")[:10]
                            # Every shape auto_tick can append, in order. The
                            # no-fire FNO branch sets `rejected` + `rejections`
                            # at the TOP level (no "reason", no "result"), which
                            # is why this printed a bare "?" on its first run —
                            # the one segment we most needed named. The nested
                            # first rejection carries the ACTUAL cause, so it is
                            # appended: "all_eligibles_rejected" alone says only
                            # that something refused, never what.
                            _why = str(_s.get("reason") or "")
                            if not _why:
                                _rj = _s.get("rejections") or []
                                _top = str(_s.get("rejected") or "")
                                _det = ""
                                if _rj:
                                    _r0 = _rj[0]
                                    _det = str(_r0.get("reason") or _r0.get("rejected")
                                               if isinstance(_r0, dict) else _r0)
                                _why = (f"{_top}:{_det}" if _top and _det
                                        else _top or _det
                                        or str((_s.get("result") or {}).get("rejected")
                                               or (_s.get("result") or {}).get("reason")
                                               or "no reason recorded"))
                                if _rj:
                                    _why = f"{_why} (+{len(_rj)}rej)"
                            _bits.append(f"{_seg}={_why[:70]}")
                        _summary.append(f"{uid}:none[{'; '.join(_bits)}]")
                    else:
                        _summary.append(
                            f"{uid}:none[{str(_res.get('reason') or 'no reason reported')[:60]}]")
        except Exception as e:
            _summary.append(f"{uid}:ERROR")
            log.error("cron_auto_tick_failed", uid=uid, err=str(e))
        # LIVE sleeve (isolated): give it its own shot at opening a real spread
        # the live account is missing — decoupled from the paper duplicate block.
        # No-op unless the user's live sleeve is enabled. Never breaks the sweep.
        try:
            from app.live_sleeve import trader as _live
            # NOTE: exit_monitor is NOT called here any more (2026-07-30). Real
            # SL/target now runs on its own 1-SECOND job (_job_live_exit_monitor)
            # instead of riding this 30s sweep — a stop evaluated every 30s can
            # miss the whole move on a 0DTE option. Calling it from both would
            # double the feed load and risk two ticks racing the same exit.
            await _live.independent_open(uid)       # index credit spreads
            await _live.independent_mcx_open(uid)   # MCX options (single-leg)
        except Exception as e:  # noqa: BLE001
            log.error("cron_live_independent_failed", uid=uid, err=str(e)[:150])
    if _summary:
        log.info("auto_sweep", detail=" | ".join(_summary))


async def _job_record_day_truth() -> None:
    """Snapshot the BROKER's own realised P&L for today into live_day_truth.

    Our live_positions sum is derived and can drift from the account (a bad
    broker read once booked closes that never happened). Recording the broker's
    figure while the market is still fresh gives the track record a source that
    cannot be corrupted by our own bookkeeping. Additive — nothing is deleted."""
    from app.live_sleeve import book as _lbook, trader as _ltrader
    from app.services import samco3 as _s3, samco_auth as _sa
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI
    day = _dt.now(_ZI("Asia/Kolkata")).strftime("%Y-%m-%d")
    for uid in await users_data.list_users():
        try:
            if not await users_data.is_onboarded(uid):
                continue
            own = await _sa.get_token_for(uid)
            if not own:
                continue
            prev = _ltrader._bind_own(uid, own)
            try:
                pos = await _s3.positions()
            finally:
                _ltrader._restore(prev)
            val = pos.get("daysPnL")
            if val is None:
                continue
            await _lbook.record_day_truth(uid, day, float(val), source="broker")
        except Exception as e:  # noqa: BLE001
            # A 401 here means the broker session is REJECTED for portfolio
            # reads — the account's real P&L, funds and positions are all
            # unreadable, so day-truth silently stops being recorded for it.
            # That is not an info-level event, and logging it as one is why
            # AB10003 sat 401 all day on 01-Sep while holding live positions
            # (quotes kept working, so nothing else looked wrong). A session
            # rejection needs the re-login button, not a restart.
            msg = str(e)[:160]
            if "401" in msg or "Unauthorized" in msg:
                log.warning("DAY_TRUTH_SESSION_REJECTED", uid=uid, err=msg,
                            detail="broker session rejected for portfolio reads "
                                   "(401) — real-money P&L/positions unreadable "
                                   "for this account. Re-login this session.")
            else:
                log.info("cron_day_truth_failed", uid=uid, err=msg)


async def _job_backfill_fill_prices() -> None:
    """Stamp the real fill price onto today's accepted live orders.

    Samco returns no fill price at placement, so the order row is written with
    fill_price NULL and the execution-quality panel had 0 of 689 orders priced.
    The fill settles seconds later; this sweeps for it a few minutes behind so
    slippage becomes measurable. Analytics only — never touches trading."""
    from app.live_sleeve import book as _lbook
    for uid in await users_data.list_users():
        try:
            if not await users_data.is_onboarded(uid):
                continue
            await _lbook.backfill_fill_prices(uid)
        except Exception as e:  # noqa: BLE001
            log.info("cron_fill_backfill_failed", uid=uid, err=str(e)[:120])


async def _job_live_exit_monitor() -> None:
    """REAL-money SL / target / trailing — every SECOND (user 2026-07-30).

    Split out of the 30s auto-trader sweep so exits are evaluated tick-by-tick.
    Only touches users with OPEN live positions, and each pass is one batched
    arya RPC for all of them, so the cost is a single round-trip per second, not
    per position. Entries stay on the 30s cadence — it's the money already at
    risk that needs the fast loop.
    """
    # ACCOUNTS RUN CONCURRENTLY (2026-08-18). Sequentially, each account costs
    # one broker positions() round-trip of ~470ms, so three accounts could not
    # finish inside a one-second slot: APScheduler hit max_instances and SKIPPED
    # 33 ticks today. A skipped tick is a second in which no stop is evaluated
    # on real money, which is the opposite of what a 1s loop is for.
    #
    # The work is I/O-bound and per-account independent, so gathering turns
    # 3 x 470ms of waiting into ~470ms of waiting. Same number of broker calls,
    # same rate-limit footprint — just not queued behind each other.
    from app.live_sleeve import trader as _live

    async def _one(uid: str) -> None:
        try:
            if not await users_data.is_onboarded(uid):
                return
            await _live.exit_monitor(uid)
        except Exception as e:  # noqa: BLE001 — one user must never stall the loop
            log.error("cron_live_exit_monitor_failed", uid=uid, err=str(e)[:150])

    _uids = await users_data.list_users()
    await asyncio.gather(*(_one(u) for u in _uids), return_exceptions=True)


async def _job_queue_warm() -> None:
    """Keep the signal-queue cache warm so the panel can poll at 1s.

    build() prices every candidate and re-runs the gates (3.1-5.6s measured), so
    it cannot live on the request path at a 1s refresh. This recomputes it in the
    background for each active user and BOTH books; the endpoint then answers
    from memory. Runs only while a market is open — there is nothing to refresh
    at 03:00, and the broker calls are not free.
    """
    from app.live_sleeve import market_hours as _mh
    if not (_mh.is_open("NFO") or _mh.is_open("MCX")):
        return
    from app.live_sleeve import signal_queue as _sq
    for uid in await users_data.list_users():
        for book in ("paper", "live"):
            try:
                await _sq.warm_queue(uid, book)
            except Exception as e:  # noqa: BLE001 — one book must not stall the rest
                log.debug("queue_warm_skipped", uid=uid, book=book, err=str(e)[:110])


async def _job_daily_learning() -> None:
    """16:00 IST Mon-Fri — learn from the DAY and from the whole dataset.

    Placed after the equity close (15:30) and the report (15:40), before the MCX
    evening session gets busy, so the day's equity/index trades are all closed
    and diagnosable. See app/services/daily_learning.py for why an aggregate
    sweep exists at all: per-trade lessons cannot see that MCX was funding NFO.
    """
    from app.services import daily_learning
    res = await daily_learning.run()
    log.info("cron_daily_learning", ok=res.get("ok"), drained=res.get("drained"))


async def _job_eod_digest() -> None:
    """Push the end-of-day digest to each onboarded user (P&L, lessons learned
    today, orchestrator edge, tomorrow's watchlist)."""
    from app.services import digest
    for uid in await users_data.list_users():
        try:
            if await users_data.is_onboarded(uid):
                await digest.send(uid)
        except Exception as e:  # noqa: BLE001
            log.error("eod_digest_failed", uid=uid, err=str(e)[:120])


async def _job_orchestrator_shadow() -> None:
    """SHADOW-run the orchestration layer (app/orchestration) in PAPER mode: it
    evaluates the full pipeline (guardian → analyst → judge → mistake ledger)
    against live signals and LOGS what it WOULD place — but places nothing. Lets
    us validate the new multi-agent stack alongside the real engine with zero
    side effects. Off unless ITB_ORCH_SHADOW=1."""
    if os.getenv("ITB_ORCH_SHADOW", "0") != "1":
        return
    from app.orchestration import orchestrator, shadow_log
    from app.orchestration.types import Ctx, Mode
    for uid in await users_data.list_users():
        try:
            if not await users_data.is_onboarded(uid):
                continue
            res = await orchestrator.run_entry(Ctx(uid=uid, mode=Mode.PAPER), shadow=True)
            if res.get("wouldPlace"):
                await shadow_log.record(uid, res)   # persist for shadow-vs-real
                log.info("orch_shadow_tick", uid=uid, would=res.get("symbol"),
                         sizeMult=res.get("sizeMult"))
        except Exception as e:  # noqa: BLE001
            log.error("orch_shadow_failed", uid=uid, err=str(e)[:150])


async def _job_orch_learn() -> None:
    """Learner→Adapter loop: diagnose each newly CLOSED trade and INSTALL the
    lesson into the Mistake Ledger so it can't recur. Bounded batch per user to
    cap LLM cost; each trade is learned exactly once (orch_learned tracker).
    No-op unless ITB_ORCH_SHADOW=1 (part of the orchestration validation)."""
    if os.getenv("ITB_ORCH_SHADOW", "0") != "1":
        return
    from app.orchestration import orchestrator, learn_queue
    from app.orchestration.types import Ctx, Mode
    for uid in await users_data.list_users():
        try:
            trades = await learn_queue.unlearned_closed(uid, limit=5)
            if not trades:
                continue
            res = await orchestrator.run_learn(Ctx(uid=uid, mode=Mode.PAPER), trades)
            # Mark ONLY what was actually diagnosed. A trade whose diagnosis
            # failed (LLM unreachable) stays in the queue and is retried on the
            # next pass instead of being silently discarded.
            done = set(res.get("diagnosedKeys") or [])
            for t in trades:
                if str(t["tradeKey"]) in done:
                    await learn_queue.mark_learned(uid, t["tradeKey"])
            missed = len(trades) - len(done)
            log.info("orch_learn_batch", uid=uid, n=len(trades),
                     learned=len(done), retry_next_pass=missed)
            if missed:
                log.warning("orch_learn_incomplete", uid=uid, missed=missed,
                            detail="diagnosis failed — these trades stay queued")
        except Exception as e:  # noqa: BLE001
            log.error("orch_learn_failed", uid=uid, err=str(e)[:150])


async def _job_warm_spread_scan() -> None:
    """Refresh the credit-spread scan in the background so the signals panel
    never pays for it. Market-wide read, so one pass covers every user."""
    from app.live_sleeve import signal_queue as _sq
    try:
        # Bind a quote session first (2026-11-19). With the arya feed stale the
        # chain and spot quotes come from Samco, which needs one; this job never
        # bound any, so it failed ~1,500×/hour ("session not bound") off-LAN.
        svc = os.getenv("ITB_SERVICE_QUOTE_UID", "AB10001")
        if not await _ensure_session(svc):
            return
        await _sq.warm_spread_scan()
    except Exception as e:  # noqa: BLE001 — analytics warm-up, never fatal
        log.info("cron_spread_warm_failed", err=str(e)[:120])


async def _job_live_reconcile() -> None:
    """Adopt untracked REAL derivative positions (opened manually / outside the
    sleeve) into the portal so they SHOW and get managed by the exit monitor.
    Runs for any user with a live session — NOT gated on the entry kill switch,
    because a manually-opened real position must be managed regardless."""
    from app.live_sleeve import trader as _live
    for uid in await users_data.list_users():
        try:
            if not await users_data.is_onboarded(uid):
                continue
            res = await _live.reconcile(uid)
            if res.get("adopted"):
                log.warning("live_reconcile_adopted", uid=uid,
                            n=len(res["adopted"]),
                            syms=[a["sym"] for a in res["adopted"]])
        except Exception as e:  # noqa: BLE001
            log.error("live_reconcile_failed", uid=uid, err=str(e)[:120])


async def _job_live_session_keepalive() -> None:
    """Keep each live-enabled user's Samco trading session WARM and detect
    expiry early. One cheap read per user every few minutes: keeps an idle
    session alive AND alerts (Telegram/push) the instant it flips to expired, so
    live trading never dies silently mid-day."""
    from app.live_sleeve import settings as _ls, session_health
    for uid in await users_data.list_users():
        try:
            if await _ls.is_enabled(uid):
                await session_health.check(uid)
        except Exception as e:  # noqa: BLE001
            log.error("session_keepalive_failed", uid=uid, err=str(e)[:120])


async def _job_template_strategies() -> None:
    """5-min sweep over every ``active`` ``template:*`` strategy. Loads
    candles, evaluates the rule tree, and fires entries through the
    standard entry pipeline. Independent of the agentic auto-trader —
    both can run concurrently (BRD 4.2)."""
    from . import template_executor
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        try:
            results = await template_executor.run_for_user(uid)
            if results:
                log.info("cron_template_strategies_tick", uid=uid,
                         strategies=len(results),
                         fired=sum(len(r.get("fired") or []) for r in results))
        except Exception as e:
            log.error("cron_template_strategies_failed", uid=uid, err=str(e))


async def _job_chat_strategies() -> None:
    """5-min sweep over every ``active`` ``type='chat'`` strategy.
    Evaluates the entry/exit tree on the latest bars and places paper
    BUY/SELL on NSE cash market when conditions fire. Sibling of the
    template-strategy job; uses the equity broker rather than the FNO
    entry pipeline."""
    from . import chat_executor
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        try:
            results = await chat_executor.run_for_user(uid)
            if results:
                log.info("cron_chat_strategies_tick", uid=uid,
                          strategies=len(results),
                          entered=sum(len(r.get("entered") or []) for r in results),
                          exited=sum(len(r.get("exited") or []) for r in results))
        except Exception as e:  # noqa: BLE001
            log.error("cron_chat_strategies_failed", uid=uid, err=str(e))


async def _job_t1_settlement() -> None:
    """Daily T+1 settlement at 09:00 IST. Rolls every user's t1_qty
    holding rows into settled_qty so the user can sell as delivery on
    the next session (BRD 4.4.2).

    Runs Mon-Sat at 09:00 IST. Saturday catches Friday-T1 rolling over
    on Monday — Samco-broker convention. Idempotent: running twice in
    a day is a no-op."""
    from . import holdings as holdings_svc
    try:
        result = await holdings_svc.settle_t1_all_users()
        if result:
            log.info("cron_t1_settled", users=list(result.keys()),
                     rows=sum(result.values()))
    except Exception as e:
        log.error("cron_t1_settle_failed", err=str(e))


_LOG_ROTATE_MAX_MB = int(os.getenv("ITB_LOG_ROTATE_MAX_MB", "200"))
_LOG_ROTATE_KEEP_MB = 5
_LOG_FILES = ["/tmp/ptapi.log", "/tmp/frontend.log", "/tmp/aryad.log"]


async def _job_log_rotate_legacy_UNUSED() -> None:
    """DEAD (2026-08-03): this was shadowed by a second `_job_log_rotate` defined
    later in this module, so it never ran despite looking active. Renamed rather
    than deleted to keep the tail-preserving approach available. Do not register.

    Keep the supervisor-redirected logs bounded. When a log exceeds the cap,
    save its tail to <log>.1 and truncate in place. Safe with the writer's
    O_APPEND fd — writes resume at the (now 0) EOF, no sparse holes."""
    for path in _LOG_FILES:
        try:
            if not os.path.exists(path):
                continue
            size = os.path.getsize(path)
            if size < _LOG_ROTATE_MAX_MB * 1024 * 1024:
                continue
            keep = _LOG_ROTATE_KEEP_MB * 1024 * 1024
            with open(path, "rb") as f:
                if size > keep:
                    f.seek(size - keep)
                tail = f.read()
            with open(path + ".1", "wb") as b:
                b.write(tail)
            with open(path, "r+b") as f:
                f.truncate(0)
            log.info("log_rotated", path=path, was_mb=round(size / 1048576, 1))
        except Exception as e:
            log.error("log_rotate_failed", path=path, err=str(e))


async def _job_refresh_broker_tokens() -> None:
    """08:15 IST — re-mint Samco session tokens for live users (they expire
    ~08:00 IST daily). Only users who connected via API key/secret; paste-only
    users are skipped. Keeps live trading connected without a daily re-paste."""
    log.info("cron_refresh_broker_tokens")
    try:
        from app.live_execution import broker_token
        res = await broker_token.refresh_all()
        if res.get("refreshed") or res.get("failed"):
            log.info("cron_refresh_broker_tokens_done", **res)
    except Exception as e:
        log.error("cron_refresh_broker_tokens_failed", err=str(e))


async def _job_stale_squareoff() -> None:
    """Startup + pre-open safety net (2026-07-07): force-close any F&O/commodity
    position carried over from a PRIOR IST day. Recovers from a missed/late EOD
    sweep or an expired Samco token that skipped the session cron — the strict
    'no F&O position survives overnight' guarantee. See eod.squareoff_stale_positions."""
    log.info("cron_stale_squareoff")
    # Same slot, same question ("what is wrongly still open?"), different book:
    # the REAL one. Report-only — see flag_expired_live_positions.
    try:
        await eod.flag_expired_live_positions()
    except Exception as e:  # noqa: BLE001
        log.info("cron_expired_live_scan_failed", err=str(e)[:120])
    try:
        res = await eod.squareoff_stale_positions()
        if res:
            log.info("cron_stale_squareoff_closed", users=list(res.keys()))
    except Exception as e:
        log.error("cron_stale_squareoff_failed", err=str(e))
    # LIVE sleeve: OPT-IN no-overnight-F&O sweep for REAL positions (OFF by
    # default — user directive 2026-07-08: manage live positions with SL/target +
    # trailing SL/trailing target only, NOT a time-based force-close). Enable with
    # ITB_LIVE_EOD_SQUAREOFF=1 to flatten prior-day live positions at pre-open.
    if os.getenv("ITB_LIVE_EOD_SQUAREOFF", "0") == "1":
        from app.live_sleeve import trader as _live
        for uid in await users_data.list_users():
            try:
                r = await _live.squareoff_stale(uid)
                if r.get("closed"):
                    log.warning("live_stale_squareoff_closed", uid=uid, closed=r["closed"])
            except Exception as e:  # noqa: BLE001
                log.error("live_stale_squareoff_failed", uid=uid, err=str(e)[:120])


async def _job_eod_squareoff() -> None:
    log.info("cron_eod_squareoff")
    try:
        # Session-aware (2026-07-03): closes ONLY exchanges whose session
        # has ended by now — at 15:25 that's the equity/index exchanges;
        # MCX stays open until its own 23:25 sweep.
        await eod.squareoff_ended_sessions()
    except Exception as e:
        log.error("cron_eod_squareoff_failed", err=str(e))
    try:
        await _job_spread_sleeve(eod=True)  # index-option spreads close at equity EOD
    except Exception as e:
        log.error("cron_spread_eod_failed", err=str(e))
    try:
        await _job_shadow_resolve(eod=True)  # resolve remaining counterfactual shadows
    except Exception as e:
        log.error("cron_shadow_eod_failed", err=str(e))


async def _job_subscription_reminders() -> None:
    """09:05 IST — renewal reminders. No-op unless subscription
    enforcement is on (dev/founder boxes stay quiet)."""
    from . import entitlements
    try:
        await entitlements.remind_expiring()
    except Exception as e:  # noqa: BLE001
        log.error("cron_subscription_reminders_failed", err=str(e))



async def _job_index_report() -> None:
    """15:40 IST — write the day's index-strategy report to docs/.

    Runs after the 15:10 square-off so every index trade of the day is closed and
    its P&L final. Produced as a standalone HTML file for sharing; deliberately
    reports the day as it was, including losses.
    """
    import subprocess, sys as _sys, pathlib as _pl
    from datetime import datetime as _dt
    # parents[3] was the repo root until the 2026-08-11 restructure moved the
    # trading repos under green-book/, which pushed ops/ one level further out:
    #   app/services/scheduler.py -> parents[3] = paper-trade-backend  (wrong)
    #                             -> parents[4] = green-book           (right)
    # The 15:40 job has failed every session since with "No such file or
    # directory", and because it only logged index_report_failed nobody noticed.
    # Resolve by SEARCHING upward for the script instead of counting levels, so
    # the next restructure cannot break it the same way.
    _here = _pl.Path(__file__).resolve()
    script = next((p / "ops" / "index_report.py" for p in _here.parents
                   if (p / "ops" / "index_report.py").exists()), None)
    if script is None:
        log.error("index_report_missing", searched=str(_here.parents[4]))
        return
    day = _dt.now(IST).strftime("%Y-%m-%d")
    try:
        r = subprocess.run([_sys.executable, str(script), day],
                           capture_output=True, text=True, timeout=120)
        if r.returncode == 0:
            log.info("index_report_written", day=day, out=r.stdout.strip()[:160])
        else:
            log.error("index_report_failed", day=day, err=(r.stderr or "")[-300:])
    except Exception as e:  # noqa: BLE001
        log.error("index_report_failed", day=day, err=str(e)[:200])

async def _job_db_backup() -> None:
    """23:45 IST — nightly mysqldump of the trading DB. The database IS the
    validation record for the 90% goal; losing it means losing the evidence.
    Gzipped to ~/backups/itb/, 30-day rotation. (2026-07-03, user directive)"""
    import asyncio as _aio
    import glob
    from pathlib import Path
    from config.config_context import config as _cfg
    backup_dir = Path.home() / "backups" / "itb"
    backup_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    out = backup_dir / f"india_trade_brain-{day}.sql.gz"
    db_cfg = _cfg.database
    cmd = (f"mysqldump -h {db_cfg.host} -P {db_cfg.port} -u {db_cfg.user} "
           f"--password='{db_cfg.password}' --single-transaction --quick "
           f"{db_cfg.database} | gzip > '{out}'")
    try:
        proc = await _aio.create_subprocess_shell(
            cmd, stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.PIPE)
        _, err = await _aio.wait_for(proc.communicate(), timeout=300)
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 1024:
            log.info("cron_db_backup_done", file=str(out),
                     size_kb=out.stat().st_size // 1024)
        else:
            log.error("cron_db_backup_failed", rc=proc.returncode,
                      err=(err or b"").decode()[:300])
        # 30-day rotation
        backups = sorted(glob.glob(str(backup_dir / "india_trade_brain-*.sql.gz")))
        for old in backups[:-30]:
            os.remove(old)
    except Exception as e:  # noqa: BLE001
        log.error("cron_db_backup_failed", err=str(e))


async def _job_weekly_review() -> None:
    """Friday 23:50 IST — the week in one look, measured against the 90%
    goal: green-day rate per sleeve, week P&L, lessons that repeated 3+
    times (those are structural problems, not reminders), and every
    tunable that changed. Persists to weekly_reviews + pushes a summary."""
    from . import ninety, push
    from app.repositories import users as users_data
    from app.database import client as db
    import json as _json
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        try:
            user_id = await users_data.ensure_user(uid)
            board = await ninety.scoreboard(uid, days=5)
            week = await db.query_one(
                """SELECT COUNT(*) n, COALESCE(SUM(pnl > 0),0) w, COALESCE(SUM(pnl),0) p
                   FROM paper_trades WHERE user_id=:u
                     AND exit_time >= CURDATE() - INTERVAL 5 DAY""", {"u": user_id})
            sp = await db.query_one(
                """SELECT COUNT(*) n, COALESCE(SUM(pnl > 0),0) w, COALESCE(SUM(pnl),0) p
                   FROM spread_positions WHERE user_id=:u AND status='CLOSED'
                     AND exit_time >= CURDATE() - INTERVAL 5 DAY""", {"u": user_id})
            repeated = await db.query(
                """SELECT JSON_UNQUOTE(JSON_EXTRACT(l.lesson,'$.pattern')) pattern, COUNT(*) n
                   FROM analyst_lessons al,
                        JSON_TABLE(al.lessons_json, '$[*]' COLUMNS (lesson JSON PATH '$')) l
                   WHERE al.user_id=:u AND al.day >= CURDATE() - INTERVAL 7 DAY
                   GROUP BY pattern HAVING n >= 3 ORDER BY n DESC LIMIT 5""",
                {"u": user_id})
            tuned_week = await db.query(
                "SELECT param, value, updated_at FROM system_tuning "
                "WHERE updated_at >= CURDATE() - INTERVAL 7 DAY", {})
            trades_n = int(week["n"]) + int(sp["n"])
            wins_n = int(week["w"]) + int(sp["w"])
            week_pnl = float(week["p"]) + float(sp["p"])
            raw = {
                "sleeves": {k: {kk: v[kk] for kk in ("days", "greenDays", "greenRate")}
                            for k, v in board["sleeves"].items()},
                "goal": {"target": 90.0,
                         "combined": board["sleeves"]["combined"].get("greenRate")},
                "repeated_lessons": [dict(r) for r in repeated],
                "tunables_changed": [f"{t['param']}={t['value']}" for t in tuned_week],
            }
            corpus_row = await db.query_one(
                "SELECT current_corpus, starting_capital FROM corpus_accounts "
                "WHERE user_id=:u", {"u": user_id})
            corpus_v = float((corpus_row or {}).get("current_corpus") or 0)
            start_v = float((corpus_row or {}).get("starting_capital") or 1)
            await db.execute(
                """INSERT INTO weekly_reviews
                     (user_id, generated_at, trades, wins, losses, win_rate,
                      week_pnl, corpus, multiplier, milestones_achieved, raw_json)
                   VALUES (:u, NOW(), :t, :w, :l, :wr, :p, :c, :m, 0, :raw)""",
                {"u": user_id, "t": trades_n, "w": wins_n, "l": trades_n - wins_n,
                 "wr": round(wins_n / trades_n * 100, 2) if trades_n else 0,
                 "p": round(week_pnl, 2), "c": corpus_v,
                 "m": round(corpus_v / start_v, 4) if start_v else 1,
                 "raw": _json.dumps(raw, default=str)})
            combined_rate = board["sleeves"]["combined"].get("greenRate")
            with using_uid(uid):
                await push.notify({
                "event": "weekly_review",
                "title": (f"📅 Week done: {wins_n}/{trades_n} wins, ₹{week_pnl:,.0f} — "
                          f"green-day rate {combined_rate}% vs 90% goal"),
                "message": (
                    f"Sleeves: " + ", ".join(
                        f"{k} {v.get('greenRate')}%" for k, v in raw["sleeves"].items()) +
                    (f"\nRepeated lessons: " + "; ".join(
                        f"{r['pattern']} ×{r['n']}" for r in raw["repeated_lessons"])
                     if raw["repeated_lessons"] else "\nNo lesson repeated 3+ times.") +
                    (f"\nTunables changed: {', '.join(raw['tunables_changed'])}"
                     if raw["tunables_changed"] else "")),
                "priority": 1,
            })
            log.info("cron_weekly_review_done", uid=uid, trades=trades_n,
                     pnl=round(week_pnl), green_rate=combined_rate)
        except Exception as e:  # noqa: BLE001
            log.error("cron_weekly_review_failed", uid=uid, err=str(e))


async def _job_log_rotate() -> None:
    """Rotate the app log (copytruncate: the process keeps its FD, we archive and
    empty the file). Keeps 5 gzipped days.

    SIZE-DRIVEN and hourly since 2026-08-03, not once at 23:55. The nightly-only
    version had not rotated since 07-30, so the log reached 118MB / 420k lines,
    and structlog writes are SYNCHRONOUS — every one of the 130,998 verbose
    external_call lines was blocking IO on the event loop. That fed a loop:
    a missed 23:55 rotation (dropped by the old 1s misfire grace) let the file
    grow, slower writes stalled the loop further, which missed more crons.
    Checking hourly against a size cap means no single firing is load-bearing."""
    import asyncio as _aio
    import glob
    log_path = os.getenv("ITB_LOG_FILE", "/private/tmp/ptapi.log")
    _cap = int(os.getenv("ITB_LOG_MAX_MB", "64")) * 1048576
    if not os.path.exists(log_path) or os.path.getsize(log_path) < 1024:
        return
    # Hourly runs only act once the file is actually large; the 23:55 run still
    # rotates whatever is left so each day starts clean.
    _ist_h = datetime.now(ZoneInfo("Asia/Kolkata")).hour
    if os.path.getsize(log_path) < _cap and _ist_h != 23:
        return
    day = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    archive = f"{log_path}.{day}.gz"
    try:
        proc = await _aio.create_subprocess_shell(
            f"gzip -c '{log_path}' > '{archive}' && : > '{log_path}'",
            stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.PIPE)
        await _aio.wait_for(proc.communicate(), timeout=120)
        old = sorted(glob.glob(f"{log_path}.*.gz"))
        for f in old[:-5]:
            os.remove(f)
        log.info("cron_log_rotated", archive=archive)
    except Exception as e:  # noqa: BLE001
        log.error("cron_log_rotate_failed", err=str(e))


async def _job_mcx_squareoff() -> None:
    """23:25 IST — MCX session close. Uses the same session-aware sweep as
    the 15:25 job (2026-07-03): by 23:25 MCX's 23:30 session has entered
    the pre-close buffer, so MCX positions are the ones that close now.
    Equity exchanges closed hours ago and have nothing open."""
    log.info("cron_mcx_squareoff")
    try:
        await eod.squareoff_ended_sessions()
    except Exception as e:
        log.error("cron_mcx_squareoff_failed", err=str(e))
    # Final shadow resolution for the day — the evening session's
    # counterfactuals must settle before the 23:35 analyst review reads them.
    try:
        await _job_shadow_resolve(eod=True)
    except Exception as e:
        log.error("cron_mcx_shadow_eod_failed", err=str(e))


async def _job_spread_sleeve(eod: bool = False) -> None:
    """Credit-spread sleeve cycle (Tier 2 #7): mark + auto-exit open spreads,
    and opt-in auto-open. Always manages exits; only opens when ITB_SPREAD_SLEEVE=1."""
    from . import spread_engine
    from app.repositories import users as users_data
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        try:
            r = await spread_engine.tick(uid, eod=eod)
            if r.get("exited") or r.get("opened"):
                log.info("cron_spread_sleeve", uid=uid, exited=len(r.get("exited") or []),
                         opened=bool(r.get("opened")))
        except Exception as e:  # noqa: BLE001
            log.error("cron_spread_sleeve_failed", uid=uid, err=str(e))
        # MCX option-selling — SHADOW-FIRST (2026-07-13). The defined-risk shape
        # that fits the 90% goal, vs the ~28-38%-win MCX long BUYS. Logs would-sell
        # candidates to build the edge record BEFORE it ever places. Flag
        # ITB_MCX_SPREAD_SLEEVE: "shadow" (default, log-only) | "off". Graduates to
        # paper/live only through the backtest + proven-record gate (promote()).
        if not eod and os.getenv("ITB_MCX_SPREAD_SLEEVE", "shadow") != "off":
            try:
                from . import spread_signals as _ss
                cands = await _ss.scan_mcx_credit_spreads(uid)
                if cands:
                    top = cands[0]
                    log.warning("MCX_SPREAD_SHADOW_WOULD_SELL", uid=uid,
                                underlying=top.get("underlying"), type=top.get("type"),
                                credit=top.get("credit"), maxLoss=top.get("max_loss"),
                                ror=round(top.get("ror", 0), 2), ivRank=top.get("iv_rank"))
            except Exception as e:  # noqa: BLE001
                log.debug("mcx_spread_shadow_failed", uid=uid, err=str(e)[:80])


async def _job_shadow_resolve(eod: bool = False) -> None:
    """Resolve open shadow (counterfactual) trades — sample each candidate's
    option price and mark its would-be outcome (target/SL/EOD) so the analyst
    learns from the trades we DIDN'T take. The honest 'train faster' lever."""
    from . import shadow
    from app.repositories import users as users_data
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        try:
            n = await shadow.resolve_open(uid, eod=eod)
            n += await shadow.resolve_stale(uid)
            if n:
                log.info("cron_shadow_resolve", uid=uid, resolved=n, eod=eod)
        except Exception as e:  # noqa: BLE001
            log.error("cron_shadow_resolve_failed", uid=uid, err=str(e))


async def _job_analyst_review() -> None:
    """Post-session learning loop. Runs TWICE (2026-07-03): 15:35 IST after
    the equity square-off, and 23:35 IST after the MCX evening square-off —
    the 15:35-only review never saw trades exited after equity close, so
    the commodity evening session was a permanent learning blind spot.
    Both lesson and digest writes are (user, day) upserts, so the 23:35
    pass replaces the day's rows with the complete picture. For every
    onboarded user the analyst agent dissects the day's losers, attributes
    each to a mistake category, and appends lessons to its playbook so the
    strategy stops repeating them. Self-improvement, one session at a time."""
    log.info("cron_analyst_review")
    from . import analyst
    from app.repositories import users as users_data
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        try:
            # The 15:35 IST run grades a PARTIAL book (MCX evening still open) →
            # provisional; only the 23:35 full-day run is authoritative.
            _is_final = datetime.now(IST).hour >= 20
            r = await analyst.analyze_day(uid, is_final=_is_final)
            if r.get("metrics"):
                log.info("analyst_reviewed", uid=uid, grade=r.get("grade"),
                         trades=r["metrics"]["trades"], final=_is_final,
                         lessons=len(r.get("lessons") or []))
            # B5 reconciliation (2026-07-15) — the grade must match the book, or the
            # learning loop is grading fiction (it once scored a −₹3.9L day as +₹63k).
            try:
                from . import guardrails
                rc = await guardrails.reconcile_analyst(uid)
                if rc["status"] == "fail":
                    log.error("ANALYST_RECONCILE_FAIL", uid=uid, detail=rc["detail"])
            except Exception:  # noqa: BLE001
                pass
            # #Theme4 self-grading — judge whether prior approved tunings helped
            await analyst.grade_proposals(uid)
            # counterfactual learning — how much the gates' picks beat what they refused
            try:
                from . import shadow as _shadow
                sst = await _shadow.shadow_stats(30)
                if sst.get("total"):
                    log.info("analyst_shadow_stats", **sst)
            except Exception:  # noqa: BLE001
                pass
            # #10 auto-tuning — generate (pending, user-approved) param proposals
            props = await analyst.propose_tuning(uid)
            # daily learning journal — what the analyst learned + changed today
            try:
                dg = await analyst.daily_digest(uid)
                log.info("analyst_digest_written", uid=uid, trades=dg.get("trades"),
                         skipped=dg.get("skipped_count"))
            except Exception as e:  # noqa: BLE001
                log.error("analyst_digest_failed", uid=uid, err=str(e))
            if props:
                log.info("analyst_proposals_pending", uid=uid, n=len(props),
                         params=[p["param"] for p in props])
        except Exception as e:  # noqa: BLE001
            log.error("cron_analyst_review_failed", uid=uid, err=str(e))


async def _job_mis_cutoff() -> None:
    """BRD 4.5.5 — 15:15 IST MIS-only cutoff. F&O NRML continues until
    the 15:25 sweep."""
    log.info("cron_mis_cutoff")
    try:
        await eod.squareoff_mis_cutoff()
    except Exception as e:
        log.error("cron_mis_cutoff_failed", err=str(e))


async def _job_margin_call() -> None:
    """BRD 4.5.5 — soft margin-call watchdog. Alerts when free margin
    drops below the configured threshold; 30-min cool-off per user."""
    from . import margin_call as mc
    try:
        alerts = await mc.sweep_all_users()
        if alerts:
            log.info("cron_margin_call_alerts", users=list(alerts.keys()))
    except Exception as e:
        log.error("cron_margin_call_failed", err=str(e))


async def _job_drawdown_circuit() -> None:
    """BRD 4.5.3 — peak-to-trough drawdown circuit. Auto-pauses any
    active strategy whose equity-curve drawdown breaches the limit."""
    from . import drawdown_monitor as dd
    try:
        triggered = await dd.sweep_all_users()
        if triggered:
            log.info("cron_drawdown_circuit", users=list(triggered.keys()))
    except Exception as e:
        log.error("cron_drawdown_circuit_failed", err=str(e))


async def _job_corp_actions() -> None:
    """BRD 4.4.2 — daily 09:00 IST. Apply every pending corporate
    action whose ex_date has arrived. Splits, bonuses, dividends. Idempotent."""
    from . import corp_actions
    try:
        result = await corp_actions.apply_all_pending()
        applied = result.get("applied") or []
        if applied:
            log.info("cron_corp_actions_applied",
                     count=len(applied),
                     symbols=[a.get("symbol") for a in applied])
    except Exception as e:
        log.error("cron_corp_actions_failed", err=str(e))


async def _job_macro() -> None:
    try:
        await macro.refresh_macro()
    except Exception as e:
        log.warning("cron_macro_failed", err=str(e))


async def _job_canary() -> None:
    """30-second heartbeat — proves the scheduler hasn't drifted."""
    global _canary_count
    _canary_count += 1
    if _canary_count % 20 == 0:  # log every 10 minutes
        log.info("cron_canary", ticks=_canary_count)


async def _job_news_refresh() -> None:
    """Pull RSS + Samco corp announcements + LLM-rescore the top items.
    News pipeline drives ~70% of stock-side signal volume — without this
    job firing, only bounce + index-intel candidates surface."""
    log.info("cron_news_refresh_start")
    # Need a UID-scoped context so samco_auth.get_headers() can attach the
    # session token for the Samco corp-announcements call (RSS sources are
    # token-free but the corp endpoint isn't).
    uid_for_context = None
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await _ensure_session(uid):
            continue
        uid_for_context = uid
        break
    try:
        if uid_for_context:
            with using_uid(uid_for_context):
                meta = await news_mod.refresh_feed()
        else:
            meta = await news_mod.refresh_feed()
        log.info("cron_news_refresh_done", **(meta.get("meta") or {}))
    except Exception as e:
        log.error("cron_news_refresh_failed", err=str(e))


async def _job_scripmaster_refresh() -> None:
    """08:00 IST — refresh the ScripMaster contract map (no-op unless
    ITB_SCRIPMASTER_URL is configured). Keeps order resolution + lot sizes current."""
    try:
        from . import guardrails
        r = await guardrails.refresh_scripmaster()
        if r.get("ok"):
            log.info("cron_scripmaster_refreshed", bytes=r.get("bytes"))
        elif not r.get("skipped"):
            log.warning("cron_scripmaster_refresh_failed", reason=r.get("reason"))
    except Exception as e:  # noqa: BLE001
        log.error("cron_scripmaster_refresh_error", err=str(e))


async def _job_guardrail_health() -> None:
    """08:50 IST — pre-market guardrail health. Screams (log.error) on any FAIL so
    a mis-wired cap / unenforced lesson / mis-tagged MCX / analyst grading fiction
    is caught BEFORE the session, not after a loss. Kills the silent-no-op class."""
    log.info("cron_guardrail_health")
    try:
        from . import guardrails
        from app.repositories import users as users_data
        users = [u for u in await users_data.list_users()
                 if await users_data.is_onboarded(u)]
        rep = await guardrails.health_report(users[0] if users else None)
        if rep["fails"]:
            log.error("GUARDRAIL_HEALTH_FAIL", fails=rep["fails"], summary=rep["summary"],
                      checks=[c for c in rep["checks"] if c["status"] == "fail"])
        elif rep["warns"]:
            log.warning("guardrail_health_warn", warns=rep["warns"], summary=rep["summary"])
        else:
            log.info("guardrail_health_ok", summary=rep["summary"])
    except Exception as e:  # noqa: BLE001
        log.error("cron_guardrail_health_failed", err=str(e))


async def _job_perf_snapshot() -> None:
    """23:45 IST — persist each user's daily perf_daily row (durable forward-test
    record: net P&L, cum P&L, win-rate, frozen-ruleset fingerprint)."""
    log.info("cron_perf_snapshot")
    try:
        from . import performance
        from app.repositories import users as users_data
        for uid in await users_data.list_users():
            if not await users_data.is_onboarded(uid):
                continue
            r = await performance.snapshot_daily(uid)
            if r.get("ok"):
                log.info("perf_snapshot", uid=uid, net_pnl=r.get("net_pnl"),
                         cum_pnl=r.get("cum_pnl"), ruleset=r.get("ruleset_tag"))
    except Exception as e:  # noqa: BLE001
        log.error("cron_perf_snapshot_failed", err=str(e))


async def _job_reversal_shadow_report() -> None:
    """23:40 IST — after the MCX close, snapshot the reversal-signal comparison
    (which confirmation signal best separated winners from losers today) so the
    shadow data accumulates for review without manual polling. Log-only."""
    log.info("cron_reversal_shadow_report")
    try:
        from . import reversal_shadow
        from app.repositories import users as users_data
        for uid in await users_data.list_users():
            if not await users_data.is_onboarded(uid):
                continue
            rep = await reversal_shadow.report(uid)
            if rep.get("scored_trades"):
                log.info("reversal_shadow_daily", uid=uid,
                         scored=rep["scored_trades"], signals=rep["signals"])
    except Exception as e:  # noqa: BLE001
        log.error("cron_reversal_shadow_report_failed", err=str(e))


async def _job_daily_factor_scores() -> None:
    """18:00 IST Mon–Fri — Alpha Zoo daily cross-sectional factor scores.

    Post-close (EOD daily bars settled), compute the ported Alpha Zoo factors
    over the NSE equity universe and upsert per-symbol percentiles into
    ``daily_factor_scores``. SHADOW-ONLY: nothing in the entry/exit path reads
    this — it exists so the Analyst/Learner can later test whether any alpha
    adds edge before it ever touches real orders. Gated by
    ITB_ALPHA_ZOO_ENABLED (default off) so it stays dark until switched on."""
    if os.environ.get("ITB_ALPHA_ZOO_ENABLED", "").lower() not in ("1", "true", "yes"):
        return
    log.info("cron_daily_factor_scores")
    try:
        from . import factor_engine
        r = await factor_engine.compute_and_store()
        log.info("cron_daily_factor_scores_done", **{k: r.get(k) for k in
                 ("day", "symbols", "computed", "skipped", "errored", "rows")})
    except Exception as e:  # noqa: BLE001
        log.error("cron_daily_factor_scores_failed", err=str(e))


async def _job_health_agent() -> None:
    """Watchdog sweep — run the health suite for every onboarded user, persist the
    result (roadmap #2) and take SAFE self-healing action (roadmap #4). Records
    paper always, and live when a session is bound."""
    from . import health_agent
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        try:
            rep = await health_agent.record(uid, "paper")
            await health_agent.heal(uid, rep, "paper")
            if await samco_auth.get_token_for(uid):
                repl = await health_agent.record(uid, "live")
                await health_agent.heal(uid, repl, "live")
        except Exception as e:  # noqa: BLE001
            log.warning("cron_health_agent_failed", uid=uid, err=str(e)[:120])


# ── Public start/stop ──────────────────────────────────────────────────

def start() -> None:
    """Boot APScheduler. Idempotent."""
    global _scheduler
    if _scheduler is not None:
        return
    # JOB DEFAULTS (2026-08-03, permanent fix) — APScheduler's default
    # misfire_grace_time is ONE SECOND. If the event loop is busy when a job
    # comes due, the run is silently dropped and rescheduled for the next cron
    # occurrence — which for a daily job means TOMORROW.
    #
    # That is exactly how 2026-08-03 ended with five F&O positions still open at
    # 15:44. Both flatteners were skipped:
    #   _job_mis_cutoff    (15:15) missed by 14s  -> next run 2026-08-04
    #   _job_eod_squareoff (15:28) missed by 31s  -> next run 2026-08-04
    # Nothing errored. The jobs simply never ran, and the "no F&O position
    # survives overnight" guarantee failed silently.
    #
    # This is not rare: /tmp/ptapi.log holds 2,347 missed runs, with stalls up to
    # 17 minutes. A 1-second tolerance was never survivable for this event loop.
    #
    # 120s + coalesce is the floor for ordinary jobs (entry paths carry their own
    # market-window gates, so a late run is refused on its own terms rather than
    # firing out of hours). Jobs where running LATE beats not running at all —
    # the square-offs and risk sweeps — override with a much longer grace below.
    # `live_exit_monitor` deliberately keeps misfire_grace_time=1: it ticks every
    # second, and a stale tick should be dropped, not replayed.
    _scheduler = AsyncIOScheduler(
        timezone="Asia/Kolkata",
        job_defaults={
            "misfire_grace_time": 120,
            "coalesce": True,
            "max_instances": 1,
        },
    )

    # 08:15 IST Mon–Fri — re-mint Samco live-trade tokens (expire ~08:00 IST).
    _scheduler.add_job(
        _job_refresh_broker_tokens,
        CronTrigger(day_of_week="mon-fri", hour=8, minute=15),
        id="refresh_broker_tokens", replace_existing=True,
    )
    # Every 4h — trim unbounded logs (ptapi.log grew to 140MB+).
    _scheduler.add_job(
        _job_log_rotate, CronTrigger(hour="*/4"),
        id="log_rotate", replace_existing=True,
    )
    # 08:55 IST Mon–Fri — STRICT no-overnight-F&O sweep (before any session
    # opens). Recovers positions a missed/late EOD sweep left stranded.
    _scheduler.add_job(
        _job_stale_squareoff,
        CronTrigger(day_of_week="mon-fri", hour=8, minute=55),
        id="stale_squareoff_preopen", replace_existing=True,
        # Flattening beats punctuality: if the loop stalled, run LATE (2026-08-03).
        misfire_grace_time=3600, coalesce=True,
    )
    # Once, ~20s after boot — heal anything already carried over (e.g. the box
    # was down at the 23:25 MCX close, or a token had expired). Idempotent.
    _scheduler.add_job(
        _job_stale_squareoff, "date",
        run_date=datetime.now(ZoneInfo("Asia/Kolkata")) + timedelta(seconds=20),
        id="stale_squareoff_boot", replace_existing=True,
    )
    # Every 4 min — keep each live user's Samco trading session warm + alert on
    # expiry, so live trading never dies silently mid-session.
    _scheduler.add_job(
        _job_live_session_keepalive,
        IntervalTrigger(minutes=4),
        id="live_session_keepalive", replace_existing=True,
    )
    # Every 5 min — adopt manually-opened real positions into the portal so they
    # show + get managed (no more silent, untracked live trades).
    # EVERY 30s, not 5 min (2026-07-31). A trade opened outside Green Book is
    # unmanaged until it is adopted — no SL, no target, no trail — so a 5-minute
    # cadence left real money naked for up to 5 minutes. On 2026-07-31 a NIFTY
    # position sat untracked until reconcile was run by hand. 30s bounds that
    # exposure to one exit-monitor sweep. samco3.positions() is 8s-cached, so
    # this is ~4 real broker reads a minute, not 120.
    _scheduler.add_job(
        _job_live_reconcile,
        CronTrigger(day_of_week="mon-fri", hour="9-23", second="*/30"),
        id="live_reconcile", replace_existing=True,
        max_instances=1, coalesce=True,
    )
    # Keep the credit-spread scan warm OFF the request path. Cold it costs ~5s
    # (index option chains) and the "Trades in line" panel sat on "Loading…";
    # the 45s cache only helped once something had already paid that. 20s < TTL,
    # so a user never meets a cold cache.
    _scheduler.add_job(
        _job_warm_spread_scan,
        CronTrigger(day_of_week="mon-fri", hour="9-23", second="*/20"),
        id="spread_scan_warm", replace_existing=True,
        max_instances=1, coalesce=True,
    )
    # Every 3 min — SHADOW-run the orchestration layer (paper, no side effects).
    # No-op unless ITB_ORCH_SHADOW=1; kept slow to cap LLM (judge) cost.
    _scheduler.add_job(
        _job_orchestrator_shadow,
        IntervalTrigger(minutes=3),
        id="orchestrator_shadow", replace_existing=True,
    )
    # Every 20 min — Learner→Adapter: diagnose newly closed trades into the
    # Mistake Ledger. No-op unless ITB_ORCH_SHADOW=1; bounded batch (LLM cost).
    _scheduler.add_job(
        _job_orch_learn,
        IntervalTrigger(minutes=20),
        id="orch_learn", replace_existing=True,
    )

    # 09:14 IST Mon–Fri — pre-market scan
    _scheduler.add_job(
        _job_pre_market_scan,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=14),
        id="pre_market_scan", replace_existing=True,
    )
    # 09:15 IST Mon–Fri — first signal generation
    _scheduler.add_job(
        _job_generate_signals,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=15),
        id="generate_signals_open", replace_existing=True,
    )
    # Every 5 min during 09:20-15:00 IST Mon–Fri — refresh signals.
    # Jitter offset 0 (fires at :00, :05, :10, …). The four */5 crons
    # below stagger across :00 / :01 / :02 / :03 within each 5-min cycle
    # so they don't dogpile Samco at the same instant — root cause of
    # the 09:15-11:00 spike on logs.example.invalid (escalation 2026-06-01).
    _scheduler.add_job(
        _job_generate_signals,
        CronTrigger(day_of_week="mon-fri", hour="9-14", minute="*/5"),
        id="generate_signals_loop", replace_existing=True,
    )
    # Tier-2 deep scan — every 15 min, F&O tail (~164 mid/small-caps).
    # Tier-1 (top-50) is already covered by the */5 loop above; this
    # cron picks up the rest at a relaxed cadence. Together they cut
    # bounce-detector Samco calls by ~50 % vs the prior full-universe
    # */5 sweep (escalation 2026-06-01 — logs.example.invalid).
    _scheduler.add_job(
        _job_generate_signals_tier2,
        CronTrigger(day_of_week="mon-fri", hour="9-14", minute="4-59/15"),
        id="generate_signals_tier2", replace_existing=True,
    )
    # ORB EQUITY (2026-09-28) — the Rs 40k small-account strategy. Its own job
    # because it is the ONLY strategy here that trades equity intraday rather
    # than options: at a Rs 40k account one NIFTY option lot is 30% of capital,
    # so the option pipeline cannot express it (see app/services/orb_equity.py).
    # Runs :02/:07/:12/… inside 09:30-11:00 only — the setup is dead after the
    # first 90 minutes and every extra pass is pure cost. SHADOW ONLY today: it
    # logs ORB_SIGNAL lines and places nothing, gated behind ITB_ORB_ENABLED.
    _scheduler.add_job(
        _job_orb_equity,
        CronTrigger(day_of_week="mon-fri", hour="9-10", minute="2-59/5"),
        id="orb_equity", replace_existing=True,
    )
    # Gap-fade SHADOW (2026-09-29) — rank NIFTY-50 by opening gap and record
    # what the rule would have picked. Two passes a day, both no-ops unless
    # ITB_GAP_FADE_SHADOW=1.
    #
    # 09:20 for the record: late enough that every NIFTY-50 name has opened and
    # `open`/`prevClose` are populated, early enough that the entry price is
    # still the OPEN rather than a drifted mid-morning print. 15:35 to resolve,
    # after the 15:30 equity close, so the LTP it settles on is the closing
    # price rather than a last-minute quote.
    _scheduler.add_job(
        _job_gap_fade_record,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=20),
        id="gap_fade_record", replace_existing=True,
    )
    _scheduler.add_job(
        _job_gap_fade_resolve,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=35),
        id="gap_fade_resolve", replace_existing=True,
    )
    # Expiry-day rocket (2026-10-06) — paper only, see expiry_rocket.py. Both
    # jobs return immediately unless ITB_EXPIRY_ROCKET=1 AND a contract expires
    # today, so on ordinary days they cost one cached ScripMaster lookup. The
    # entry window itself (ITB_ROCKET_ENTRY_START/END, 10:00-15:30 since
    # 2026-10-07) is enforced inside scan().
    _scheduler.add_job(
        _job_expiry_rocket_scan,
        CronTrigger(day_of_week="mon-fri", hour="10-15", second="*/20"),
        id="expiry_rocket_scan", replace_existing=True,
        max_instances=1, coalesce=True, misfire_grace_time=10,
    )
    _scheduler.add_job(
        _job_expiry_rocket_manage,
        CronTrigger(day_of_week="mon-fri", hour="10-15", second="*/5"),
        id="expiry_rocket_manage", replace_existing=True,
        max_instances=1, coalesce=True, misfire_grace_time=4,
    )
    # Entry watch (2026-11-17) — page when a HEALTHY stack is not trading; see
    # entry_watch.py. bounce-news sat at zero trades for two months unnoticed.
    for _hh, _mm in ((10, 30), (13, 30)):
        _scheduler.add_job(
            _job_entry_watch, CronTrigger(day_of_week="mon-fri", hour=_hh, minute=_mm),
            args=[f"{_hh:02d}:{_mm:02d}"], id=f"entry_watch_{_hh}{_mm:02d}",
            replace_existing=True, misfire_grace_time=600,
        )
    _scheduler.add_job(
        _job_generator_silence, CronTrigger(day_of_week="mon-fri", hour=15, minute=40),
        id="generator_silence", replace_existing=True, misfire_grace_time=600,
    )
    # Same-day expiry report on every index-expiry day (2026-11-17).
    _scheduler.add_job(
        _job_expiry_day_report, CronTrigger(day_of_week="mon-fri", hour=15, minute=50),
        id="expiry_day_report", replace_existing=True, misfire_grace_time=1800,
        max_instances=1,
    )
    # Index trend (ORB) shadow record (2026-11-19) — records only, places nothing.
    _scheduler.add_job(
        _job_trend_orb_shadow, CronTrigger(day_of_week="mon-fri", hour=15, minute=25),
        id="trend_orb_shadow", replace_existing=True, misfire_grace_time=3600,
        max_instances=1,
    )
    # Weekly promotion scorecard (2026-11-17) — gap 7, the stated bar for live.
    _scheduler.add_job(
        _job_promotion_scorecard, CronTrigger(day_of_week="fri", hour=16, minute=10),
        id="promotion_scorecard", replace_existing=True, misfire_grace_time=3600,
        max_instances=1,
    )
    # Closing-auction settlement (2026-10-07) — recorder + paper leg, see
    # cas_settlement.py. 15:00-15:45 every 5 s: records the auction, enters
    # until 15:30, settles from 15:40. No-op unless ITB_CAS_SETTLE=1 and an
    # INDEX option expires today.
    _scheduler.add_job(
        _job_cas_settle_tick,
        CronTrigger(day_of_week="mon-fri", hour=15, minute="0-45", second="*/5"),
        id="cas_settle_tick", replace_existing=True,
        max_instances=1, coalesce=True, misfire_grace_time=4,
    )
    # MCX commodity signals refresh — jitter offset +1 (:01, :06, :11, …).
    # Independent from the equity cron so it survives NSE close (15:30)
    # and keeps Commodity Momentum trading till the MCX close (23:30).
    # Uses a merge that preserves the equity slice of the cache, so we
    # don't blow away frozen FNO signals in the evening.
    _scheduler.add_job(
        _job_generate_commodity_signals,
        CronTrigger(day_of_week="mon-fri", hour="9-23", minute="1-59/5"),
        id="generate_commodity_signals_loop", replace_existing=True,
    )
    # 15:15 IST Mon–Fri — MIS-only cutoff (BRD 4.5.5 — Samco intraday).
    _scheduler.add_job(
        _job_mis_cutoff,
        # 15:10 (user rule 2026-08-05, moved in from 15:15) — equity/index
        # intraday is flattened earlier now that the closing window has changed.
        # MCX is deliberately untouched and still squares off at 23:20.
        CronTrigger(day_of_week="mon-fri", hour=15, minute=10),
        id="mis_cutoff", replace_existing=True,
        # Flattening beats punctuality: if the loop stalled, run LATE (2026-08-03).
        misfire_grace_time=3600, coalesce=True,
    )
    # Watchdog health sweep (2026-07-20) — pre-market snapshot, an intraday
    # heartbeat every 15 min while markets trade, and an EOD snapshot, so the
    # health history covers the whole session and flags "it broke at 11:04".
    _scheduler.add_job(
        _job_health_agent,
        CronTrigger(day_of_week="mon-fri", hour="8-23", minute="*/15"),
        id="health_agent_sweep", replace_existing=True,
    )
    # Every 5 min during 09:15-15:25 IST Mon–Fri — margin-call watchdog.
    _scheduler.add_job(
        _job_margin_call,
        CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/5"),
        id="margin_call_watch", replace_existing=True,
        # Flattening beats punctuality: if the loop stalled, run LATE (2026-08-03).
        misfire_grace_time=3600, coalesce=True,
    )
    # Every 10 min Mon–Fri — drawdown-circuit watchdog. Auto-pauses any
    # active strategy whose peak-to-trough drawdown breaches the cap.
    _scheduler.add_job(
        _job_drawdown_circuit,
        CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/10"),
        id="drawdown_circuit", replace_existing=True,
    )
    # 15:28 IST Mon–Fri — F&O / NRML / catch-all EOD squareoff (user rule
    # 2026-07-17: square off at 15:28, aligned with the live sleeve). Two minutes
    # before NSE close so positions exit on the LTP, not the call-auction price.
    _scheduler.add_job(
        _job_eod_squareoff,
        # 15:10 (user rule 2026-08-05, moved in from 15:28) — equity/index only.
        CronTrigger(day_of_week="mon-fri", hour=15, minute=10),
        id="eod_squareoff", replace_existing=True,
        # Flattening beats punctuality: if the loop stalled, run LATE (2026-08-03).
        misfire_grace_time=3600, coalesce=True,
    )
    # 23:25 IST Mon–Fri — MCX-only square-off, five minutes before the
    # commodity session's 23:30 close. Evening MCX entries (16:00+) happen
    # long after the 15:25 sweep and used to carry overnight uncontrolled
    # (found 2026-07-03: SILVER100 + GOLDTEN held from the prior evening).
    _scheduler.add_job(
        _job_mcx_squareoff,
        # ITB_MCX_SQUAREOFF (22:35 since 2026-11-17; was 23:20) — same setting
        # the session table and the live force-close window read.
        CronTrigger(day_of_week="mon-fri", hour=eod.mcx_squareoff_hm()[0],
                    minute=eod.mcx_squareoff_hm()[1]),
        id="mcx_eod_squareoff", replace_existing=True,
        # Flattening beats punctuality: if the loop stalled, run LATE (2026-08-03).
        misfire_grace_time=3600, coalesce=True,
    )
    # 23:40 IST Mon–Fri — end-of-day digest (after the MCX close + shadow settle).
    _scheduler.add_job(
        _job_eod_digest,
        CronTrigger(day_of_week="mon-fri", hour=23, minute=40),
        id="eod_digest", replace_existing=True,
    )
    # 09:05 IST daily — subscription renewal reminders (3 days out + lapsed).
    _scheduler.add_job(
        _job_subscription_reminders,
        CronTrigger(hour=9, minute=5),
        id="subscription_reminders", replace_existing=True,
    )
    # 18:00 IST Mon–Fri — Alpha Zoo daily factor scores (shadow-only,
    # ITB_ALPHA_ZOO_ENABLED-gated). Post-close so EOD daily bars have settled.
    _scheduler.add_job(
        _job_daily_factor_scores,
        CronTrigger(day_of_week="mon-fri", hour=18, minute=0),
        id="daily_factor_scores", replace_existing=True,
    )
    # 23:40 IST Mon–Fri — reversal-shadow daily report (after MCX close). Logs
    # which confirmation signal best separated winners from losers. Shadow-only.
    _scheduler.add_job(
        _job_reversal_shadow_report,
        CronTrigger(day_of_week="mon-fri", hour=23, minute=40),
        id="reversal_shadow_report", replace_existing=True,
    )
    # 23:45 IST Mon–Fri — forward-test daily snapshot (perf_daily). After the
    # MCX close so the day's P&L is final.
    _scheduler.add_job(
        _job_perf_snapshot,
        CronTrigger(day_of_week="mon-fri", hour=23, minute=45),
        id="perf_snapshot", replace_existing=True,
    )
    # 08:50 IST Mon–Fri — pre-market guardrail health (screams on any FAIL).
    _scheduler.add_job(
        _job_guardrail_health,
        CronTrigger(day_of_week="mon-fri", hour=8, minute=50),
        id="guardrail_health", replace_existing=True,
    )
    # 08:00 IST daily — refresh ScripMaster (no-op unless ITB_SCRIPMASTER_URL set).
    #
    # STARTUP CATCH-UP (2026-08-05). A fixed 08:00 cron only fires if the process
    # happens to be running at 08:00. On 05-08 the backend started at 09:06, so
    # the trigger was missed and ScripMaster sat EIGHT DAYS stale (28-07). The
    # cost is invisible and expensive: contracts that rolled in the meantime
    # resolve to dead tokens, and every signal on them dies at
    # "contract not tradable in ScripMaster (stale/unlisted token) — not sent".
    # That was 34 discarded live signals in one morning, all FINNIFTY 25/08/26 —
    # a contract that IS tradable and IS present the moment the master is fresh.
    #
    # So: if the file is already older than the threshold when we boot, refresh
    # immediately instead of waiting for tomorrow's 08:00 that may also be missed.
    _stale_h = float(os.getenv("ITB_SCRIPMASTER_MAX_AGE_H", "24"))
    _needs_now = True
    try:
        import os.path as _osp
        import time as _time
        from app.live_sleeve import execute as _ex_boot
        _p = _ex_boot._scrip_path()
        if _osp.exists(_p):
            _age_h = (_time.time() - _osp.getmtime(_p)) / 3600.0
            _needs_now = _age_h > _stale_h
            if _needs_now:
                log.warning("scripmaster_stale_at_boot", age_hours=round(_age_h, 1),
                            max_age_hours=_stale_h, path=_p)
    except Exception as e:  # noqa: BLE001 — never block startup on this check
        log.info("scripmaster_age_check_failed", err=str(e)[:100])
    _scheduler.add_job(
        _job_scripmaster_refresh,
        CronTrigger(hour=8, minute=0),
        id="scripmaster_refresh", replace_existing=True,
        **({"next_run_time": datetime.now()} if _needs_now else {}),
    )
    # 15:40 IST Mon-Fri — the day's index-strategy report, after the 15:10
    # square-off so every index P&L is final.
    _scheduler.add_job(
        _job_index_report,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=40),
        id="index_report", replace_existing=True,
    )
    # 23:45 IST Mon–Fri — nightly DB backup (post full-day review).
    _scheduler.add_job(
        _job_db_backup,
        CronTrigger(day_of_week="mon-fri", hour=23, minute=45),
        id="db_backup", replace_existing=True,
    )
    # HOURLY — app-log rotation (copytruncate, keep 5 days). Acts only above the
    # size cap, except at 23:00 where it always rotates so each day starts clean.
    # Was 23:55-only, which had not fired since 07-30 and let the log reach 118MB.
    _scheduler.add_job(
        _job_log_rotate,
        CronTrigger(minute=55),
        id="log_rotate", replace_existing=True,
    )
    # 23:50 IST Friday — weekly meta-review: green-rate trend vs the 90%
    # goal, repeated lessons, tunable changes that week.
    _scheduler.add_job(
        _job_weekly_review,
        CronTrigger(day_of_week="fri", hour=23, minute=50),
        id="weekly_review", replace_existing=True,
    )
    # 15:35 IST Mon–Fri — Analyst agent post-session review. Runs 10 min after
    # square-off so the day's trades are final, then learns from the losers.
    _scheduler.add_job(
        _job_analyst_review,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=35),
        id="analyst_review", replace_existing=True,
    )
    # 23:35 IST — full-day FINAL review after the MCX evening square-off.
    # Upserts the same (user, day) lesson/digest rows with evening trades
    # included; without this the commodity evening session was never
    # analyzed by anyone (2026-07-03).
    _scheduler.add_job(
        _job_analyst_review,
        CronTrigger(day_of_week="mon-fri", hour=23, minute=35),
        id="analyst_review_mcx", replace_existing=True,
    )
    # Credit-spread sleeve (Tier 2 #7) — every 5 min in market hours: mark +
    # auto-exit open spreads, opt-in auto-open (gated by ITB_SPREAD_SLEEVE).
    _scheduler.add_job(
        _job_spread_sleeve,
        CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*/5"),
        id="spread_sleeve", replace_existing=True,
    )
    # Shadow / counterfactual resolution — every 10 min in market hours: sample
    # open shadow candidates' option prices and resolve their would-be outcomes
    # so the analyst learns from trades we didn't take (the 'train faster' lever).
    # hour 9-23 (was 9-15, fixed 2026-07-03): MCX evening shadows recorded
    # after equity close never resolved intraday under the old window.
    _scheduler.add_job(
        _job_shadow_resolve,
        CronTrigger(day_of_week="mon-fri", hour="9-23", minute="*/10"),
        id="shadow_resolve", replace_existing=True,
    )
    # Every 5 min — macro refresh
    _scheduler.add_job(
        _job_macro,
        IntervalTrigger(minutes=5),
        id="macro_refresh", replace_existing=True,
    )
    # 30 s canary
    _scheduler.add_job(
        _job_canary,
        IntervalTrigger(seconds=30),
        id="canary", replace_existing=True,
    )
    # Auto-trader — every 30 s. Runs 09-23 IST so the MCX evening session
    # (16:00-23:30) is covered for the Commodity Momentum strategy. Each segment
    # gates its own window inside entry.place_entry() — equity/FNO (09:20-15:00)
    # is refused after 15:00, MCX (09:00-23:30) keeps firing — so the broader
    # cron only enables commodities in the evening, never stray equity fires.
    _scheduler.add_job(
        _job_auto_trader,
        CronTrigger(day_of_week="mon-fri", hour="9-23", second="*/30"),
        id="auto_trader", replace_existing=True,
    )
    # REAL-money exits, every SECOND (2026-07-30). max_instances=1 + coalesce so
    # a slow pass can never stack up a queue of ticks racing the same exit, and
    # misfire_grace_time=1 drops a tick we're too late for rather than firing a
    # stop on a price that is already a second stale.
    _scheduler.add_job(
        _job_live_exit_monitor,
        CronTrigger(day_of_week="mon-fri", hour="9-23", second="*"),
        id="live_exit_monitor", replace_existing=True,
        max_instances=1, coalesce=True, misfire_grace_time=1,
    )
    # Fill-price backfill for execution analytics — every 3 min, well behind the
    # fill so the order book has settled. Pure analytics; never gates a trade.
    _scheduler.add_job(
        _job_backfill_fill_prices,
        CronTrigger(day_of_week="mon-fri", hour="9-23", minute="*/3"),
        id="fill_price_backfill", replace_existing=True,
        max_instances=1, coalesce=True,
    )
    # Broker-truth snapshot for the daily track record — every 10 min while the
    # market runs, so the figure is captured even if the session drops at close.
    _scheduler.add_job(
        _job_record_day_truth,
        CronTrigger(day_of_week="mon-fri", hour="9-23", minute="*/10"),
        id="day_truth_snapshot", replace_existing=True,
        max_instances=1, coalesce=True,
    )
    # Template-strategy executor — jitter offset +2 (:02, :07, :12, …).
    # Runs alongside (not inside) the agentic auto-trader. Each active
    # template:* strategy gets its universe loaded, indicators computed,
    # rule tree evaluated; fires through entry.place_entry() so all RMS
    # gates apply.
    _scheduler.add_job(
        _job_template_strategies,
        CronTrigger(day_of_week="mon-fri", hour="9-15", minute="2-59/5"),
        id="template_strategies", replace_existing=True,
    )
    # Chat-strategy executor — jitter offset +3 (:03, :08, :13, …).
    # Sibling of the template loop for strategies imported from
    # samco-chat. Equity-cash path.
    _scheduler.add_job(
        _job_chat_strategies,
        CronTrigger(day_of_week="mon-fri", hour="9-15", minute="3-59/5"),
        id="chat_strategies", replace_existing=True,
    )
    # T+1 settlement — IST 09:00 Mon-Sat. Rolls every user's t1_qty
    # holdings into settled_qty so CNC buys from the previous session
    # become sellable today (BRD 4.4.2). Idempotent.
    _scheduler.add_job(
        _job_t1_settlement,
        CronTrigger(day_of_week="mon-sat", hour=9, minute=0),
        id="t1_settlement", replace_existing=True,
    )
    # Corporate actions — IST 09:05 Mon-Fri, after T+1 settles so the
    # ex-date holders are correctly recorded (BRD 4.4.2). Applies any
    # pending split / bonus / dividend whose ex_date has arrived.
    _scheduler.add_job(
        _job_corp_actions,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=5),
        id="corp_actions", replace_existing=True,
    )
    # News refresh — RSS + Samco corp + LLM rescore. Every 15 min round-the
    # clock so global-overnight items (Fed, crude, geopolitical) are scored
    # before market open. Drives the bulk of stock-side signal candidates
    # via signals._aggregate_from_news(). Fire once at boot.
    # Every 5 minutes (2026-08-05, was 15). News IS the strategy: the product
    # thesis is that world/domestic news moves Indian stocks and indices, and our
    # edge is reacting to it faster than a human can. A 15-minute cycle means an
    # item could be up to 15 minutes stale before it is even scored — an eternity
    # for an event-driven entry, and long enough for the move to be over by the
    # time a signal fires. 5 minutes matches the tier-1 signal cadence so news
    # and price are refreshed on the same clock.
    _scheduler.add_job(
        _job_news_refresh,
        IntervalTrigger(minutes=int(os.getenv("ITB_NEWS_REFRESH_MIN", "5"))),
        id="news_refresh", replace_existing=True,
        next_run_time=datetime.now(),
    )

    # Own-the-candles (2026-08-05): fold every arya tick into 1-minute bars so
    # the strategy is not blind when the broker's chart API fails.
    try:
        from app.services import tick_candles as _tc
        _tc.install()
        _scheduler.add_job(
            _tc.flush, IntervalTrigger(seconds=30),
            id="tick_candle_flush", replace_existing=True,
        )
    except Exception as e:  # noqa: BLE001 — never block startup on this
        log.warning("tick_candles_install_failed", err=str(e)[:120])

    from . import job_health as _job_health
    _job_health.attach(_scheduler)
    _scheduler.start()
    # arya tick STREAM (2026-07-31) — push instead of poll. Additive: readers
    # prefer streamed ticks and fall back to the batched RPC (then Samco REST)
    # for anything it hasn't got, so a stream that never connects changes
    # nothing. Started here because the scheduler owns the running event loop.
    # Tick-speed high-water marks for the ratchet ladder. Registered next to
    # the stream so a rung crossed between two exit samples is still recorded.
    try:
        from app.services import fast_peak as _fast_peak
        _fast_peak.install()
    except Exception as e:  # noqa: BLE001 — never block boot on the fast path
        log.warning("fast_peak_boot_failed", err=str(e)[:140])
    # STREAMING HEALTH PROBE (2026-08-14). Runs INSIDE the server, which is the
    # only place the stream's state is readable — see stream_health.py. Every
    # 60s it records whether the feed is connected AND whether any subscribed
    # price actually moved, so "were we streaming all session?" is a query
    # rather than a memory of what the screen looked like.
    _scheduler.add_job(
        _stream_health_probe, IntervalTrigger(seconds=60),
        id="stream_health_probe", replace_existing=True,
        max_instances=1, coalesce=True)
    try:
        import asyncio as _aio_boot
        from app.services.grpc import stream as _arya_stream
        _aio_boot.get_event_loop().create_task(_arya_stream.start())
    except Exception as e:  # noqa: BLE001 — never block boot on the fast path
        log.warning("arya_stream_start_failed", err=str(e)[:140])
    # 16:00 IST Mon-Fri — daily learning sweep (user rule 2026-08-06). Drains
    # the diagnosis queue for the day and recomputes the book's edge (win rate
    # vs the breakeven implied by reward:risk, split by segment and side).
    _scheduler.add_job(
        _job_daily_learning,
        CronTrigger(day_of_week="mon-fri", hour=16, minute=0),
        id="daily_learning", replace_existing=True,
        # Learning late beats not learning: if the loop stalled, still run.
        misfire_grace_time=3600, coalesce=True, max_instances=1,
    )
    # Signal-queue warmer — every 10s while a market is open. Chosen against the
    # 20s cache max-age so an entry is refreshed roughly twice before it can go
    # stale; the panel polls at 1s and always gets the last completed scan.
    _scheduler.add_job(
        _job_queue_warm,
        IntervalTrigger(seconds=10),
        id="queue_warm", replace_existing=True,
        max_instances=1, coalesce=True, misfire_grace_time=20,
    )
    log.info("scheduler_started", jobs=[j.id for j in _scheduler.get_jobs()])


def stop() -> None:
    global _scheduler
    if _scheduler is None:
        return
    try:
        _scheduler.shutdown(wait=False)
    except Exception:
        pass
    _scheduler = None
    log.info("scheduler_stopped")


def get_jobs() -> list[dict[str, Any]]:
    if _scheduler is None:
        return []
    return [{"id": j.id, "next": j.next_run_time.isoformat() if j.next_run_time else None}
            for j in _scheduler.get_jobs()]

async def _stream_health_probe() -> None:
    """Scheduler entry-point for the price-feed health probe."""
    from app.services import stream_health
    await stream_health.probe()
