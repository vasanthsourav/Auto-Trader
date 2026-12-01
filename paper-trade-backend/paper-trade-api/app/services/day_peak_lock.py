"""
Day-Peak P&L Lock — intraday combined-PnL high-water-mark with auto-action.

The gap this closes
-------------------
Per-position trailing SL (``monitor.py``) only arms when an individual
option premium rises ≥ 20% from entry, and exits per-leg with a 10%
buffer. A basket of CE + PE legs can ride to a big floating profit and
then bleed back to break-even (or worse) without any single leg ever
hitting its trail — exactly the 2025-05-23 incident where unrealised
P&L touched +₹45,000 and ended red.

What this service does
----------------------
On every monitor tick (per-uid):

1. Computes ``total = realised_pnl_today + Σ paper_positions.unrealised``.
2. Persists the high-water mark on ``corpus_accounts.peak_total_pnl_today``
   (and timestamp).
3. Only once ``peak ≥ day_peak_arm_inr`` does the lock arm — so morning
   wobbles can't trip it.
4. Once armed, trips when ``peak - total ≥ max(abs_floor, peak * pct/100)``.
5. On trip:
     • squares off open positions whose ``unrealised > 0`` with reason
       ``DAY_PEAK_LOCK`` — locks the wins.
     • marks ``day_peak_lock_tripped = 1`` so ``halts.all_halts`` blocks
       new entries until either daily reset OR ``maybe_clear_for_reversal``
       sees NIFTY bias flip vs. the dominant book side at trip.
     • Losers are left running on their own user-set SL/target —
       the user explicitly directed "respect user SL and target".
     • A push alert fires.

Re-entry on reversal
--------------------
After a trip, ``entry.place_entry`` consults ``preferred_side_after_trip``
to decide if a fresh candidate may fire. Only candidates on the OPPOSITE
side to the dominant book at trip are eligible, AND only once NIFTY's
changePct has crossed back through zero relative to the captured value.
This is the "if the news/signals seem to be reversing, prefer reversed
side" behaviour the user asked for.

Thresholds & overrides
----------------------
Config (``trading.day_peak_arm_inr`` / ``day_peak_drop_pct`` /
``day_peak_drop_abs_inr``) are the defaults. Profile keys
``dayPeakArmInr`` / ``dayPeakDropPct`` / ``dayPeakDropAbsInr`` override
per-user.

Single source of truth
----------------------
The trip row on ``corpus_accounts`` is the only authority. ``halts``
reads it. ``entry`` reads it. The summary controller surfaces it.
No drift between "what summary shows" and "what gates enforce".
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import structlog

from . import paper_broker
from . import push
from . import samco3
from .user_context import using_uid
from app.database import client as db
from app.repositories import users as users_data
from config.config_context import config

log = structlog.get_logger("day-peak-lock")


# Index threshold used by entry._check_dont_fight_index — keep the
# re-entry trigger consistent with the "fights index" gate so we don't
# unlock entries on noise that the fights-index gate would refuse.
NIFTY_FLIP_THRESHOLD_PCT = 0.3


def _enabled() -> bool:
    """Day-peak give-back lock. OFF by default (user 2026-07-21: not wanted in
    paper — the lock is paper-only, so off = removed everywhere it acts). It was
    squaring off winners and pausing entries after a peak give-back; the user
    prefers per-position SL/target to govern instead. Set
    ITB_DAY_PEAK_LOCK_ENABLED=1 to restore it.

    Guarded in exactly two places — ``tick`` (never trips / squares off) and
    ``get_state`` (halts + entry + summary all read through it, so they all see
    'not tripped')."""
    return os.getenv("ITB_DAY_PEAK_LOCK_ENABLED", "0").strip().lower() in (
        "1", "true", "yes", "on")


def _now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def _thresholds_for(uid: str) -> dict[str, float]:
    """Resolve effective thresholds — profile overrides win, then approved
    analyst tunings (#10, 2026-07-02), config is the floor."""
    from app.services import analyst
    profile = await users_data.get_profile(uid) or {}

    async def pick(key: str, param: str, default: float) -> float:
        v = profile.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
        # per-user (2026-07-06): DAY_PEAK_DROP_ABS_INR is analyst-PROPOSED
        # per-user, so read this user's approved value (global would no-op).
        return float(await analyst.tuned(param, default, uid))

    return {
        "arm_inr": await pick("dayPeakArmInr", "DAY_PEAK_ARM_INR",
                              config.trading.day_peak_arm_inr),
        "drop_pct": await pick("dayPeakDropPct", "DAY_PEAK_DROP_PCT",
                               config.trading.day_peak_drop_pct),
        "drop_abs_inr": await pick("dayPeakDropAbsInr", "DAY_PEAK_DROP_ABS_INR",
                                   config.trading.day_peak_drop_abs_inr),
    }


async def _compute_total_pnl(user_id: int) -> dict[str, float]:
    """Live combined P&L for the day — from the CANONICAL pnl module
    (2026-07-03). This lock previously summed only paper_positions and
    was blind to the spread book's unrealised swings; all money math now
    lives in app/services/pnl.py so every lock/tile/scoreboard agrees.
    Unrealised columns are refreshed by monitor._tick_for_uid (and the
    spread sleeve's mark pass) right before this runs."""
    from app.services import pnl as pnl_svc
    row = await db.query_one(
        "SELECT samco_uid FROM users WHERE id = :i", {"i": user_id})
    uid = (row or {}).get("samco_uid")
    if not uid:
        return {"realised": 0.0, "unrealised": 0.0, "total": 0.0}
    realised = await pnl_svc.realised_today(uid)
    unrealised = await pnl_svc.open_unrealised(uid)
    return {
        "realised": realised,
        "unrealised": unrealised,
        "total": round(realised + unrealised, 2),
    }


def _option_side(symbol: str) -> str | None:
    """``NIFTY26MAY26000CE`` → ``CE``; futures and equities return None."""
    if symbol.endswith("CE"):
        return "CE"
    if symbol.endswith("PE"):
        return "PE"
    return None


async def _dominant_side(user_id: int) -> str | None:
    """Net long-bias of the open option book — the side carrying the most
    unrealised exposure. Used to capture what was the "winning thesis"
    at trip-time so re-entry can favour the opposite side."""
    rows = await db.query(
        """SELECT symbol, unrealised
           FROM paper_positions
           WHERE user_id = :u AND status = 'OPEN'""",
        {"u": user_id},
    )
    ce_exp = pe_exp = 0.0
    for r in rows:
        side = _option_side(r["symbol"])
        if side == "CE":
            ce_exp += abs(float(r.get("unrealised") or 0))
        elif side == "PE":
            pe_exp += abs(float(r.get("unrealised") or 0))
    if ce_exp == 0 and pe_exp == 0:
        return None
    return "CE" if ce_exp >= pe_exp else "PE"


async def _nifty_change_pct() -> float | None:
    """NIFTY 50 spot changePct, or None if the quote isn't available.

    Mirrors the source used by ``entry._check_dont_fight_index`` so the
    reversal signal we react to is the same one the entry gate would."""
    try:
        q = await samco3.get_quote("-21")
        return float(q.get("changePct") or 0)
    except Exception:
        return None


async def _square_off_winners(uid: str, user_id: int) -> list[dict[str, Any]]:
    """Close every OPEN paper position with positive unrealised P&L.

    Losers are left untouched — they have their own user-set SL and the
    user directive is to respect those. The exit reason ``DAY_PEAK_LOCK``
    surfaces in the trade journal so post-mortems can distinguish a
    profit-lock exit from a normal trail-hit.
    """
    rows = await db.query(
        """SELECT symbol, unrealised
           FROM paper_positions
           WHERE user_id = :u AND status = 'OPEN' AND unrealised > 0""",
        {"u": user_id},
    )
    closed: list[dict[str, Any]] = []
    for r in rows:
        sym = r["symbol"]
        try:
            res = await paper_broker.close_position(sym, "DAY_PEAK_LOCK")
            closed.append({"symbol": sym, "pnl": res.get("pnl")})
        except Exception as e:
            log.error("day_peak_lock_close_failed",
                      uid=uid, symbol=sym, err=str(e))
    return closed


async def _persist_trip(user_id: int, *, peak: float, total: float,
                        dom_side: str | None, nifty_chg_pct: float | None,
                        reason: str) -> None:
    await db.execute(
        """UPDATE corpus_accounts SET
             day_peak_lock_tripped = 1,
             day_peak_lock_tripped_at = :t,
             day_peak_lock_reason = :r,
             day_peak_lock_dom_side = :ds,
             day_peak_lock_nifty_chg_pct = :np,
             last_updated = :t
           WHERE user_id = :u""",
        {"u": user_id, "t": _now_str(), "r": reason[:255],
         "ds": dom_side, "np": nifty_chg_pct},
    )


async def _persist_peak(user_id: int, peak: float) -> None:
    await db.execute(
        """UPDATE corpus_accounts SET
             peak_total_pnl_today = :p,
             peak_total_pnl_at    = :t,
             last_updated         = :t
           WHERE user_id = :u""",
        {"u": user_id, "p": peak, "t": _now_str()},
    )


async def tick(uid: str) -> dict[str, Any] | None:
    """One pass of the lock for ``uid``. Returns trip metadata when a
    trip fires, ``None`` otherwise. Called by ``monitor._tick_for_uid``
    after the per-position quote refresh, so unrealised is current.

    Idempotent: if already tripped today, the function only updates the
    peak (never higher than current) and returns ``None``.
    """
    if not _enabled():
        return None
    user_id = await users_data.ensure_user(uid)
    pnl = await _compute_total_pnl(user_id)
    total = pnl["total"]

    row = await db.query_one(
        """SELECT peak_total_pnl_today, day_peak_lock_tripped
           FROM corpus_accounts WHERE user_id = :u""",
        {"u": user_id},
    )
    if not row:
        return None
    prior_peak = float(row.get("peak_total_pnl_today") or 0)
    tripped = bool(row.get("day_peak_lock_tripped") or 0)

    new_peak = max(prior_peak, total)
    if new_peak > prior_peak:
        await _persist_peak(user_id, new_peak)

    if tripped:
        return None

    thr = await _thresholds_for(uid)
    if new_peak < thr["arm_inr"]:
        return None

    floor = max(thr["drop_abs_inr"], new_peak * thr["drop_pct"] / 100.0)
    drawdown = new_peak - total
    if drawdown < floor:
        return None

    # Tripped. Snapshot the regime we're locking against.
    dom_side = await _dominant_side(user_id)
    nifty_chg = await _nifty_change_pct()
    reason = (f"day-peak ₹{new_peak:,.0f} → ₹{total:,.0f} "
              f"(give-back ₹{drawdown:,.0f} ≥ floor ₹{floor:,.0f}; "
              f"dom={dom_side or 'mixed'})")
    await _persist_trip(user_id, peak=new_peak, total=total,
                        dom_side=dom_side, nifty_chg_pct=nifty_chg,
                        reason=reason)

    # Lock the winners; losers stay running on their own SL.
    closed = await _square_off_winners(uid, user_id)

    log.warning("day_peak_lock_tripped",
                uid=uid, peak=new_peak, total=total,
                drawdown=drawdown, dom_side=dom_side,
                nifty_chg_pct=nifty_chg, closed=len(closed))
    try:
        with using_uid(uid):
            await push.notify({
                "event": "day_peak_lock",
                "title": f"🛑 Day-peak lock — ₹{new_peak:,.0f} → ₹{total:,.0f}",
                "message": (
                    f"Day P&L bled ₹{drawdown:,.0f} off peak ₹{new_peak:,.0f}. "
                    f"Squared off {len(closed)} winning position(s); losers "
                    f"keep running on user SL. New entries paused — will "
                    f"re-allow opposite-side ({'PE' if dom_side == 'CE' else 'CE'}) "
                    f"once NIFTY bias flips."
                ),
                "priority": 1,
            })
    except Exception as e:
        log.warning("day_peak_lock_push_failed", uid=uid, err=str(e))

    return {
        "tripped": True, "peak": new_peak, "total": total,
        "drawdown": drawdown, "floor": floor,
        "dom_side": dom_side, "closed": closed,
        "reason": reason,
    }


# ── Lock state read API (used by halts / entry / summary) ──────────────

async def get_state(uid: str) -> dict[str, Any]:
    """Compact, cheap read of current lock state for the gates and the
    summary endpoint. Always returns a dict — fields are zero/None when
    no data yet so callers don't need to None-check."""
    if not _enabled():
        # Lock removed (default) — report a harmless, never-tripped, disarmed
        # state so halts / entry / summary all treat it as absent.
        return {"tripped": False, "peak": 0, "total": 0,
                "headroom": None, "armed": False}
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        """SELECT realised_pnl_today, peak_total_pnl_today, peak_total_pnl_at,
                  day_peak_lock_tripped, day_peak_lock_tripped_at,
                  day_peak_lock_reason, day_peak_lock_dom_side,
                  day_peak_lock_nifty_chg_pct
           FROM corpus_accounts WHERE user_id = :u""",
        {"u": user_id},
    )
    if not row:
        return {"tripped": False, "peak": 0, "total": 0,
                "headroom": None, "armed": False}
    pnl = await _compute_total_pnl(user_id)
    thr = await _thresholds_for(uid)
    peak = float(row.get("peak_total_pnl_today") or 0)
    armed = peak >= thr["arm_inr"]
    floor = max(thr["drop_abs_inr"], peak * thr["drop_pct"] / 100.0) if armed else None
    headroom = (floor - (peak - pnl["total"])) if floor is not None else None
    return {
        "tripped": bool(row.get("day_peak_lock_tripped") or 0),
        "trippedAt": (
            row["day_peak_lock_tripped_at"].isoformat()
            if hasattr(row.get("day_peak_lock_tripped_at"), "isoformat")
            else row.get("day_peak_lock_tripped_at")
        ),
        "reason": row.get("day_peak_lock_reason"),
        "domSide": row.get("day_peak_lock_dom_side"),
        "niftyChgPctAtTrip": (
            float(row["day_peak_lock_nifty_chg_pct"])
            if row.get("day_peak_lock_nifty_chg_pct") is not None else None
        ),
        "peak": round(peak, 2),
        "peakAt": (
            row["peak_total_pnl_at"].isoformat()
            if hasattr(row.get("peak_total_pnl_at"), "isoformat")
            else row.get("peak_total_pnl_at")
        ),
        "total": pnl["total"],
        "realised": pnl["realised"],
        "unrealised": pnl["unrealised"],
        "armed": armed,
        "armThreshold": thr["arm_inr"],
        "dropPct": thr["drop_pct"],
        "dropAbsInr": thr["drop_abs_inr"],
        "headroom": round(headroom, 2) if headroom is not None else None,
    }


