"""Corpus + milestones + equity curve. Python port of `src/core/corpus.js`."""

from __future__ import annotations

import os
from datetime import datetime, timezone, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.database import client as db
from . import users as users_data

IST = ZoneInfo("Asia/Kolkata")

# PAPER HAS NO DAILY TRADE CAP (2026-08-31, operator directive: "remove this
# check for paper trade", after AB10003 was refused at 21/20).
#
# Paper is the MEASUREMENT book. A cap that stops it at 20 fires stops the
# EVIDENCE, not the risk — there is no money to protect, and the whole point of
# the book is to sample. This is the third limit removed under that same intent,
# alongside the day-loss budget and the drawdown auto-pause.
#
# THE REAL BOOK IS NOT AFFECTED, and not by luck: live's cap is a separate
# setting (`maxOrdersPerDay`) with a separate counter (`book.orders_today`)
# enforced in `app/live_sleeve/trader.py`. `entry.py`'s gate map records this
# split deliberately — "two caps with two counters is a new kind of drift".
#
# Set ITB_PAPER_DAY_TRADE_CAP=1 to put the paper cap back.
PAPER_DAY_TRADE_CAP_ON = os.getenv("ITB_PAPER_DAY_TRADE_CAP", "0") == "1"


async def get_corpus(uid: str) -> dict[str, Any] | None:
    row = await db.query_one(
        """SELECT c.*, u.samco_uid FROM corpus_accounts c
           JOIN users u ON u.id = c.user_id
           WHERE u.samco_uid = :u""",
        {"u": uid},
    )
    if not row:
        return None
    user_id = await users_data.ensure_user(uid)
    milestones = await db.query(
        """SELECT target, label, achieved, achieved_at FROM corpus_milestones
           WHERE user_id = :u ORDER BY milestone_order""",
        {"u": user_id},
    )
    equity = await db.query(
        """SELECT curve_date, corpus FROM equity_curve_points
           WHERE user_id = :u ORDER BY curve_date""",
        {"u": user_id},
    )
    return {
        "starting_capital": float(row["starting_capital"]),
        "current_corpus": float(row["current_corpus"]),
        "peak_corpus": float(row["peak_corpus"]),
        "realised_pnl_today": float(row["realised_pnl_today"]),
        "realised_pnl_total": float(row["realised_pnl_total"]),
        "trades_today": int(row["trades_today"]),
        "consecutive_losses": int(row["consecutive_losses"]),
        "reserve_buffer_pct": float(row.get("reserve_buffer_pct") or 10.0),
        # Day-peak P&L lock state. ``peak_total_pnl_today`` is the
        # high-water mark of (realised_today + Σ unrealised) since the
        # daily reset; the *_lock_* fields capture the trip event when
        # the bleed-off envelope is breached. All reset together in
        # ``ensure_rolled_to_today``.
        "peak_total_pnl_today": float(row.get("peak_total_pnl_today") or 0),
        "peak_total_pnl_at": (
            row["peak_total_pnl_at"].isoformat()
            if hasattr(row.get("peak_total_pnl_at"), "isoformat")
            else row.get("peak_total_pnl_at")
        ),
        "day_peak_lock_tripped": bool(row.get("day_peak_lock_tripped") or 0),
        "day_peak_lock_tripped_at": (
            row["day_peak_lock_tripped_at"].isoformat()
            if hasattr(row.get("day_peak_lock_tripped_at"), "isoformat")
            else row.get("day_peak_lock_tripped_at")
        ),
        "day_peak_lock_reason": row.get("day_peak_lock_reason"),
        "day_peak_lock_dom_side": row.get("day_peak_lock_dom_side"),
        "day_peak_lock_nifty_chg_pct": (
            float(row["day_peak_lock_nifty_chg_pct"])
            if row.get("day_peak_lock_nifty_chg_pct") is not None else None
        ),
        "last_rolled_date": (
            row["last_rolled_date"].isoformat()
            if hasattr(row.get("last_rolled_date"), "isoformat")
            else row.get("last_rolled_date")
        ),
        "milestones": [
            {"target": float(m["target"]), "label": m["label"],
             "achieved": bool(m["achieved"]),
             **({"achievedAt": m["achieved_at"].isoformat()
                 if hasattr(m.get("achieved_at"), "isoformat")
                 else m.get("achieved_at")} if m.get("achieved_at") else {})}
            for m in milestones
        ],
        "equity_curve": [
            {"date": (e["curve_date"].isoformat()
                      if hasattr(e.get("curve_date"), "isoformat") else e.get("curve_date")),
             "corpus": float(e["corpus"])}
            for e in equity
        ],
        "last_updated": (
            row["last_updated"].isoformat()
            if hasattr(row.get("last_updated"), "isoformat")
            else row.get("last_updated")
        ),
    }


async def apply_realised_pnl(uid: str, pnl: float) -> None:
    """Atomically apply realised P&L to corpus. Maintains the invariant
    `current_corpus = starting_capital + realised_pnl_total`."""
    user_id = await users_data.ensure_user(uid)
    # Roll the day FIRST (2026-07-10 fix): otherwise a day-rollover that runs
    # AFTER the day's first trade (e.g. a late boot) resets realised_pnl_today to
    # 0 and wipes trades already booked today — the "24k realised but today shows
    # 0" bug. Rolling before every booking guarantees the reset precedes today's
    # trades. Idempotent: it only rolls when the date actually changed.
    await ensure_rolled_to_today(uid)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """UPDATE corpus_accounts SET
             current_corpus = current_corpus + :p,
             peak_corpus = GREATEST(peak_corpus, current_corpus + :p),
             realised_pnl_today = realised_pnl_today + :p,
             realised_pnl_total = realised_pnl_total + :p,
             trades_today = trades_today + 1,
             consecutive_losses = CASE WHEN :p < 0 THEN consecutive_losses + 1 ELSE 0 END,
             last_updated = :t
           WHERE user_id = :u""",
        {"p": pnl, "u": user_id, "t": now},
    )


async def increment_trades_today(uid: str) -> None:
    """Bump trades_today (used by entry pipeline at order-fired time)."""
    user_id = await users_data.ensure_user(uid)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """UPDATE corpus_accounts
           SET trades_today = trades_today + 1, last_updated = :t
           WHERE user_id = :u""",
        {"u": user_id, "t": now},
    )


async def set_reserve_buffer_pct(uid: str, pct: float) -> None:
    """Update the reserve-buffer percentage. The allocation service
    validates the range before calling this."""
    user_id = await users_data.ensure_user(uid)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """UPDATE corpus_accounts
           SET reserve_buffer_pct = :pct, last_updated = :t
           WHERE user_id = :u""",
        {"u": user_id, "pct": float(pct), "t": now},
    )