# ── Re-entry decisioning ───────────────────────────────────────────────

async def preferred_side_after_trip(uid: str) -> dict[str, Any]:
    """Decide what (if anything) is allowed to enter while the lock is tripped.

    Returns ``{"allow": True}`` when the lock isn't tripped — no opinion.
    When tripped, returns ``{"allow": True, "only_side": "PE"}`` (or "CE")
    once NIFTY's changePct has crossed zero from the value captured at
    trip — i.e., the underlying regime has flipped. Until then,
    ``{"allow": False, "reason": ...}``.
    """
    state = await get_state(uid)
    if not state.get("tripped"):
        return {"allow": True}
    dom = state.get("domSide")
    if dom not in ("CE", "PE"):
        # No clean dominant side at trip — keep entries blocked rather
        # than guess; the user can manually resume tomorrow.
        return {"allow": False,
                "reason": "day-peak lock tripped; dominant side unknown"}
    opposite = "PE" if dom == "CE" else "CE"
    captured = state.get("niftyChgPctAtTrip")
    current = await _nifty_change_pct()
    if current is None or captured is None:
        return {"allow": False,
                "reason": "day-peak lock tripped; NIFTY quote unavailable"}
    # Re-allow only when the change is on the opposite side of zero from
    # what we locked in — AND has moved at least the fights-index
    # threshold off zero in that opposite direction.
    flipped = (
        (dom == "CE" and current < -NIFTY_FLIP_THRESHOLD_PCT)
        or (dom == "PE" and current > NIFTY_FLIP_THRESHOLD_PCT)
    )
    if not flipped:
        return {
            "allow": False,
            "reason": (f"day-peak lock tripped; awaiting NIFTY reversal "
                       f"(at trip {captured:+.2f}%, now {current:+.2f}%, "
                       f"need {('<' if dom == 'CE' else '>')}{NIFTY_FLIP_THRESHOLD_PCT}%)")
        }
    return {
        "allow": True,
        "only_side": opposite,
        "reason": (f"day-peak lock tripped but NIFTY flipped "
                   f"{captured:+.2f}% → {current:+.2f}% — opposite-side "
                   f"({opposite}) entries re-allowed"),
    }