async def ensure_rolled_to_today(uid: str) -> None:
    """Day rollover: if last_rolled_date != today IST, append yesterday's
    corpus to equity_curve and reset realised_pnl_today / trades_today."""
    user_id = await users_data.ensure_user(uid)
    today_ist = datetime.now(IST).date().isoformat()
    row = await db.query_one(
        "SELECT last_rolled_date, current_corpus FROM corpus_accounts WHERE user_id = :u",
        {"u": user_id},
    )
    if not row:
        return
    last = row.get("last_rolled_date")
    last_iso = last.isoformat() if hasattr(last, "isoformat") else last
    if last_iso == today_ist:
        return
    # Append yesterday's corpus to equity curve.
    await db.execute(
        """INSERT IGNORE INTO equity_curve_points (user_id, curve_date, corpus, source, created_at)
           VALUES (:u, :d, :c, 'daily_rollover', :t)""",
        {"u": user_id, "d": last_iso, "c": float(row["current_corpus"]),
         "t": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")},
    )
    await db.execute(
        """UPDATE corpus_accounts SET
             realised_pnl_today = 0, trades_today = 0,
             peak_total_pnl_today = 0, peak_total_pnl_at = NULL,
             day_peak_lock_tripped = 0, day_peak_lock_tripped_at = NULL,
             day_peak_lock_reason = NULL, day_peak_lock_dom_side = NULL,
             day_peak_lock_nifty_chg_pct = NULL,
             last_rolled_date = :d
           WHERE user_id = :u""",
        {"u": user_id, "d": today_ist},
    )


async def can_trade(uid: str) -> dict[str, Any]:
    """Daily-loss-circuit + max-trades-per-day + corpus-floor check.

    Reached only from the PAPER path: `gates.run_checklist`, which is called by
    `entry.place_entry` (paper) and by `signals` for display. So the cap here is
    paper's, and `PAPER_DAY_TRADE_CAP_ON` switches it off — see the note at the
    top of this module for why the live book cannot be reached from here.
    """
    if not PAPER_DAY_TRADE_CAP_ON:
        return {"allow": True}
    c = await get_corpus(uid) or {}
    profile = await users_data.get_profile(uid) or {}
    # NOTE `or 20`: a profile cap of 0 RAISES this to 20 rather than disabling
    # it, so "set the profile to 0" is not a way to turn the cap off.
    max_per_day = int(profile.get("maxTradesPerDay") or 20)
    if c.get("trades_today", 0) >= max_per_day:
        return {"allow": False, "reason": f"trades_today >= limit {max_per_day}"}
    return {"allow": True}


async def get_goal_progress(uid: str) -> dict[str, Any]:
    """Compute GOAL band shown on dashboard. Pure derivation from corpus + profile.

    `current` is the realised corpus. `liveCurrent` adds floating P&L from
    every OPEN paper position so the goal band ticks with the market — the
    dashboard's % progress and drawdown are computed off `liveCurrent`.
    """
    c = await get_corpus(uid) or {}
    p = await users_data.get_profile(uid) or {}
    # Goal baseline = the money the account ACTUALLY started with (corpus
    # starting_capital), NOT profile.startCorpus. They are seeded equal at
    # onboarding, but a stale profile default (e.g. ₹1L) that never got
    # aligned to a ₹10L funded account made a LOSING book read as 87% "complete"
    # — progress was measured from ₹1L instead of the real ₹10L start
    # (bug 2026-07-20). Anchoring to starting_capital kills that class: the
    # goal band can never again disagree with the P&L baseline. profile
    # startCorpus is only a last-resort fallback for pre-corpus rows.
    start = float(c.get("starting_capital") or p.get("startCorpus") or 100000)
    target = float(p.get("targetCorpus") or 1000000)
    current = float(c.get("current_corpus") or start)

    # Unrealised P&L — from the CANONICAL pnl module (2026-07-03), which
    # sums every open book (positions + spreads + any future book). This
    # replaced two hand-rolled queries that had drifted apart: Total P&L
    # was missing the spread book's unrealised while Today's had it, so
    # the two tiles could never reconcile. Rule of this codebase: nobody
    # adds up money outside app/services/pnl.py.
    # (No ensure_user here: the two hand-rolled queries this replaced needed a
    # user_id, pnl.open_unrealised takes the uid and resolves it itself.)
    from app.services import pnl as pnl_svc
    unrealised = await pnl_svc.open_unrealised(uid)
    unrealised_today = unrealised  # same canonical number by definition
    live_current = current + unrealised

    gain = current - start
    live_gain = live_current - start
    progress_pct = (gain / max(target - start, 1)) * 100
    live_progress_pct = (live_gain / max(target - start, 1)) * 100
    peak = float(c.get("peak_corpus") or current)
    drawdown_pct = ((live_current - peak) / max(peak, 1)) * 100
    started = p.get("startedAt") or datetime.now(timezone.utc).isoformat()
    deadline = p.get("deadlineDate") or (
        datetime.now(timezone.utc).date() + timedelta(days=int(p.get("months", 3) * 30.4))
    ).isoformat()
    started_dt = datetime.fromisoformat(started.replace("Z", "+00:00")) \
        if isinstance(started, str) else datetime.now(timezone.utc)
    deadline_dt = datetime.fromisoformat(deadline) \
        if isinstance(deadline, str) and len(deadline) >= 10 else datetime.now(timezone.utc)
    cal_days_total = max(1, (deadline_dt.date() - started_dt.date()).days)
    cal_days_remaining = max(0, (deadline_dt.date() - datetime.now(timezone.utc).date()).days)
    cal_days_elapsed = max(0, cal_days_total - cal_days_remaining)
    trading_days_total = int(p.get("tradingDays") or round(cal_days_total / 30.4 * 21))
    trading_days_remaining = max(0, round(cal_days_remaining / 30.4 * 21))
    trading_days_elapsed = max(0, trading_days_total - trading_days_remaining)
    required_daily_pct = float(p.get("dailyTargetPct") or 0)
    actual_daily_pct = (gain / max(start * trading_days_elapsed, 1)) * 100 if trading_days_elapsed else 0
    status = (
        "ahead" if progress_pct >= 100
        else "behind" if (trading_days_elapsed and actual_daily_pct < required_daily_pct)
        else "on_track"
    )
    return {
        "start": start, "target": target, "current": current,
        "progressPct": round(progress_pct, 2),
        "totalGain": round(gain, 2),
        "drawdownPct": round(drawdown_pct, 2),
        "peakCorpus": peak,
        "calendarDaysElapsed": cal_days_elapsed,
        "calendarDaysRemaining": cal_days_remaining,
        "totalCalendarDays": cal_days_total,
        "tradingDaysElapsed": trading_days_elapsed,
        "tradingDaysRemaining": trading_days_remaining,
        "requiredDailyPct": round(required_daily_pct, 3),
        "plannedDailyPct": round(required_daily_pct, 3),
        "actualDailyPct": round(actual_daily_pct, 3),
        "status": status,
        "realisedCurrent": current,
        "liveCurrent": round(live_current, 2),
        "unrealised": round(unrealised, 2),
        "unrealisedToday": round(unrealised_today, 2),
        "liveProgressPct": round(live_progress_pct, 2),
    }
