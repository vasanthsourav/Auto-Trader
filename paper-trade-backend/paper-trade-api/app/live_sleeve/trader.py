"""Live trader — the isolated real-money decision layer.

`mirror(uid, candidate)` is called when the paper engine places a fully
disciplined trade (all entry gates passed). If the user's live sleeve is ON and
the sleeve's own caps allow it, it places the SAME trade for REAL on that user's
account — sized to real funds + the per-trade risk cap. When the sleeve is OFF
(default) it is a complete no-op, so paper behaves byte-for-byte as before.

Isolation guarantees:
  * Never calls paper_broker / spread_broker / auto_trader.
  * Binds the user's OWN Samco session for the order (never the shared service
    quote-session) so a real order can only ever hit that user's account.
  * Its capital, caps, goals, book and P&L are the sleeve's own.
"""
from __future__ import annotations

import os
import time as _time
from typing import Any

import structlog

from app.services import exit_experiment as _exit_exp

from app.services import samco3, samco_auth
from app.live_execution import config as live_config
from . import settings as live_settings, book, execute, session_health, market_hours

log = structlog.get_logger("live_trader")

# Don't trade real money on a near-empty account — leave a buffer.
MIN_FUNDS_INR = 500.0


async def preflight(uid: str) -> dict[str, Any]:
    """Everything that must hold before a real order — checked in one place so
    status() and mirror() agree. Returns {ok, reason, settings, funds}."""
    s = await live_settings.get(uid)
    if not s["enabled"]:
        return {"ok": False, "reason": "live sleeve OFF (kill switch)", "settings": s}
    if not live_config.master_enabled():
        return {"ok": False, "reason": "server master switch OFF", "settings": s}

    # The user's OWN trading session must exist (orders hit THEIR account).
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"ok": False, "reason": "no Samco session for this account — log in",
                "settings": s}

    # Daily order cap.
    n = await book.orders_today(uid)
    if n >= s["maxOrdersPerDay"]:
        return {"ok": False, "reason": f"daily order cap reached ({n}/{s['maxOrdersPerDay']})",
                "settings": s}

    # Circuit breaker: N consecutive losing trades TODAY halts new entries for
    # the rest of the day (catches death-by-a-thousand-cuts before the day-loss
    # cap). Open positions are NOT touched — they ride their SL/target/trailing.
    mcl = int(s.get("maxConsecutiveLosses") or 0)
    if mcl > 0:
        streak = await book.consecutive_losses_today(uid)
        if streak >= mcl:
            return {"ok": False, "settings": s, "reason": (
                f"circuit breaker tripped — {streak} losses in a row today "
                f"(cap {mcl}); new entries halted for the day")}

    # Real funds + real day P&L (isolated, from the account itself). A 401 here
    # means the trading session has lost order scope (Samco expires it / a login
    # elsewhere invalidated it) — surface that as a clear reconnect prompt
    # instead of letting a real order fail mid-flight.
    prev = _bind_own(uid, own)
    try:
        funds = await samco3.account_summary(s["fundSegment"])
        pnl = await samco3.funds_pnl(s["fundSegment"])
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "settings": s, "reason": (
            "trading session expired — re-login to your Samco account (and don't "
            "sign into Samco elsewhere; one live session per account). "
            f"[{str(e)[:60]}]")}
    finally:
        _restore(prev)
    avl = float(funds.get("avlToTrade") or 0)      # total (cash + collateral) — spreads use margin
    cash = float(funds.get("cashBal") or 0)        # spendable cash — option BUYS need this
    if avl < MIN_FUNDS_INR:
        return {"ok": False, "reason": f"insufficient real funds (₹{avl:,.0f})",
                "settings": s, "funds": avl, "cash": cash}

    # REAL day P&L from OUR OWN BOOK, not the broker's funds_pnl (2026-07-16).
    # `funds_pnl` returns relPnL=0 / unRelPnL=0 for EVERY segment (verified on
    # AB10001: EQUITY, DERIVATIVES and COMMODITY all zero while the account was
    # genuinely −₹6,232 on the day). So this gate was comparing 0 to the cap on
    # every tick — the day-loss cap could NEVER fire and the account's single
    # most important real-money protection was decorative. `pnl.py` is the
    # canonical book; the broker's number is kept only as a fallback.
    day_pnl = await _real_day_pnl(uid)
    if day_pnl is None:
        day_pnl = float(pnl.get("relPnL") or 0) + float(pnl.get("unRelPnL") or 0)
    if day_pnl <= -abs(s["dayLossCapInr"]):
        return {"ok": False, "reason": (
            f"day loss cap hit (₹{day_pnl:,.0f} ≤ −₹{s['dayLossCapInr']:,.0f}) — halted"),
            "settings": s, "funds": avl, "cash": cash, "dayPnl": day_pnl}
    if s["dayProfitLockInr"] and day_pnl >= abs(s["dayProfitLockInr"]):
        return {"ok": False, "reason": (
            f"day profit lock hit (₹{day_pnl:,.0f} ≥ ₹{s['dayProfitLockInr']:,.0f}) — banked"),
            "settings": s, "funds": avl, "cash": cash, "dayPnl": day_pnl}

    return {"ok": True, "reason": "clear", "settings": s, "funds": avl,
            "cash": cash, "dayPnl": day_pnl}


async def _real_day_pnl_split(uid: str) -> tuple[float, float] | None:
    """(realised_today, open_MTM) for REAL money, IST day. See _real_day_pnl.

    Sourced from the BROKER's NET day P&L (Samco ``dysPnL``) so it matches the
    Samco app to the rupee (2026-07-27 reconciliation):
      realised  = Σ dysPnL over squared-off (netQty==0) rows  → NET of charges
      open MTM  = Σ dysPnL over open rows                     → today-only mark
    Σ of the two == res.daysPnL == res.totPnL == the app's "Today's P&L".
    Previously realised came from our OWN book (GROSS — it ignored brokerage/STT/
    GST, understating the day loss by the charges, ~₹300/day) and open MTM summed
    per-position ``totPnL`` (lifetime, wrong on carried positions). We fall back to
    the own-book realised ONLY if the broker positions call fails, so the daily
    loss cap always has a number to enforce."""
    try:
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZI
        from app.services import pnl as _pnl_svc
        today = _dt.now(_ZI("Asia/Kolkata")).date().isoformat()
        realised: float | None = None
        unreal = 0.0
        prev = None
        try:
            own = await samco_auth.get_token_for(uid)
            if own:
                prev = _bind_own(uid, own)
                bp = await samco3.positions()
                unreal = sum(float(p.get("dayPnl") or 0) for p in (bp.get("positions") or []))
                realised = float(bp.get("dayRealised") or 0.0)
        except Exception:  # noqa: BLE001 — broker unreadable ⇒ own-book fallback below
            pass
        finally:
            if prev is not None:
                _restore(prev)
        if realised is None:
            # Broker positions unreadable → our own-book realised (GROSS, best-effort).
            realised = 0.0
            for r in await _pnl_svc.closed_pnl_by_day(uid, book="live"):
                if str(r.get("date")) == today:
                    realised = float(r.get("pnl") or 0)
                    break
        return realised, unreal
    except Exception as e:  # noqa: BLE001
        log.warning("real_day_pnl_failed", uid=uid, err=str(e)[:120])
        return None


async def _real_day_pnl(uid: str) -> float | None:
    """Today's REAL money P&L (IST day) = realised from OUR book + open MTM.

    The broker's `funds_pnl` reports relPnL/unRelPnL as 0.0 on every segment, so
    it cannot back a day-loss cap (2026-07-16). `pnl.py` is the canonical book
    ([[debug-rule-permanent-fixes]]: all money math goes through it). Open MTM is
    included so a big UNREALISED loss halts new entries too — waiting for it to
    be realised is exactly when the cap is needed most.

    Returns None only when the book itself can't be read, so the caller can fall
    back rather than treat "unknown" as "zero loss".
    """
    split = await _real_day_pnl_split(uid)
    return None if split is None else (split[0] + split[1])


def _bind_own(uid: str, own_sid: str) -> tuple:
    """Bind the user's OWN session for an order, returning the prior global
    session so we can restore it (the paper engine shares this global)."""
    prev = samco3.current_session()
    samco3.set_session(uid, own_sid)
    return prev


def _restore(prev: tuple) -> None:
    samco3.set_session(*prev)


# How many concurrent live positions the mirror aims to hold (user 2026-07-30).
# The mirror is reactive — it takes whatever PAPER fired first — so without a
# per-position budget the first expensive contract of the day consumes the whole
# account and every later mirror dies on margin. Set 1 (or 0) to restore the old
# first-come-first-served behaviour.
LIVE_TARGET_POSITIONS = int(os.getenv("ITB_LIVE_TARGET_POSITIONS", "3"))
# Headroom on the fair-share figure. Contracts never divide evenly into the
# balance: with ₹23,387 and a 3-slot target the exact share is ₹7,796, which
# would refuse a ₹7,890 NIFTY by 1.2% and leave the money idle. 1.25 lets a
# marginally-over contract through while still refusing a ₹22k one outright.
LIVE_SLOT_TOLERANCE = float(os.getenv("ITB_LIVE_SLOT_TOLERANCE", "1.25"))

# How long a tracked position must be CONTINUOUSLY absent from the broker before
# we believe it was closed elsewhere (2026-07-31). One missing read is a bad
# read; sustained absence is a real close. See the external-close block below.
EXTERNAL_CLOSE_CONFIRM_S = float(os.getenv("ITB_EXTERNAL_CLOSE_CONFIRM_S", "45"))

# Partial profit-booking on REAL positions (plan step 3, 2026-08-11).
# Measured MFE on the real book: 54.8% of trades reach +5%, 28.2% reach +10%;
# booking half at +5% banks the move most trades actually make while the runner
# keeps the tail, with its SL ratcheted to breakeven-plus so the trade can no
# longer finish net-negative. Engine-placed longs only: manual/adopted
# positions are the operator's to scale out of, and shorts profit the other way.
#
# SHIPPED DARK 11-Aug. Enabled 12-Aug on one paper session (20 PARTIAL_TARGET
# fires at +₹273 avg vs 23 fires in the previous ELEVEN days), then RETURNED TO
# DARK the same evening when the first real backtest contradicted it.
#
# Replaying 36,994 trades over 7.1M NIFTY 1-min option bars (Jan-2022) through
# THESE VERY FUNCTIONS, partial booking was the worst of the four settings
# tested and switching it off was the best:
#     partial +3%  -₹52.4/trade   +5%  -₹57.3   +10%  -₹51.8   OFF  -₹44.3
# "Off" also appears in four of the five best configurations, and the strongest
# out-of-sample result was 8% stop + NO partial + a wide 20/15 trail.
#
# That matches this book's oldest lesson — do not cut the right tail to buy a
# higher hit rate. It is NOT yet conclusive (one month, 20 sessions, in- and
# out-of-sample disagree in sign, entries unfiltered), which is exactly why the
# posture is dark rather than deleted: dark is the cheap side of an open
# question on real money. Re-enable only if the multi-month run reverses it.
LIVE_PARTIAL_BOOK = os.getenv("ITB_LIVE_PARTIAL_BOOK", "0") == "1"

# HARD CAP ON THE REAL-MONEY STOP (2026-08-14).
#
# Live geometry is resolved independently of the paper monitor's generator map:
# live_settings -> user profile -> a hardcoded 30 default. That default, and any
# profile carrying 30, produces a stop WIDER than the best outcome these setups
# have ever produced — and unlike the paper book, LIVE_PARTIAL_BOOK is off, so
# nothing banks a winner on the way up to pay for it.
#
# On the paper book that exact combination (a wide stop with its harvester
# switched off) produced 13 stop-outs averaging -Rs 10,608 EACH in 14 days, plus
# 30 positions that never stopped at all. AB10003's profile still carries 30;
# only its sleeve being off kept that off real money.
#
# This caps, never widens: an account that has deliberately set a TIGHTER stop
# keeps it. Raise ITB_LIVE_MAX_SL_PCT to permit a wider one, deliberately and
# visibly, rather than inheriting it from a forgotten default.
LIVE_MAX_SL_PCT = float(os.getenv("ITB_LIVE_MAX_SL_PCT", "15"))

# How far a streamed price may sit from the broker's fill before it is treated
# as suspect and re-read from the authoritative REST quote.
#
# DERIVED FROM THE GEOMETRY, not picked round. The book's normal operating band
# is the stop at -8% to the ladder's first rung at +25%, so 35% leaves every
# ordinary tick on the fast path and pays for verification only outside it.
#
# 60% was tried first and was too loose: MARUTI's bad price on 2026-08-17 sat
# 55.9% above its fill and would have sailed through unchecked. All three of
# that morning's errors (55.9%, 149%, 619%) are caught at 35%.
#
# Verifying beyond the band is a feature rather than a cost: a position that has
# genuinely run past +35% is about to have a ladder rung locked against it, and
# confirming the price before moving a real stop is exactly when it is worth the
# extra call.
VERIFY_DEVIATION = float(os.getenv("ITB_PRICE_VERIFY_DEVIATION", "0.35"))

# ── EXIT RETRY CIRCUIT BREAKER (2026-08-17) ─────────────────────────────────
#
# The exit monitor runs every second and, by design, retries an unconfirmed
# square-off on the next tick — correct when a sell fails transiently, because
# the position is still open and still needs managing.
#
# It is wrong when the broker's answer will never change. NAUKRI's exit was
# rejected for "Required margin exceeds available margin" and the loop re-fired
# it every second: 60+ rejected orders in 90 seconds against the broker, none of
# which could ever succeed, while the position stayed open and unprotected.
#
# So a repeatedly-refused exit backs off instead of hammering: after
# EXIT_FAIL_ALERT_AT consecutive failures the position is escalated loudly, and
# retries space out geometrically to a cap. A refusal the broker keeps repeating
# is an operator problem — margin, a blocked contract, a wrong product — and no
# amount of resending fixes it.
# ── BROKER PRICE SNAPSHOT (2026-08-17) ──────────────────────────────────────
#
# The exit monitor already pulls the broker's full position payload every
# second — per-position ltp, pnl and dayPnl, plus the day totals — and used to
# throw the prices away. The portal then had a choice between a 1s arya price
# that was sometimes wrong and a 20s broker price that was always right.
#
# Neither was necessary. Caching what the exit loop already fetched gives the
# fast poll BROKER-TRUTH numbers at one-second freshness for no extra API call.
# That is what makes the positions table live again without reintroducing the
# interpolation that fabricated -Rs 33,730 this morning: the numbers move every
# second because they are re-fetched every second, not because they are guessed
# between fetches.
_broker_snap: dict[str, dict[str, Any]] = {}     # uid -> {ts, by_sym, daysPnL, dayRealised}
# uid -> (suppressed_since_last_log, last_log_ts) for the exit-tick skip above.
_snap_fail: dict[str, tuple[int, float]] = {}
_tick_skip_log: dict[str, tuple[int, float]] = {}

# ── AUTOMATIC REAL-MONEY EXITS: OFF BY OPERATOR DIRECTIVE (2026-08-20) ──────
#
# "dont square off anything for real trade". While this is 0 the engine will
# not close a real position for ANY of its own reasons — SL, target, trail,
# ladder, partial book, stale-position sweep. The operator's own actions still
# work: the Exit button (exit_position) and Exit-all (exit_all) are deliberate
# instructions, not the engine acting on its own, and taking those away would
# leave no way to get flat at all.
#
# BE CLEAR ABOUT WHAT THIS COSTS. Real positions now run with NO stop loss.
# The stop is still computed, still displayed, still recorded — it simply will
# not fire. Every suppressed exit is logged at WARNING with the level that
# would have fired, so the unmanaged risk is visible rather than implied.
LIVE_AUTO_EXIT = os.getenv("ITB_LIVE_AUTO_EXIT", "1") == "1"
# (uid, sym) -> last time we said so. KEYED BY ACCOUNT TOO (2026-08-24): the
# throttle was per SYMBOL across every account, so when two accounts held the
# same contract — AB10002 and AB10001 both held LT26AUG4100CE today — only one
# of them was ever reported and the other ran unmanaged and unmentioned.
_auto_exit_log: dict[tuple[str, str], float] = {}


def _auto_exit_blocked(uid: str, sym: str, reason: str,
                       *, sleeve_off: bool | None = None, **kw: Any) -> bool:
    """True when the engine must NOT close this real position on its own.

    Throttled to once per minute per (account, symbol): the exit loop runs every
    second and would otherwise write 3,600 identical lines an hour per position,
    which buries the very fact it is trying to report.

    `sleeve_off` is PASSED IN, not read here. The exit loop already fetches this
    account's live settings once per tick; re-reading them per position per
    second would be a DB round-trip per position per second for an answer that
    cannot have changed in between. ``None`` means "the caller does not know",
    which blocks nothing — the env flag and the portal lock still apply.
    """
    # THE PORTAL LOCK IS CHECKED AT RUNTIME, the env flag at import. The lock
    # is a button a human presses mid-session, so reading it from a file each
    # tick (1s cache) is what makes it take effect without a restart.
    _why = None
    if not LIVE_AUTO_EXIT:
        _why = "ITB_LIVE_AUTO_EXIT=0"
    else:
        try:
            from app.live_sleeve import freeze as _frz
            if _frz.is_frozen():
                _why = "admin portal locked (REAL_FROZEN)"
        except Exception:  # noqa: BLE001 — never let this wedge an exit
            _why = None
        # OFF MEANS OFF, PER ACCOUNT (2026-08-24, operator directive). Full
        # reasoning in the block above the adopted-position guard in
        # exit_monitor. Checked after the lock so the broader, global cause is
        # the one reported when both are in force.
        if _why is None and sleeve_off:
            _why = "live sleeve OFF for this account"
    if _why is None:
        return False
    import time as _t_ax
    _n = _t_ax.time()
    if _n - _auto_exit_log.get((uid, sym), 0.0) > 60:
        _auto_exit_log[(uid, sym)] = _n
        log.warning("LIVE_AUTO_EXIT_SUPPRESSED", uid=uid, sym=sym,
                    would_have_exited_for=reason, why=_why, **kw,
                    detail=f"{_why} — the engine is not squaring off real "
                           "positions. This one is running WITHOUT a stop "
                           "until that is reversed or it is closed by hand.")
    return True
# sym -> last arya price used because the broker payload had no leg for it.
# Observability only: which real-money decisions still ride on the flaky feed.
_arya_px_used: dict[str, float] = {}
# sym -> the replica price we DECLINED to exit on because the broker had no
# quote for that leg. Observability for how often the deferral actually bites.
_uncorroborated: dict[str, float] = {}


def _tick_skip(uid: str, why: str, **kw: Any) -> None:
    """Say — once per 30s per account — that an exit tick did nothing.

    EVERY EARLY RETURN IN exit_monitor USED TO BE SILENT (2026-08-20). The loop
    runs once a second on real money and returns a reason dict that nobody
    reads, so an account whose stops were not being evaluated at all looked
    exactly like an account with nothing to do. The first visible symptom was a
    wrong LTP on a screen — because the same early return also skips publishing
    the broker snapshot the fast poll prices positions from.

    Throttled so a persistent condition cannot flood the log; the first
    occurrence always speaks, and the suppressed count rides along."""
    import time as _t_s
    _n = _t_s.time()
    cnt, last = _tick_skip_log.get(uid, (0, 0.0))
    cnt += 1
    if _n - last > 30:
        _tick_skip_log[uid] = (0, _n)
        log.error("EXIT_TICK_DID_NOTHING", uid=uid, why=why,
                  suppressed=cnt - 1, **kw)
    else:
        _tick_skip_log[uid] = (cnt, last)
BROKER_SNAP_STALE_S = float(os.getenv("ITB_BROKER_SNAP_STALE_S", "8"))


def broker_snapshot(uid: str) -> dict[str, Any] | None:
    """The most recent broker payload for `uid`, or None if too old to trust.

    Used by callers that must ACT (exits). Display callers want
    `broker_snapshot_any` — see why below."""
    import time as _t
    snap = _broker_snap.get(uid)
    if not snap:
        return None
    if _t.time() - float(snap.get("ts") or 0) > BROKER_SNAP_STALE_S:
        return None
    return snap


def broker_snapshot_any(uid: str) -> tuple[dict[str, Any] | None, float]:
    """(snapshot, age_seconds) with NO freshness cut-off — for DISPLAY only.

    A STALE REAL PRICE BEATS A FRESH WRONG ONE (2026-08-20). The panel served
    `broker_snapshot()` and fell back to arya the moment it aged past 8s. That
    was fine when arya was healthy. It is not now: the replica's upstream drops
    every 2-3s, so a token that misses a tick simply keeps its old value —
    SENSEX2682077600CE sat frozen at 60.05 while the broker moved 68.15 → 64.30
    → 63.20. Reported as "i am getting old LTP for sensex in real trade".
    
    And the snapshot ages out routinely now: the samco3 limiter is saturated
    (waits of up to 3.98s were measured), so a per-account refresh can easily
    miss an 8-second window.

    So the fallback order is inverted for display: the broker's last real price
    first — carrying its age so the caller can say so — and arya only for a leg
    the broker has never quoted. The exit engine is deliberately NOT changed;
    it must act on a fresh price or defer.
    """
    import time as _t
    snap = _broker_snap.get(uid)
    if not snap:
        return None, 0.0
    return snap, max(0.0, _t.time() - float(snap.get("ts") or 0))


def _publish_broker_snap(uid: str, bpos: dict[str, Any]) -> None:
    """Cache one account's broker position payload for the 1s display poll.

    Extracted 2026-08-25 so the HANDS-OFF path can publish it too. It used to
    live inline in the exit loop, AFTER the early return for an account whose
    every row is hands-off — so such an account never got a snapshot at all and
    its panel fell back to arya alone. With arya's upstream dropping every 2-3s
    that is a frozen number: AB10002's LT26AUG4100CE showed 3.95 all morning
    while the broker had it at 2.00, understating the row by Rs 1,024. Reported
    as "L&T value is not streaming".
    """
    try:
        import time as _t_snap
        _now_snap = _t_snap.time()
        _prev_snap = _broker_snap.get(uid) or {}
        _broker_snap[uid] = {
            "ts": _now_snap,
            "by_sym": {str(_p.get("sym")): _p
                       for _p in (bpos.get("positions") or [])},
            "daysPnL": bpos.get("daysPnL"),
            "dayRealised": bpos.get("dayRealised"),
        }
        # Throttled proof that the fast poll is being fed. Module state cannot
        # be read from outside this process — a lesson this codebase has now
        # paid for three times in one day — so it is asserted in the log
        # instead of assumed.
        if _now_snap - float(_prev_snap.get("logged") or 0) > 60:
            _broker_snap[uid]["logged"] = _now_snap
            log.info("broker_snapshot_published", uid=uid,
                     positions=len(_broker_snap[uid]["by_sym"]),
                     days_pnl=bpos.get("daysPnL"),
                     detail="fast poll now serves broker ltp/P&L")
        else:
            _broker_snap[uid]["logged"] = _prev_snap.get("logged")
    except Exception:  # noqa: BLE001 — a cache write must never break an exit
        pass


EXIT_FAIL_ALERT_AT = int(os.getenv("ITB_EXIT_FAIL_ALERT_AT", "3"))
EXIT_BACKOFF_CAP_S = float(os.getenv("ITB_EXIT_BACKOFF_CAP_S", "60"))
_exit_fail: dict[int, tuple[int, float]] = {}   # pos_id -> (consecutive, next_try_ts)

# AN ACCEPTED-BUT-UNFILLED EXIT IS ALREADY WORKING — DO NOT SEND ANOTHER.
#
# This is the deadlock that trapped AUBANK on 17-Aug, and it was self-inflicted:
# a resting exit order RESERVES MARGIN while it waits. So the sequence was
#   1. exit accepted -> sits pending, unfilled, holding margin
#   2. next tick -> a second exit is rejected, "margin exceeds available"
#   3. repeat, every rejection queued behind our own resting order
# and the account showed DERIVATIVES netCash 0.00 with nothing apparently open.
# The operator finally cleared it by cancelling the resting order by hand.
#
# There is no cancel-order call in this codebase, so the safe move is to stop
# ADDING to the pile: once an exit is accepted we wait for it to fill, checking
# each tick, and escalate to a human rather than stacking another reservation.
_exit_pending: dict[int, tuple[str, float]] = {}   # pos_id -> (ord_num, placed_ts)
EXIT_PENDING_ALERT_S = float(os.getenv("ITB_EXIT_PENDING_ALERT_S", "45"))


def _exit_blocked(pos_id: int) -> tuple[bool, int]:
    """(should_skip_this_tick, consecutive_failures)."""
    import time as _t
    n, nxt = _exit_fail.get(int(pos_id), (0, 0.0))
    return (_t.time() < nxt, n)


def _exit_failed(pos_id: int) -> int:
    """Record a refused exit; return the new consecutive count."""
    import time as _t
    n, _ = _exit_fail.get(int(pos_id), (0, 0.0))
    n += 1
    # 1s, 2s, 4s, 8s ... capped. The first failure still retries promptly,
    # because a genuinely transient reject should not cost a minute.
    delay = min(EXIT_BACKOFF_CAP_S, float(2 ** max(0, n - 1)))
    _exit_fail[int(pos_id)] = (n, _t.time() + delay)
    return n


def _exit_succeeded(pos_id: int) -> None:
    _exit_fail.pop(int(pos_id), None)


def _capped_sl_pct(pct: float, *, where: str, uid: str = "") -> float:
    """Clamp a resolved live stop to LIVE_MAX_SL_PCT, loudly."""
    if pct > LIVE_MAX_SL_PCT:
        log.warning("live_sl_pct_capped", uid=uid, site=where,
                    requested_sl_pct=pct, applied_sl_pct=LIVE_MAX_SL_PCT,
                    detail="real-money stop wider than the cap — inherited from "
                           "a profile or the hardcoded default, not chosen here")
        return LIVE_MAX_SL_PCT
    return pct
LIVE_PARTIAL_AT_PCT = float(os.getenv("ITB_LIVE_PARTIAL_AT_PCT", "5"))
LIVE_PARTIAL_FRACTION = float(os.getenv("ITB_LIVE_PARTIAL_FRACTION", "0.5"))


def _partial_book_qty(sym: str, qty: int, exchange: str | None) -> int:
    """Tranche size in the position's own qty unit, respecting LOT boundaries.

    MCX/MFO store qty in LOTS (see execute.units_for) so any integer split is
    tradable; NFO/BFO store UNITS, so the tranche must be a lot multiple and
    BOTH halves must stay >= 1 lot. Returns 0 when the position cannot split —
    including when the lot size is unknown: guessing a lot on a real order is
    how a valid position gets a broker reject loop, so refuse and log instead.
    """
    if (exchange or "").upper() in ("MCX", "MFO"):
        tranche = int(qty * LIVE_PARTIAL_FRACTION)
        return tranche if 1 <= tranche < qty else 0
    lot = execute.real_lot_for_sym(sym) or 0
    if lot < 1:
        return 0
    lots_total = qty // lot
    tranche = int(lots_total * LIVE_PARTIAL_FRACTION) * lot
    return tranche if tranche >= lot and (qty - tranche) >= lot else 0
# (uid, sym) -> monotonic-ish timestamp of the FIRST consecutive miss. Cleared the
# moment the broker reports the position again, so only unbroken absence counts.
_flat_since: dict[tuple[str, str], float] = {}

# (uid, sym) -> (expected qty after a partial booking, when it was placed).
# The broker's positions read lags our tranche sell by a few seconds; without
# this, reconcile's qty sync would see broker=FULL vs tracked=HALF and "restore"
# the tracked row upward — and a stop firing in that window would then sell the
# full qty against a half-sized holding, i.e. open an accidental SHORT. While
# the marker is fresh, a mismatched broker qty is treated as lag, not truth.
_partial_pending: dict[tuple[str, str], tuple[int, float]] = {}
PARTIAL_SYNC_GRACE_S = 180.0


async def _slot_budget(uid: str, funds: float) -> float | None:
    """Rupee ceiling for ONE mirrored position, or None when budgeting is off.

    Divides the funds still available by the slots still unfilled, so the
    ceiling rises naturally as the day progresses: with 3 targeted and 2 already
    open, the last slot may use everything that's left."""
    if LIVE_TARGET_POSITIONS <= 1 or funds <= 0:
        return None
    try:
        open_n = len(await book.open_live_positions(uid))
    except Exception as e:  # noqa: BLE001 — a lookup hiccup must not block a fire
        log.warning("slot_budget_open_count_failed", uid=uid, err=str(e)[:120])
        open_n = 0
    slots_left = max(1, LIVE_TARGET_POSITIONS - open_n)
    return (funds / slots_left) * LIVE_SLOT_TOLERANCE


async def mirror(uid: str, candidate: dict[str, Any],
                 strategy: str | None = None) -> dict[str, Any]:
    """Place `candidate` for REAL if the sleeve is on and caps allow. No-op
    (returns skipped) otherwise. Safe to call from the paper path — it never
    alters paper state and swallows its own errors."""
    try:
        pre = await preflight(uid)
        if not pre["ok"]:
            return {"placed": False, "skipped": True, "reason": pre["reason"]}
        s = pre["settings"]
        own = await samco_auth.get_token_for(uid)
        prev = _bind_own(uid, own)
        budget = await _slot_budget(uid, float(pre["funds"] or 0))
        try:
            result = await execute.place_live(
                uid, candidate,
                per_trade_risk_inr=s["perTradeRiskInr"], avl_funds=pre["funds"],
                strategy=strategy, slot_budget_inr=budget)
        finally:
            _restore(prev)
        if result.get("ok"):
            log.warning("LIVE_MIRROR_PLACED", uid=uid, sym=candidate.get("symbol"),
                        ord_num=result.get("ordNum"), sizing=result.get("sizing"))
        else:
            log.info("live_mirror_skipped", uid=uid, sym=candidate.get("symbol"),
                     reason=result.get("reason"))
        return {"placed": bool(result.get("ok")), **result}
    except Exception as e:  # noqa: BLE001 — live must never break the paper path
        log.error("live_mirror_error", uid=uid, err=str(e)[:200])
        return {"placed": False, "error": str(e)[:200]}


async def mirror_spread(uid: str, spread: dict[str, Any], paper_lots: int,
                        strategy: str | None = None) -> dict[str, Any]:
    """Place a credit spread for REAL (multi-leg) if the sleeve is on and caps
    allow. No-op otherwise. Never raises into the paper path."""
    try:
        pre = await preflight(uid)
        if not pre["ok"]:
            return {"placed": False, "skipped": True, "reason": pre["reason"]}
        s = pre["settings"]
        own = await samco_auth.get_token_for(uid)
        prev = _bind_own(uid, own)
        try:
            result = await execute.place_spread_live(
                uid, spread, paper_lots,
                per_trade_risk_inr=s["perTradeRiskInr"], avl_funds=pre["funds"],
                strategy=strategy)
        finally:
            _restore(prev)
        if result.get("ok"):
            log.warning("LIVE_MIRROR_SPREAD_PLACED", uid=uid,
                        underlying=spread.get("underlying"), lots=result.get("lots"))
        return {"placed": bool(result.get("ok")), **result}
    except Exception as e:  # noqa: BLE001
        log.error("live_mirror_spread_error", uid=uid, err=str(e)[:200])
        return {"placed": False, "error": str(e)[:200]}


async def feed_integrity(uid: str) -> dict[str, Any]:
    """Cross-check the price we TRADE on against the broker's, per open position.

    On 2026-07-30 the local arya instance was frozen: `last` equalled `close` on
    both indices, and 59078_NFO priced at 654 while the contract really traded
    near 755 — a 13% error on a position held with real money, feeding the stop
    logic. Nothing caught it.

    The existing staleness check (samco3._arya_feed_stale) has two holes it
    cannot close on its own:
      • it polls ONE canary (NIFTY -21) and infers the whole feed from it, so
        per-contract drift is invisible;
      • on any error it sets stale=False — it FAILS OPEN and keeps trusting arya.

    This compares the two independent sources for the contracts actually at risk.
    Divergence beyond `tolerance_pct` means one of them is wrong, and the stop
    loop is running on the arya side. Read-only: it reports, never reroutes.
    """
    from app.services import samco3 as _s3
    tol = float(os.getenv("ITB_FEED_DIVERGENCE_PCT", "1.0"))
    out: dict[str, Any] = {"checked": 0, "diverged": 0, "tolerancePct": tol,
                           "rows": [], "canaryStale": None, "ok": True}
    # Stream health travels with the price check (2026-07-31). A wedged stream —
    # socket open, no ticks — is the exact failure that mispriced a live position
    # by 13% on 2026-07-30, so it must be visible, not inferred.
    try:
        from app.services.grpc import stream as _stream
        out["stream"] = _stream.stats()
    except Exception:  # noqa: BLE001
        out["stream"] = None
    try:
        out["canaryStale"] = await _s3._arya_feed_stale()
    except Exception:  # noqa: BLE001
        out["canaryStale"] = None

    own = await samco_auth.get_token_for(uid)
    if not own:
        return {**out, "reason": "no session"}
    prev = _bind_own(uid, own)
    try:
        positions = await book.open_live_positions(uid)
        if not positions:
            return {**out, "reason": "no open positions"}
        broker = {}
        try:
            bp = await _s3.positions()
            broker = {p.get("sym"): float(p.get("ltp") or 0)
                      for p in (bp.get("positions") or [])}
        except Exception as e:  # noqa: BLE001
            return {**out, "ok": False,
                    "reason": f"broker read failed: {str(e)[:90]}"}
        fresh: dict[str, float] = {}
        try:
            from config.config_context import config as _cfg
            if _cfg.arya.enabled:
                from app.services.grpc import grpc_client as _arya
                for q in await _arya.get_multi_quote(
                        [str(p["sym"]) for p in positions]):
                    tok, l = str(q.get("token") or ""), float(q.get("ltp") or 0)
                    if tok and l > 0:
                        fresh[tok] = l
        except Exception as e:  # noqa: BLE001
            return {**out, "ok": False, "reason": f"arya read failed: {str(e)[:90]}"}

        rows = []
        for p in positions:
            sym = str(p["sym"])
            a, b = fresh.get(sym), broker.get(sym)
            if not a or not b:
                rows.append({"sym": sym, "display": p.get("display"),
                             "arya": a, "broker": b, "diffPct": None,
                             "status": "unverifiable"})
                continue
            diff = (a - b) / b * 100.0
            rows.append({
                "sym": sym, "display": p.get("display"),
                "arya": round(a, 2), "broker": round(b, 2),
                "diffPct": round(diff, 2),
                "status": "diverged" if abs(diff) > tol else "agree",
            })
        out["rows"] = rows
        out["checked"] = sum(1 for r in rows if r["status"] != "unverifiable")
        out["diverged"] = sum(1 for r in rows if r["status"] == "diverged")
        out["ok"] = out["diverged"] == 0 and not out["canaryStale"]
        if out["diverged"]:
            log.warning("FEED_DIVERGENCE", uid=uid, diverged=out["diverged"],
                        rows=[r for r in rows if r["status"] == "diverged"])
    finally:
        _restore(prev)
    return out


async def ticks(uid: str) -> dict[str, Any]:
    """Prices ONLY, for the fast poll (user 2026-07-30: "the streaming in real
    trade is not rapid").

    `dashboard()` takes ~1.6s, and profiling showed almost none of that is
    price-related: samco3.positions() 470ms + the funds read dominate, with arya
    at ~300ms and our own position rows at 13ms. Polling that endpoint faster
    just queues requests — which is exactly what made the page hang when the
    live poll was dropped to 1s.

    So the fast path asks Samco for NOTHING. Open positions come from our own
    book (a 13ms DB read) and prices from arya in one batched RPC — ~315ms, so
    it comfortably sustains a 1s cadence. Funds, day P&L and the position list
    stay on the slower dashboard poll, because they don't move tick to tick.

    Entry/qty here are the TRACKED values — the same ones the exit monitor
    evaluates stops against — so what you watch is what will actually fire.
    """
    out: dict[str, Any] = {"success": True, "ticks": []}
    # Stream health rides along (2026-07-31). This endpoint is already polled
    # once a second, so it is the cheapest possible carrier for a heartbeat —
    # no extra request, and the UI can prove the feed is alive rather than the
    # user having to trust a static number on screen.
    try:
        from app.services.grpc import stream as _stream
        out["stream"] = _stream.stats()
    except Exception:  # noqa: BLE001
        out["stream"] = None
    try:
        positions = await book.open_live_positions(uid)
        if not positions:
            return out
        from config.config_context import config as _cfg
        if not _cfg.arya.enabled:
            return {**out, "reason": "arya disabled"}
        syms = [str(p["sym"]) for p in positions]
        fresh: dict[str, float] = {}
        # Streamed ticks first (see grpc/stream.py); RPC fills any gap.
        from app.services.grpc import stream as _stream
        # Per-uid owner: with several accounts polled at 1s, a shared key made
        # each account clobber the previous one's subscription every tick.
        _stream.subscribe(syms, owner=f"ticks:{uid}")
        for sym_ in syms:
            v = _stream.latest(sym_)
            if v:
                fresh[sym_] = v
        missing = [x for x in syms if x not in fresh]
        if missing:
            from app.services.grpc import grpc_client as _arya
            for q in await _arya.get_multi_quote(missing):
                tok, ltp = str(q.get("token") or ""), float(q.get("ltp") or 0)
                if tok and ltp > 0:
                    fresh[tok] = ltp
        # Goal envelope for the DERIVED stop/target below. `live_positions.sl`
        # and `.target` are deliberately NULL — execute.py leaves them unset so
        # the profile's slPct/targetPct govern off the ACTUAL fill (user
        # directive 2026-07-09). But this serializer returned those NULL columns
        # verbatim, so the portal and admin dashboard showed no SL and no target
        # on EVERY live position, including adopted manual trades, and the
        # SL/target editor had nothing to bind to. The stop was in fact set the
        # whole time — under `stop_price` (entry × 0.70) — just never surfaced.
        try:
            from app.repositories import users as _users_data
            _prof = await _users_data.get_profile(uid) or {}
        except Exception:  # noqa: BLE001 — fall back to the documented defaults
            _prof = {}
        _sl_pct = _capped_sl_pct(float(_prof.get("slPct") or 30.0),
                                 where="adopt", uid=uid)
        _tg_pct = float(_prof.get("targetPct") or 50.0)

        rows = []
        # BROKER TRUTH WHERE WE HAVE IT (2026-08-17). The exit monitor refreshes
        # this every second at no extra cost, so the fast poll can serve the
        # broker's own ltp and P&L instead of arya's — which on 17-Aug priced a
        # Rs 13.90 contract at Rs 100.00 and, once interpolated, put -Rs 33,730
        # on the card against the app's -Rs 614. arya remains the fallback for
        # anything the broker payload does not carry.
        _snap, _snap_age = broker_snapshot_any(uid)
        _snap = _snap or {}
        _bysym = _snap.get("by_sym") or {}
        for p in positions:
            sym = str(p["sym"])
            _b = _bysym.get(sym) or {}
            _b_ltp = float(_b.get("ltp") or 0)
            ltp = _b_ltp if _b_ltp > 0 else fresh.get(sym)
            if not ltp:
                continue
            entry = float(p.get("entry_price") or 0)
            qty = int(p.get("qty") or 0)
            units = execute.units_for(sym, qty, p.get("exchange"))
            # Precedence: an explicit per-position override, then the seeded
            # stop_price (adoption seeds this from current price when the
            # entry-derived stop is already breached), then the envelope.
            _sl_col = float(p["sl"]) if p.get("sl") else None
            _stop_col = float(p["stop_price"]) if p.get("stop_price") else None
            _sl_eff = _sl_col or _stop_col or (
                round(entry * (1 - _sl_pct / 100.0), 2) if entry > 0 else None)
            # A SEEDED stop_price IS NOT A RATCHET (2026-08-19).
            #
            # The UI shows max(sl, stopPrice), because a trail that has climbed
            # above the operator's floor is the level that would actually fire
            # and showing the lower number would understate the protection.
            # That rule assumes stopPrice is a RATCHET. It is not always one:
            # a fresh position is seeded with entry x 0.70, which for
            # TCS26AUG2260PE (entry 24.60) is 17.22 — so an operator who set
            # the stop to 15.00 saw the cell redraw at 17.22 and reported "i
            # cannot set the SL to 15". The write had succeeded every time.
            #
            # Every genuine ratchet locks profit and therefore sits ABOVE
            # entry: the trail floors at entry x (1 + floor%) and the ladder's
            # first rung is +10%. So a stop_price at or below entry alongside
            # an explicit operator SL is a leftover seed, not a level in force,
            # and it is withheld here rather than left for the UI to outrank
            # the instruction with. With no operator SL the seed is still the
            # governing stop and is published unchanged.
            _ratchet = (_stop_col if _stop_col is not None
                        and (_sl_col is None or _stop_col > entry) else None)
            _tg_eff = (float(p["target"]) if p.get("target")
                       else (round(entry * (1 + _tg_pct / 100.0), 2) if entry > 0 else None))
            rows.append({
                "sym": sym, "display": p.get("display"), "ltp": round(ltp, 2),
                "qty": qty, "entry": round(entry, 2),
                # THE COLUMN MUST AGREE WITH THE COLUMNS BESIDE IT (2026-08-18).
                #
                # The broker returns TWO P&Ls and they answer different
                # questions. `pnl` runs from the average entry; `dayPnl` runs
                # from YESTERDAY'S CLOSE, so on a carried position they diverge
                # sharply — NIFTY2681824300PE showed entry 39.20, ltp 38.45 and
                # dayPnl +240.50: a position visibly DOWN, displaying a gain,
                # because the day figure measured from a 36.60 close.
                #
                # This column sits between `entry` and `ltp`, so it owes the
                # reader (ltp - entry) x units and nothing else. Today's figure
                # is carried alongside for the card header, which must keep
                # matching the Samco app.
                "pnl": (round(float(_b.get("pnl")), 2)
                        if _b.get("pnl") is not None
                        else (round((ltp - entry) * units, 2) if entry > 0 else None)),
                "dayPnl": (round(float(_b.get("dayPnl")), 2)
                           if _b.get("dayPnl") is not None else None),
                "priceSource": (("broker" if _snap_age <= BROKER_SNAP_STALE_S
                                 else f"broker {_snap_age:.0f}s ago")
                                if _b_ltp > 0 else "arya"),
                "priceAgeS": round(_snap_age, 1) if _b_ltp > 0 else None,
                "sl": _sl_eff,
                "target": _tg_eff,
                "stopPrice": _ratchet,
                # So the UI can distinguish "you set this" from "the goal
                # envelope implies this" rather than presenting both as equal.
                "slSource": ("override" if _sl_col else
                             ("seeded" if _stop_col else "goal envelope")),
                "targetSource": "override" if p.get("target") else "goal envelope",
                "slPct": _sl_pct, "targetPct": _tg_pct,
            })
        out["ticks"] = rows
        # THE HEADER TRAVELS WITH THE ROWS (2026-08-18).
        #
        # The card's day P&L used to come from /positions on a 20s cycle while
        # these rows came from here every second, so the two drifted apart
        # between polls and the card looked wrong for most of every twenty
        # seconds. Shipping both in ONE payload means they can only ever
        # disagree if the broker disagrees with itself.
        #
        # `dayPnlInr` is the broker's daysPnL — realised on closed trades PLUS
        # the open book — which is why it does not equal the sum of the rows
        # below it, and why `dayRealised` is sent alongside so the UI can show
        # the decomposition instead of leaving the reader to guess.
        if _snap:
            out["dayPnlInr"] = _snap.get("daysPnL")
            out["dayRealised"] = _snap.get("dayRealised")
            out["snapAgeS"] = None
            try:
                import time as _t_age
                out["snapAgeS"] = round(_t_age.time() - float(_snap.get("ts") or 0), 1)
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001 — a price poll must never 500
        log.info("live_ticks_failed", uid=uid, err=str(e)[:120])
        out["success"] = False
        out["reason"] = str(e)[:160]
    return out


async def dashboard(uid: str) -> dict[str, Any]:
    """The REAL account view for live mode — funds, positions, day/total P&L,
    and live-goal progress, all read from the actual Samco account. Isolated
    from paper. Binds the user's OWN session for the reads."""
    s = await live_settings.get(uid)
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"connected": False, "reason": "no Samco session for this account",
                "settings": s}
    prev = _bind_own(uid, own)
    try:
        funds = await samco3.account_summary(s["fundSegment"])
        pos = await samco3.positions()
    except Exception as e:  # noqa: BLE001
        _restore(prev)
        msg = str(e)
        # DEGRADED != DISCONNECTED (2026-07-31). A single failed Samco call —
        # a portfolio read returning ok=False, a momentary 5xx — used to report
        # connected=False, and the UI answered with "Live account not connected,
        # re-login". Alarming and wrong: the session was valid the whole time and
        # positions were still being managed server-side.
        #
        # Only a missing session or a 401 is a real disconnect. Anything else is
        # a transient read failure: stay connected, flag `degraded` so the UI can
        # show its "reconnecting, showing last known data" banner, and keep the
        # last good numbers on screen instead of blanking the account.
        if "401" in msg:
            return {"connected": False, "settings": s, "reason": (
                "Your Samco trading session expired — sign in again to your "
                "Samco account (and don't sign into Samco elsewhere; one live "
                "session per account).")}
        log.info("live_dashboard_degraded", uid=uid, err=msg[:140])
        return {"connected": True, "degraded": True, "settings": s,
                "reason": "Couldn't refresh your live account just now — showing "
                          "the last known figures. Positions are still managed.",
                "positions": [], "recentOrders": [], "closedPositions": []}
    finally:
        _restore(prev)

    avl = float(funds.get("avlToTrade") or 0)
    net_cash = float(funds.get("netCash") or 0)
    cash_bal = float(funds.get("cashBal") or 0)          # REAL cash — needed to BUY options
    collateral = float(funds.get("mrgnAgnHolds") or 0)   # margin against pledged holdings
    # Show the SAME day P&L the cap enforces (2026-07-16) — the broker's daysPnL
    # reads 0 even on a −₹6k day, so the dashboard was reassuring the user while
    # the account bled. Fall back to the broker figure only if our book is
    # unreadable. The realised/open split is published EXPLICITLY: the UI used to
    # infer it as (total − today) vs (today), which is not realised-vs-unrealised
    # at all and mislabelled −₹6,232 of BOOKED losses as "unrealised".
    _split = await _real_day_pnl_split(uid)
    if _split is None:
        day_pnl = float(pos.get("daysPnL") or 0)
        day_realised = day_unreal = None
    else:
        day_realised, day_unreal = _split
        day_pnl = day_realised + day_unreal
    # TOTAL P&L = current EQUITY − starting capital (user 2026-07-17: "we started
    # with 40k, show the difference"). Equity = free cash + market value of open
    # positions, so money moving INTO a position doesn't change it (cash drops,
    # position value rises). Answers "how is my account doing vs what I put in",
    # and is stable as positions open/close. Starting capital = ITB_LIVE_START_CAPITAL
    # (default ₹40,000). Not lifetime realised, not open-MTM-only.
    import os as _os
    _start_cap = float(_os.getenv("ITB_LIVE_START_CAPITAL", "40000") or 40000)
    _open_val = sum(float(x.get("ltp") or 0) * int(x.get("qty") or 0)
                    for x in (pos.get("positions") or []) if int(x.get("qty") or 0) != 0)
    _equity = avl + _open_val
    # TOTAL P&L = the broker's OWN headline P&L (`totPnL` on the positions
    # response) — the EXACT number the Samco app shows (user 2026-07-21: "map to
    # the app"). It already sums today's REALISED (closed trades) + open MTM, so
    # it matches the app to the rupee. Summing only open positions missed the
    # realised part (app showed +7,446 while the card showed the −1,690 open-only
    # figure). Fall back to summing the broker's per-position pnl if the field is
    # missing. Never recompute from our tracked entry (drifts ~₹0.30/unit on
    # adopted trades). Lifetime "equity vs start" is published separately below.
    # ONE CHAIN: rows -> day -> total (2026-07-31, permanent fix).
    #
    # Total P&L kept disagreeing with the day tile because it was the broker's
    # `totPnL` — and on the positions endpoint `totPnL` IS `daysPnL`. It was
    # never a lifetime figure: it was TODAY wearing a "Total" label, drifting
    # only because the two were read a moment apart. Meanwhile our own book
    # summed to -Rs 33,481 all-time thanks to the phantom closes booked before
    # the sustained-absence fix, so that could not be the source either.
    #
    # Lifetime is now built from `live_day_truth` — the broker's own realised
    # figure snapshotted per day — plus TODAY's number as computed below. So
    # total and day can never contradict each other: today is a term inside
    # total, not a second opinion about it.
    _prior = 0.0
    try:
        from datetime import datetime as _dtt
        from zoneinfo import ZoneInfo as _ZIt
        _today_key = _dtt.now(_ZIt("Asia/Kolkata")).strftime("%Y-%m-%d")
        _tmap = await book.day_truth_map(uid)
        _prior = round(sum(v for k, v in _tmap.items() if k != _today_key), 2)
    except Exception as e:  # noqa: BLE001 — lifetime degrades to today, never breaks
        log.info("total_pnl_prior_days_unavailable", uid=uid, err=str(e)[:110])
    total_pnl = 0.0        # set below, once today's figure is final
    equity_vs_start = round(_equity - _start_cap, 2)   # lifetime — for the Perf tab
    total_realised = total_unreal = None   # set after the overlay, with today's final split
    open_mtm: float | None = None          # row-sum mark-to-average (display only)
    target = s.get("goalTargetInr")
    goal = None
    if target:
        # Progress = current account value (net cash) toward the live target.
        goal = {"targetInr": target, "currentInr": round(net_cash),
                "pct": round(min(100.0, max(0.0, net_cash / target * 100)), 1)}

    # Enrich each real position with the per-trade envelope (SL / target /
    # trailing stop) from the user's Goal & risk settings + our tracked entry —
    # so the UI shows SL & target per position, exactly like paper.
    from app.repositories import users as users_data
    prof = await users_data.get_profile(uid) or {}
    sl_pct = _capped_sl_pct(float(prof.get("slPct") or 30),
                            where="entry", uid=uid) / 100
    tgt_pct = float(prof.get("targetPct") or 50) / 100
    act_pct = float(prof.get("trailActivatePct") or 20) / 100   # trailing arms here
    buf_pct = float(prof.get("trailBufferPct") or 10) / 100
    flr_pct = float(prof.get("trailFloorPct") or 15) / 100
    # Segment-aware display (2026-07-16) — show the SL/target for THIS trade
    # type (MCX / index / stock), i.e. exactly what exit_monitor will enforce.
    from app.services import segment_prefs as _segp
    _seg_env: dict[str, tuple[float, float]] = {}

    async def _env_for(p: dict) -> tuple[float, float, float, float, float]:
        # Classify on the DISPLAY + exchange, never the bare `sym` token: a token
        # like 48291_NFO carries no underlying, so an index option would silently
        # take the STOCK envelope, and CRUDEOIL…CE needs the exchange to read MCX.
        # Same 5-tuple the exit_monitor uses, so the UI shows what actually fires.
        seg = _segp.classify(symbol=(p.get("display") or p.get("sym") or ""),
                             exchange=(p.get("exchange") or ""))
        if seg not in _seg_env:
            try:
                sp = await _segp.resolve(uid, seg)
                _seg_env[seg] = (float(sp["slPct"]) / 100, float(sp["targetPct"]) / 100,
                                 float(sp["trailActivatePct"]) / 100,
                                 float(sp["trailBufferPct"]) / 100,
                                 float(sp["trailFloorPct"]) / 100)
            except Exception:  # noqa: BLE001
                _seg_env[seg] = (sl_pct, tgt_pct, act_pct, buf_pct, flr_pct)
        # THE PANEL MUST SHOW WHAT THE ENGINE ENFORCES (2026-08-17).
        #
        # There are two of these resolvers: this one feeds the DISPLAY (the
        # stop, target and trail-arm the operator reads) and the one in the exit
        # loop decides when to sell. The flat-exit experiment was applied only to
        # the second, so the panel kept advertising the old envelope — a 6% trail
        # arm on NAUKRI while the engine had the percentage trail disabled and
        # the ratchet ladder governing from +13%.
        #
        # The operator then watched a position show ARMED, saw price cross that
        # level, and nothing happened — correctly, because the level on screen
        # was not a level the engine had ever been given. A panel that disagrees
        # with the engine about where the stop is, is worse than no panel.
        #
        # Row-scoped (2026-09-21): pass the tracked row so the panel applies the
        # package to exactly the positions the exit loop does — engine
        # bounce-news only. `_ADOPTED` is local to the exit loop and does not
        # exist here; the generator test alone already excludes manual rows,
        # whose generator is NULL.
        _exp = _exit_exp.live_geometry(p)
        if _exp is not None:
            _e_sl, _e_tg, _e_act = _exp
            return (_e_sl, _e_tg, _e_act, _seg_env[seg][3], _seg_env[seg][4])
        return _seg_env[seg]

    tracked = {p["sym"]: p for p in await book.open_live_positions(uid)}
    positions = pos.get("positions") or []
    # LIVE TICK OVERLAY (user 2026-07-30: "the slowness is persisting compared
    # with the Samco app"). The `ltp` on a portfolio row is a SNAPSHOT price that
    # Samco refreshes on its own cadence, and we additionally serve it from an 8s
    # cache (_ACCOUNT_TTL_S) — so the Positions tab could show a price ~10s+ old
    # while the Samco app, on their push stream, had already moved.
    #
    # qty / avgPrice / realised P&L must still come from the BROKER (it is the
    # only source of truth for what is actually held), but the PRICE and the
    # unrealised P&L derived from it are better taken from arya, which we are
    # already polling every second for the exit monitor. One batched RPC.
    # Best-effort: any failure leaves the broker's own numbers untouched.
    try:
        from config.config_context import config as _cfg
        if _cfg.arya.enabled and positions:
            from app.services.grpc import grpc_client as _arya
            _fresh = {}
            for _q in await _arya.get_multi_quote(
                    [str(x.get("sym")) for x in positions if x.get("sym")]):
                _tok, _l = str(_q.get("token") or ""), float(_q.get("ltp") or 0)
                if _tok and _l > 0:
                    _fresh[_tok] = _l
            for x in positions:
                _l = _fresh.get(str(x.get("sym")) or "")
                if not _l:
                    continue
                _stale = float(x.get("ltp") or 0)
                _avg = float(x.get("avgPrice") or 0)
                _q_ = int(x.get("qty") or 0)
                # THE BROKER'S PRICE WINS; arya ONLY FILLS A GAP (2026-08-20).
                #
                # This block used to overwrite the broker's own per-leg ltp with
                # arya's unconditionally, on the reasoning that arya is polled
                # every second and is therefore fresher. That held while arya
                # was healthy. It is not: its upstream drops every 2-3 seconds,
                # so a leg that misses a tick keeps its last value indefinitely
                # and the row shows a number the market left long ago —
                # SENSEX2682077600CE frozen at 60.05 while the broker moved
                # 68.15 -> 64.30 -> 63.20, and IEX26AUG122.5CE at 11.65 against
                # a real 1.87. Reported as "the admin dashboard is having LTP
                # value wrong".
                #
                # `positions()` already carries a real ltp per leg and is the
                # same figure the Samco app shows, so the row now agrees with
                # the header by construction instead of being reconciled to it
                # afterwards. arya still fills a leg the broker did not price,
                # and the disagreement is surfaced rather than silently
                # resolved — see ltpArya below.
                if _stale > 0:
                    x["ltpSource"] = "broker"
                    if abs(_l - _stale) / _stale > 0.02:
                        x["ltpArya"] = _l      # kept visible for diagnosis
                else:
                    x["ltp"] = _l
                    x["ltpSource"] = "arya"
                # Age of the tick this row is priced from, and the broker's own
                # per-position day P&L (2026-08-10). Both are DISPLAY fields.
                #
                # A thinly-traded contract can sit on a tick that is seconds old
                # while the broker snapshot has moved. The row then disagrees with
                # the header — which reads broker truth — and the card looks
                # broken. It is not: on 10-Aug an OIL contract showed 12.15 against
                # the broker's 12.40, so two rows summed to 425 under a correct
                # header of 775. Surfacing the age lets a lagging row LOOK lagging
                # instead of wrong, and `dayPnlBroker` gives the UI a figure that
                # always reconciles with the header if it prefers that.
                x["dayPnlBroker"] = x.get("dayPnl")   # kept for reconciliation only
                # The SET badge keys off this. /ticks sends it and /positions
                # did not, so the badge blinked out on every 20s structure poll
                # and an operator-set level looked like it had been forgotten.
                _row = tracked.get(str(x.get("sym")) or "") or {}
                x["slSource"] = ("override" if _row.get("sl")
                                 else ("seeded" if _row.get("stop_price") else "goal envelope"))
                x["targetSource"] = "override" if _row.get("target") else "goal envelope"
                if _stale > 0 and abs(_l - _stale) / _stale > 0.002:
                    x["ltpBroker"] = _stale        # keep the snapshot for diagnosis
                # Recompute unrealised from the fresh price. `pnl` on a broker row
                # is only as current as the price it was computed from.
                #
                # UNITS, not qty (fixed 2026-07-30, same day it was introduced):
                # for MCX the broker reports `qty` in LOTS, so P&L must multiply
                # by the ScripMaster lot — for NFO/BFO `qty` is already in units.
                # Getting this wrong showed CRUDEOILM (lot 10) at −₹115 when the
                # real loss was −₹1,154: a 10x understatement on a real position.
                # Same rule execute.py uses for its margin gate.
                # PRICE THE ROW OFF THE PRICE THE ROW SHOWS. This read `_l`
                # (arya) unconditionally, which was consistent only while the
                # display did too. Now that the broker's ltp wins, using `_l`
                # here would print a P&L that cannot be derived from the
                # numbers beside it — the exact complaint this column already
                # carries a comment about.
                _shown = float(x.get("ltp") or 0)
                if _avg > 0 and _q_ != 0 and _shown > 0:
                    _units = execute.units_for(str(x.get("sym") or ""), _q_,
                                               x.get("exchange"))
                    x["pnl"] = round((_shown - _avg) * _units, 2)
            # HEADER MUST EQUAL THE ROWS (2026-07-31). The tick overlay reprices
            # each position from arya, but the headline unrealised still came
            # from the broker split read moments earlier — so the card and the
            # table disagreed (485.00 vs 472.50) and looked like a P&L bug.
            # Recompute the aggregate from the SAME repriced rows, but only when
            # every open leg was repriced; a partial overlay would mix two
            # sources and be worse than either.
            _open_legs = [x for x in positions if int(x.get("qty") or 0) != 0]
            # "every leg repriced from the SAME source" — the point was never
            # that the source is arya, only that a partial overlay must not mix
            # two of them. Pinning the literal "arya" silently disabled this the
            # moment the broker started winning the column (2026-08-20).
            _srcs = {x.get("ltpSource") for x in _open_legs}
            if _open_legs and len(_srcs) == 1 and None not in _srcs:
                _unreal = round(sum(float(x.get("pnl") or 0) for x in _open_legs), 2)
                # Published SEPARATELY, and deliberately NOT folded into the day
                # figure (2026-08-06).
                #
                # The rows are marked to AVERAGE PRICE: (ltp - avg) x units. That
                # is open MTM — a true and useful number, but it is not today's
                # P&L for a contract that round-tripped during the session. On
                # 2026-08-06 AB10002 opened NIFTY2681124650CE, closed it at 09:50
                # for +1,127.75, and reopened it. The broker's per-position
                # `dayPnl` was +539.50 (the day's result for that symbol);
                # marking from the NEW average gave -308.75. Overwriting the
                # header with the row sum therefore reported the day as
                # -3,351.25 against the broker's -2,428.00 — a 923.25 gap, and
                # the day-loss cap was being enforced on the wrong number.
                #
                # The 2026-07-31 change that did this was fixing a real problem
                # (header and table disagreeing) but fixed it in the wrong
                # direction: it made the card self-consistent at the cost of
                # agreeing with the Samco app, which is the only figure the user
                # can check us against. Broker wins for the day header; the row
                # sum is exposed as openMtmInr so the table still has a total.
                open_mtm = _unreal
                # ONE SOURCE, ONE INSTANT (2026-08-10, user directive: "I want
                # them to update in sync, not separately").
                #
                # The rows are repriced from arya; the header was read from the
                # broker snapshot moments earlier. Two clocks on one card: a
                # thinly-traded contract could sit on a stale tick and the rows
                # would not sum to the header — which reads as a P&L bug every
                # time, and no amount of labelling fixes that. An earlier attempt
                # to mark the row "N seconds old" only explained the discrepancy
                # instead of removing it.
                #
                # So the header is recomputed from the SAME repriced rows in the
                # same pass. Realised still comes from the broker (it is the only
                # authority on what was booked); only the OPEN leg is re-derived,
                # and from exactly the prices the user is looking at.
                #
                # This is the 2026-07-31 behaviour deliberately restored, but
                # WITHOUT the bug that made it wrong then: `_unreal` now sums
                # per-position values computed on units and side, not a naive
                # mark-to-average, so a contract that round-tripped today no
                # longer double-counts its realised leg.
                # OPTION A — THE BROKER IS TRUTH, FOR ROWS *AND* HEADER
                # (2026-08-11, user directive after the admin panel and the Samco
                # app disagreed again).
                #
                # This line has flip-flopped twice. Re-deriving the header from
                # tick-priced rows made the CARD self-consistent but put it at
                # odds with the Samco app — the only figure the operator can
                # actually check us against. Taking the header from the broker
                # while rows stayed on ticks made rows not sum to the header.
                # Both goals are satisfiable only if BOTH legs come from one
                # source, so both now come from the broker:
                #
                #   header  day_pnl  = broker dayRealised + broker open dayPnl
                #                    = res.daysPnL = the app's "Today's P&L"
                #   rows    x["dayPnl"] = the broker's own per-position figure
                #
                # Cost, accepted deliberately: values refresh at the broker poll
                # cadence rather than on every 1s tick. A number that is a second
                # stale but correct beats one that is instant and wrong. The
                # tick-derived sum is still published as openMtmInr for the table,
                # and ltp stays tick-fresh so the price column keeps streaming.
                for _x in (positions or []):
                    if _x.get("dayPnlBroker") is not None:
                        _x["dayPnl"] = _x["dayPnlBroker"]
                if day_unreal is not None and abs(_unreal - float(day_unreal)) > 0.01:
                    log.info("live_header_broker_authoritative", uid=uid,
                             tick_derived=round(_unreal, 2), broker=float(day_unreal),
                             detail="rows and header both take the broker figure")
    except Exception as e:  # noqa: BLE001 — display must never break on the feed
        log.info("live_tick_overlay_failed", uid=uid, err=str(e)[:110])

    # Today is FINAL here (rows repriced, header reconciled), so lifetime is
    # simply the broker-authoritative prior days plus today. Single chain.
    total_pnl = round(_prior + day_pnl, 2)
    # COVERAGE (2026-08-03, permanent fix for "total doesn't match the app").
    # `_prior` sums only the days present in live_day_truth, so a traded day with
    # no row contributes Rs 0 and the total silently reads low. The snapshot cron
    # was added 07-30, so 07-08 → 07-29 (16 days, -Rs 26,362) were missing and the
    # total over-reported by exactly that. Today always matched the broker, which
    # is why only the lifetime figure looked wrong.
    #
    # Publishing coverage means a gap can never be silent again: if a day is
    # missing or estimated, the UI can say so instead of quietly under-reporting.
    # Never raises — a coverage failure must not take down the dashboard.
    try:
        pnl_coverage = await book.truth_coverage(uid)
    except Exception as e:  # noqa: BLE001
        log.info("pnl_coverage_failed", uid=uid, err=str(e)[:110])
        pnl_coverage = None
    total_realised = round(_prior + (day_realised or 0.0), 2)
    total_unreal = round(day_unreal or 0.0, 2)
    for pp in positions:
        lp = tracked.get(pp.get("sym"))
        if lp and float(lp.get("entry_price") or 0) > 0:
            e = float(lp["entry_price"])
            ltp = float(pp.get("ltp") or 0)
            pp["entry"] = round(e, 2)
            _sl_p, _tgt_p, _act_p, _buf_p, _flr_p = await _env_for(lp)
            # A per-position SL / target (operator-set on this trade) OVERRIDES
            # the segment % — show exactly what exit_monitor will enforce.
            pos_sl = float(lp.get("sl") or 0)
            pos_tg = float(lp.get("target") or 0)
            pp["sl"] = round(pos_sl if pos_sl > 0 else e * (1 - _sl_p), 2)
            pp["target"] = round(pos_tg if pos_tg > 0 else e * (1 + _tgt_p), 2)
            pp["trailStop"] = round(float(lp.get("stop_price") or 0), 2) or None
            pp["why"] = lp.get("why")               # WHY this trade was taken
            # Trailing SL / trailing target VISIBILITY — same as paper: show the
            # price at which trailing ARMS (entry + trailActivatePct), whether it's
            # active yet, and the profit-lock floor once it does.
            profit_pct = (ltp - e) / e if e > 0 and ltp > 0 else 0.0
            pp["trailActivatePct"] = round(_act_p * 100, 1)
            # An operator-set ARM PRICE wins over the envelope percentage
            # (2026-08-14). Both the displayed arm price and the "is it armed"
            # test read the same value, so an edit moves the badge as well as
            # the number — the mismatch that made editing the trail look broken.
            _arm_override = float(lp.get("trail_arm_price") or 0)
            # WHILE THE EXPERIMENT RUNS, THE LADDER IS THE TRAIL (2026-08-17).
            #
            # The percentage trail is disabled by an unreachable activation, and
            # rendering that literally put "arms 248,500" on screen — a number
            # with no meaning for a contract at 24.85. Show the price at which
            # the stop ACTUALLY steps up next: the ladder's first rung from
            # entry, or the following rung once one has been cleared. That is
            # the level the operator is looking for when they ask when the trail
            # engages.
            # live_ladder / live_active, NOT ladder / active (2026-09-10): the
            # package now runs on PAPER while real money stays on its configured
            # envelope. This is the DISPLAY, and it must show what the live exit
            # loop will actually enforce — advertising ladder rungs the real
            # engine is not running is the 2026-08-17 panel/engine divergence.
            # Row-scoped (2026-09-21): only engine bounce-news positions get the
            # ladder on real money, so only they may SHOW a rung. `lp` is the
            # tracked live row; manual rows (NULL generator) fall out here.
            _lad_now = _exit_exp.live_ladder(
                e, max(float(lp.get("peak_price") or e), ltp), lp)
            _next_rung = None
            if _exit_exp.live_row_in_scope(lp):
                _n = (_lad_now[2] if _lad_now else 0) + 1
                _next_rung = e * (1 + (_exit_exp.FIRST_TRIGGER_PCT
                                       + _exit_exp.RUNG_STEP_PCT * (_n - 1)) / 100)
            _arm_px = (_arm_override if _arm_override > 0
                       else (_next_rung if _next_rung else e * (1 + _act_p)))
            pp["trailArmsAt"] = round(_arm_px, 2)                # price trailing turns on
            pp["trailArmSource"] = ("override" if _arm_override > 0
                                    else "ladder" if _next_rung else "envelope")
            if _lad_now is not None:
                pp["ladderRung"] = _lad_now[2]
                pp["ladderStop"] = round(_lad_now[0], 2)
            pp["trailActive"] = bool(ltp >= _arm_px) if _arm_override > 0 \
                else bool(profit_pct >= _act_p)                  # is it on right now?
            pp["trailFloor"] = round(e * (1 + _flr_p), 2)        # min locked profit once armed
            pp["trailBufferPct"] = round(_buf_p * 100, 1)
            # The per-position trail %, so the operator can SEE and edit the
            # value actually in force (2026-08-14). Falls back to the resolved
            # envelope when the position carries no override, which is what the
            # monitor itself does — showing a blank here would invite setting a
            # trail that is already effectively set.
            _pos_trail = float(lp.get("trail_pct") or 0)
            pp["trailPct"] = round(_pos_trail * 100, 1) if 0 < _pos_trail <= 1 \
                else (round(_pos_trail, 1) if _pos_trail > 1
                      else round(_buf_p * 100, 1))
            # TRAILING TARGET (2026-07-24): once price runs PAST the fixed target
            # and the trailing stop takes over, the static target is stale — it
            # sits BELOW the price and even below the trailing SL, which reads as
            # nonsense (OIL: target ₹4.88 while LTP ₹5.35, SL ₹4.92). Ratchet the
            # displayed target UP with the peak (same forward gap above the peak as
            # target% is above the trail-arm), so it stays a meaningful level ahead
            # of the run. The EXIT is still the trailing stop — this only fixes the
            # display; the target never ratchets DOWN (uses peak, not ltp).
            if pp["trailActive"]:
                _peak = max(float(lp.get("peak_price") or e), ltp)
                _gap = max(_flr_p, _tgt_p - _act_p)              # forward room above peak
                pp["target"] = round(max(pp["target"], _peak * (1 + _gap)), 2)
                pp["targetTrailing"] = True

    # Live equity curve + daily P&L (2026-07-16 parity). Live mode used to
    # hard-code these empty, so the real-money book had no curve and no daily
    # record while paper had both. Built from the CANONICAL book-scoped P&L
    # (pnl.closed_pnl_by_day(book="live")) so it can never drift from the tiles.
    live_curve: list[dict[str, Any]] = []
    live_daily: list[dict[str, Any]] = []
    try:
        from app.services import pnl as _pnl
        by_day = await _pnl.closed_pnl_by_day(uid, book="live")
        # Curve runs from the true start (current funds − net realised) to today.
        base = round(avl - sum(float(d["pnl"]) for d in by_day), 2)
        run = base
        for d in by_day:
            run = round(run + float(d["pnl"]), 2)
            live_curve.append({"date": d["date"], "value": run})
            # `losses` must travel with `wins` (2026-07-31): dropping it made the
            # UI infer zero losses, so the live track record showed "100% win
            # rate (64W / 0L)" alongside a net of -Rs 36,889.
            live_daily.append({"date": d["date"], "pnl": round(float(d["pnl"]), 2),
                               "trades": d["trades"], "wins": d["wins"],
                               "losses": d.get("losses", 0)})
        # TODAY comes from the BROKER, not our book (2026-07-31). Until the
        # phantom-close fix above, a bad broker read could book a close that
        # never happened — on 2026-07-30 that made our book read -Rs 10,526 for
        # the day while the account itself was +Rs 2,106. The broker's own
        # daysPnL is authoritative for the live account, so today's cell uses it
        # and the calendar can no longer disagree with the headline tile.
        # History stays as booked; it is all we have.
        from datetime import datetime as _dtn
        from zoneinfo import ZoneInfo as _ZIn
        _today = _dtn.now(_ZIn("Asia/Kolkata")).strftime("%Y-%m-%d")
        # Broker-authoritative days override our booked sum (2026-07-31). Our
        # rows stay untouched and auditable; the track record just stops showing
        # a number the account never produced. Today's comes live from daysPnL,
        # earlier days from whatever was recorded at EOD.
        _truth = await book.day_truth_map(uid)
        _truth[_today] = round(day_pnl, 2)
        for _r in live_daily:
            _t = _truth.get(_r["date"])
            if _t is not None and abs(_r["pnl"] - _t) > 1:
                log.warning("live_daily_corrected", uid=uid, day=_r["date"],
                            booked=_r["pnl"], broker=_t)
                _r["bookedPnl"] = _r["pnl"]     # keep what we had, for diagnosis
                _r["pnl"] = _t
                _r["fromBroker"] = True
        _have = {x["date"] for x in live_daily}
        for _d, _t in _truth.items():
            if _d not in _have and abs(_t) > 0:
                live_daily.append({"date": _d, "pnl": _t, "trades": 0,
                                   "wins": 0, "losses": 0, "fromBroker": True})
        live_daily.sort(key=lambda x: x["date"])
    except Exception as e:  # noqa: BLE001 — never break the live dashboard
        log.debug("live_curve_skipped", err=str(e)[:120])

    return {
        "connected": True,
        "realFundsInr": round(avl),
        "netCashInr": round(net_cash),
        "cashInr": round(cash_bal),                 # spendable cash (option buys)
        "collateralInr": round(collateral),         # collateral margin (spreads)
        "canBuyOptions": cash_bal > 100,            # need real cash to buy premium
        "dayPnlInr": round(day_pnl, 2),
        # Day-loss budget (2026-07-30) in the SAME shape /api/summary returns for
        # paper, so one meter component serves both books. The cap was already
        # enforced in preflight — it just had no surface, so the day could run
        # through it unseen (paper closed -Rs 10,539 on 2026-07-30).
        "dayLossLock": {
            "enabled": float(s.get("dayLossCapInr") or 0) > 0,
            "maxLoss": float(s.get("dayLossCapInr") or 0),
            "total": round(day_pnl, 2),
            "headroom": (round(day_pnl + abs(float(s["dayLossCapInr"])), 2)
                         if float(s.get("dayLossCapInr") or 0) > 0 else None),
            "locked": bool(float(s.get("dayLossCapInr") or 0) > 0
                           and day_pnl <= -abs(float(s["dayLossCapInr"]))),
        },
        # Explicit split so the UI never has to infer it (see above).
        "dayRealisedInr": None if day_realised is None else round(day_realised, 2),
        "dayUnrealisedInr": None if day_unreal is None else round(day_unreal, 2),
        # Open mark-to-market against average price. Differs from
        # dayUnrealisedInr whenever a contract was round-tripped today; see the
        # overlay comment above. Display only — never summed into the day figure.
        "openMtmInr": None if open_mtm is None else round(open_mtm, 2),
        "totalPnlInr": round(total_pnl, 2),
        "totalRealisedInr": None if total_realised is None else round(total_realised, 2),
        "totalUnrealisedInr": None if total_unreal is None else round(total_unreal, 2),
        # How trustworthy is totalPnlInr? {missingDays, estimatedDays, complete}.
        # `complete: false` means lifetime is UNDER-reported by the missing days;
        # `estimatedDays` are own-book (gross, pre-phantom-close-fix) rather than
        # broker truth. Surface both — a silently-partial total is the bug.
        "pnlCoverage": pnl_coverage,
        # For the Total card's sub-line: equity (cash + open positions) vs start.
        "totalEquityInr": round(_equity, 2),
        "startCapitalInr": round(_start_cap, 2),
        # Lifetime account performance (equity − starting capital) — Perf tab, NOT
        # the main Total P&L card (which is now open-MTM to match the Samco app).
        "equityVsStartInr": equity_vs_start,
        "positions": positions,
        "goal": goal,
        "ordersToday": await book.orders_today(uid),
        "recentOrders": await book.recent(uid, limit=20),
        "closedPositions": await book.closed_positions(uid, limit=50),  # trade history + WHY
        "equityCurve": live_curve,                  # [{date, value}] — real money
        "dailyPnL": live_daily,                     # [{date, pnl, trades, wins}]
        "settings": s,
    }


_INDEX = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY", "BANKEX"}


async def independent_open(uid: str) -> dict[str, Any]:
    """Open a real credit spread the LIVE account is MISSING — decoupled from
    the paper duplicate block.

    The mirror only fires when the paper engine opens a NEW spread; if the paper
    book already holds a setup (e.g. opened before the sleeve was armed), it
    never re-opens, so the live account never gets it. This gives the sleeve its
    own shot: for the top qualifying index the REAL account doesn't already hold
    today, build the same disciplined spread and place it live. Same gates
    (threshold + spread credit/RoR bars), same caps, one per call. No-op when
    off; never raises into the caller."""
    try:
        pre = await preflight(uid)
        if not pre["ok"]:
            return {"placed": False, "skipped": True, "reason": pre["reason"]}
        if not market_hours.entry_allowed("NFO"):  # entries only 09:20–15:30
            return {"placed": False, "skipped": True,
                    "reason": f"NFO closed ({market_hours.session_label('NFO')})"}
        s = pre["settings"]
        from app.services import signals as sig_mod
        from app.repositories import users as users_data

        prof = await users_data.get_profile(uid) or {}
        # Trade INDEX *and* single-STOCK option signals (2026-07-10) — the sleeve
        # was index-only, so stocks (e.g. TITAN) never fired live. Each honours its
        # own bar + on/off switch: index → indexThreshold + enableIndexOptions,
        # stock → successThreshold + enableStockOptions.
        # Conviction bars are LIVE-owned when set (full parity 2026-07-21), else
        # inherit the paper profile. s.get(...) is None unless the user pinned a
        # live value, so the `or` chain falls through to paper exactly as before.
        ithr = float(s.get("indexThreshold") or prof.get("indexThreshold")
                     or prof.get("successThreshold") or 75)
        sthr = float(s.get("stockThreshold") or prof.get("successThreshold") or 75)
        # SEGMENT SWITCHES come from LIVE settings, NEVER the paper profile
        # (2026-07-17). Paper and live shared these flags, so a paper experiment
        # ("enable all segments") turned index ON for real money and the sleeve
        # bought a FINNIFTY the user had disabled. Real money follows its own
        # switches only.
        allow_index = bool(s.get("enableIndexOptions"))
        allow_stock = s.get("enableStockOptions", True) is not False

        def _eligible(x: dict[str, Any]) -> bool:
            if (x.get("segment") or "FNO").upper() != "FNO":
                return False
            if x.get("side") not in ("CE", "PE") or x.get("stale"):
                return False
            is_index = (x.get("symbol") or "").upper() in _INDEX
            if is_index and not allow_index:
                return False
            if not is_index and not allow_stock:
                return False
            bar = ithr if is_index else sthr
            return (x.get("convictionPct") or 0) >= bar

        payload = await sig_mod.get_signals(uid)
        idx = [x for x in (payload.get("signals") or []) if _eligible(x)]
        idx.sort(key=lambda x: -(x.get("convictionPct") or 0))
        if not idx:
            return {"placed": False, "reason": "no index/stock signal clears the bar"}

        own = await samco_auth.get_token_for(uid)
        prev = _bind_own(uid, own)
        try:
            done = await book.underlyings_today(uid)
            for sig in idx:
                und = (sig.get("symbol") or "").upper()
                if und in done:
                    continue                      # already have a real position today
                # Single-leg directional BUY (user directive 2026-07-09 — fall
                # back from OSB spreads, which 500 on Samco). Resolve the index
                # option to the <token>_NFO the order API needs; premium is paid
                # in CASH, and the exit monitor applies the SL/target/trailing.
                token_sym = await samco3.resolve_option_token(sig.get("optionSymbol") or "")
                if not token_sym:
                    log.info("live_index_unresolved", uid=uid, sym=sig.get("optionSymbol"))
                    continue
                cand = {**sig, "optionSymbol": token_sym,
                        "exchange": token_sym.rsplit("_", 1)[-1]}
                result = await execute.place_live(
                    uid, cand, per_trade_risk_inr=s["perTradeRiskInr"],
                    avl_funds=pre["funds"], strategy="live:index")
                if result.get("ok"):
                    log.warning("LIVE_INDEX_OPTION", uid=uid, underlying=und,
                                sym=token_sym, ord_num=result.get("ordNum"))
                    return {"placed": True, "underlying": und, **result}
                log.info("live_index_skip", uid=uid, underlying=und,
                         reason=result.get("reason"))
            return {"placed": False,
                    "reason": "no fresh qualifying index option fits the caps/funds"}
        finally:
            _restore(prev)
    except Exception as e:  # noqa: BLE001
        log.error("independent_open_error", uid=uid, err=str(e)[:200])
        return {"placed": False, "error": str(e)[:200]}


async def independent_mcx_open(uid: str) -> dict[str, Any]:
    """Place a real MCX option the LIVE account is missing today.

    MCX signals are ATM CE/PE BUYS — single-leg, so NO margin wall (you pay
    premium only). They're shadow-only in the paper engine by discipline, but
    the user opted MCX into live explicitly, so the live sleeve places them
    directly (sized to the risk cap + real funds), bypassing shadow-only. One
    per call, backs off per-underlier/day. No-op when the sleeve is off."""
    try:
        pre = await preflight(uid)
        if not pre["ok"]:
            return {"placed": False, "skipped": True, "reason": pre["reason"]}
        if not market_hours.entry_allowed("MCX"):  # entries only 09:20–23:30
            return {"placed": False, "skipped": True,
                    "reason": f"MCX closed ({market_hours.session_label('MCX')})"}
        s = pre["settings"]
        from app.services import signals as sig_mod
        from app.repositories import users as users_data
        from app.services.auto_trader import DEFAULT_MCX_THRESHOLD

        prof = await users_data.get_profile(uid) or {}
        # MCX switch from LIVE settings, not the paper profile (2026-07-17) — same
        # decoupling as index/stock: a paper "enable all segments" must never turn
        # MCX on for real money.
        if not bool(s.get("enableMcx")):
            return {"placed": False, "skipped": True,
                    "reason": "MCX commodities disabled (live setting off)"}
        thr = float(prof.get("mcxThreshold") or DEFAULT_MCX_THRESHOLD)
        payload = await sig_mod.get_signals(uid)
        mcx = [x for x in (payload.get("signals") or [])
               if (x.get("segment") or "").upper() == "MCX"
               and (x.get("instrumentType") or "") == "option"
               and (x.get("convictionPct") or 0) >= thr
               and not x.get("stale") and x.get("optionSymbol")]
        mcx.sort(key=lambda x: -(x.get("convictionPct") or 0))
        if not mcx:
            return {"placed": False, "reason": "no MCX option signal clears the bar"}

        own = await samco_auth.get_token_for(uid)
        prev = _bind_own(uid, own)
        try:
            done = await book.underlyings_today(uid)
            for sig in mcx:
                und = (sig.get("symbol") or "").upper().split()[0]
                if und in done:
                    continue
                # option BUYS are paid in CASH, not collateral — size on cash
                result = await execute.place_live(
                    uid, sig, per_trade_risk_inr=s["perTradeRiskInr"],
                    avl_funds=pre["funds"], strategy="live:mcx")
                if result.get("ok"):
                    log.warning("LIVE_MCX_OPTION", uid=uid, sym=sig.get("symbol"),
                                ord_num=result.get("ordNum"))
                    return {"placed": True, "underlying": und, **result}
                log.info("live_mcx_skip", uid=uid, sym=sig.get("symbol"),
                         reason=result.get("reason"))
            return {"placed": False, "reason": "no MCX option fits the caps/funds"}
        finally:
            _restore(prev)
    except Exception as e:  # noqa: BLE001
        log.error("independent_mcx_error", uid=uid, err=str(e)[:200])
        return {"placed": False, "error": str(e)[:200]}


def _carry_forward(uid: str, sym: str, display: str | None) -> bool:
    """True if this position is on the overnight carry allow-list.

    Configured via ITB_CARRY_FORWARD as comma-separated entries, each either
    ``SYMBOL`` or ``UID:SYMBOL``; matched against both the broker token (sym)
    and the human display symbol, case-insensitively. Empty ⇒ nothing is
    exempt, which is the pre-existing behaviour.
    """
    try:
        raw = os.getenv("ITB_CARRY_FORWARD", "").strip()
        if not raw:
            return False
        me = {str(x).upper() for x in (sym, display) if x}
        for item in raw.split(","):
            item = item.strip().upper()
            if not item:
                continue
            if ":" in item:
                u, _, s2 = item.partition(":")
                if u and u != str(uid).upper():
                    continue
                item = s2.strip()
            if item and item in me:
                return True
        return False
    except Exception:  # noqa: BLE001 — unreadable config ⇒ square off as normal
        return False


async def exit_monitor(uid: str) -> dict[str, Any]:
    """Manage exits on REAL open positions — trailing SL + trailing target.

    For each open live position: pull the live LTP, ratchet the trailing stop up
    as price rises (locks profit — the "trailing SL"), and let a winner RUN past
    the initial target with that trailing stop instead of hard-capping (the
    "trailing target"). Exit (real square-off order) when price falls back to the
    ratcheted stop, or on a hard SL. Runs every tick; no-op when the sleeve is
    off. Never raises into the caller."""
    try:
        # THE SLEEVE'S `enabled` FLAG GATES EXITS TOO (2026-08-24, operator
        # directive — full reasoning above the adopted-position guard below).
        # It used to gate NEW ENTRIES only, on the reasoning that an OPEN real
        # position must always be managed. The operator has overruled that: OFF
        # now means the engine places no real order of any kind on the account.
        # The tick still RUNS — prices are published, the trail still ratchets,
        # external closes are still detected — it simply cannot place the order,
        # which is refused at _auto_exit_blocked rather than by returning early
        # here (an early return would take the reconciliation down with it).
        #
        # BE CLEAR ABOUT WHAT THIS COSTS: an open position on an OFF account has
        # NO stop loss and is NOT squared off at 15:10. Every suppressed exit is
        # logged at WARNING with the level that would have fired.
        own = await samco_auth.get_token_for(uid)
        positions = await book.open_live_positions(uid)
        if not own:
            # Loud only when there is something to protect: an account with no
            # open position and no session is simply idle.
            if positions:
                _tick_skip(uid, "no session bound — stops NOT evaluated",
                           open_positions=len(positions))
            return {"checked": 0, "reason": "no session"}
        if not positions:
            return {"checked": 0, "reason": "no open positions"}

        # ADOPTED POSITIONS ARE NOT OURS TO EXIT (2026-08-10, user directive).
        #
        # The reconciler pulls positions opened by hand at the broker into this
        # book so they are visible and marked-to-market. It then also EXITED
        # them: of 71 real MCX positions — every one of them adopted, since the
        # engine has never placed a real MCX trade (enable_mcx=0 has held) —
        # twelve were closed by SL_HIT for **−₹26,935**. The algorithm was
        # applying option-premium stop percentages to commodity trades the
        # operator placed on their own thesis, with their own intended exit.
        # MCX is 75% of the entire real book's loss (−₹50,666 of −₹67,236) and
        # this is the mechanism.
        #
        # Marker: the reconciler writes this exact `why`. Do NOT use
        # `ord_num IS NULL` — engine-placed INDEX trades also lack an order
        # number (a separate, unfixed recording gap), so that test would
        # silently stop protecting real index positions.
        # NARROWED TO MCX (2026-08-11, user directive). The exclusion was added
        # yesterday because manual COMMODITY trades were being auto-stopped for
        # -Rs 26,935. It also caught manual NFO/BFO positions, which the operator
        # does want managed: today AB10002's MARUTI26AUG14000PE sat at the
        # entry*0.70 fallback (30%) instead of the configured 15%, precisely
        # because nothing was recomputing an adopted row. MCX stays hands-off;
        # equity and index manual positions get the normal envelope.
        _ADOPTED = "manually opened (outside green book)"
        # ...BUT AN EXPLICIT LEVEL IS AN INSTRUCTION, NOT AN IMPOSITION
        # (2026-08-11). Skipping adopted MCX rows outright also ignored an SL the
        # OPERATOR typed in: CRUDEOILM17AUG268050CE held sl=248.00 in the row
        # while stop_price sat at the entry*0.70 fallback (208.65), because
        # nothing was left to apply it — the UI even said "protection updated —
        # live next tick" and then no tick ever acted on it.
        #
        # Hands off means the ALGORITHM does not impose its envelope. It does not
        # mean a level the operator set is discarded. So a row is skipped only
        # while it carries NO explicit sl and NO explicit target; set either one
        # and the monitor manages it to exactly that number.
        def _has_explicit(p: dict) -> bool:
            try:
                return float(p.get("sl") or 0) > 0 or float(p.get("target") or 0) > 0
            except (TypeError, ValueError):
                return False

        # KILL SWITCH MEANS HANDS OFF, NOT JUST NO ENTRIES (2026-08-13, user
        # directive: "though i have turned live off ... it is still making the
        # sl and target hitting").
        #
        # `enabled=0` blocked new entries but the exit monitor kept imposing its
        # envelope on positions the OPERATOR opened by hand. On AB10002 today
        # that liquidated three manual SENSEX puts within TWO SECONDS of each
        # being adopted — bought 12:02:30, stopped 12:02:32 — for -Rs 2,964,
        # plus a fourth at 12:53. The stop came from entry x (1 - sl%) on an
        # adoption entry price, and when that basis is off the stop lands above
        # the market and fires instantly. Turning the account off and watching
        # it sell your own trades two seconds after you place them is the
        # opposite of a kill switch.
        #
        # So when the sleeve is OFF, the ALGORITHM does not impose its envelope
        # on any hands-off row — the same principle already applied to adopted
        # MCX.
        #
        # ...AND THE OPERATOR-LEVEL CARVE-OUT IS GONE TOO (2026-08-24, operator
        # directive: "yes should sleeve-off also ignore an operator-set SL").
        # Honouring an operator level with the sleeve off was still the engine
        # placing real orders on an account the operator had switched off. Today
        # AB10002 — off since 21-Aug — fired 100 SELLs on an adopted
        # NIFTY26AUG24250PE carrying an operator sl of 55.00, between 09:19 and
        # 10:51, one a minute, all of them rejected by the broker for margin.
        # Nothing filled: the BROKER refused what the kill switch should have.
        #
        # The block now sits at the ORDER, not at this row filter. _has_explicit
        # still decides whether the envelope is IMPOSED — so an operator level is
        # still tracked, displayed and ratcheted, and, critically, those rows
        # still reach the external-close detector below (see the 08-12 note: a
        # row dropped here becomes a phantom open position forever). The refusal
        # happens at _auto_exit_blocked, which sees `sleeve_off` and declines to
        # place the order.
        #
        # What still works with the sleeve OFF, deliberately: manual Exit and
        # Exit-all, which are the OPERATOR acting rather than the engine —
        # taking those away would leave no way to get flat at all — plus
        # presence reconciliation and mark-to-market, which place no order.
        # What NO LONGER happens: SL, target, trail, ladder, partial booking,
        # the pre-open stale sweep, and the 15:10 EOD square-off. A position
        # held on an OFF account CARRIES OVERNIGHT unless closed by hand.
        _sleeve_off = not bool((await live_settings.get(uid)).get("enabled"))
        _skipped_adopted = [p for p in positions
                            if _ADOPTED in str(p.get("why") or "").lower()
                            and (_sleeve_off
                                 or str(p.get("exchange") or "").upper() == "MCX")
                            and not _has_explicit(p)]
        if _skipped_adopted:
            # FILTER BY THE SAME PREDICATE (2026-08-12). This used to drop EVERY
            # adopted row — `_ADOPTED not in why` — while the guard above only
            # ever identified adopted **MCX** rows with no explicit level. So the
            # two narrowings written on 08-11 were both silently undone:
            #   • an adopted INDEX/EQUITY position got no envelope at all (the
            #     comment above promises it does), i.e. real exposure with no
            #     stop — AB10001's adopted NIFTY2681824450PE ran unmanaged today;
            #   • an adopted MCX row WITH an operator-set SL was dropped too,
            #     which is the exact bug 08-11 set out to fix.
            # Worse, everything dropped here also skipped the external-close
            # detector below, so once such a position was closed at the broker
            # our book kept a PHANTOM open row forever — three of them survived
            # into today's Exit-all, which correctly refused to sell positions
            # the account does not hold and therefore looked broken.
            _skip_syms = {p.get("sym") for p in _skipped_adopted}
            positions = [p for p in positions if p.get("sym") not in _skip_syms]
            log.info("live_exit_skip_adopted", uid=uid, n=len(_skipped_adopted),
                     syms=[p.get("display") or p.get("sym") for p in _skipped_adopted][:6],
                     sleeve_off=_sleeve_off,
                     detail=("sleeve OFF — hands off every manual row" if _sleeve_off
                             else "manually opened MCX, no explicit level")
                            + "; envelope not imposed, presence still reconciled"
                            + ("" if _sleeve_off else
                               ", operator-set levels still honoured"))
        if not positions:
            # HANDS OFF THE ORDER, NOT THE PRICE (2026-08-25). This early return
            # skipped the broker snapshot below, so an account whose every row is
            # hands-off never published one — and the 1s panel, which prefers the
            # broker and falls back to arya, had nothing to prefer. arya's
            # upstream drops every 2-3 seconds, so a thin contract keeps its last
            # value forever: AB10002's LT26AUG4100CE read 3.95 all morning while
            # the broker had it at 2.00, understating that row by Rs 1,024 and
            # the account's day P&L with it. Reported as "L&T value is not
            # streaming" — it was not the feed alone, it was having no fallback.
            #
            # Not managing a position is not a reason to misprice it. The call is
            # the same TTL-cached samco3.positions() the other accounts already
            # make each tick, and it places no order.
            try:
                _prev_hands_off = _bind_own(uid, own)
                try:
                    _publish_broker_snap(uid, await samco3.positions())
                finally:
                    _restore(_prev_hands_off)
            except Exception as e:  # noqa: BLE001 — display only; never wedge the loop
                log.info("hands_off_snapshot_failed", uid=uid, err=str(e)[:120])
            _tick_skip(uid, "every open position is adopted with no explicit "
                            "sl/target — hands off; broker snapshot still "
                            "published so the panel prices from the broker",
                       adopted=len(_skipped_adopted))
            return {"checked": 0, "reason": "only manually-opened positions — not ours to exit"}

        # The per-trade envelope comes from the user's Goal & risk settings — the
        # SAME slPct/targetPct/trail knobs the paper monitor reads — NOT the
        # signal's hardcoded values. Read every tick so edits apply immediately.
        from app.repositories import users as users_data
        prof = await users_data.get_profile(uid) or {}
        # LIVE-owned envelope (full parity 2026-07-21): each knob uses the live
        # value when the user set one, else inherits the paper Goal profile
        # (None ⇒ inherit → identical to before until a live value is set). The
        # per-position `sl`/`target` columns still override everything below.
        from app.live_sleeve import settings as _lset
        _ls = await _lset.get(uid)

        def _lv(live_key: str, prof_key: str, default: float) -> float:
            v = _ls.get(live_key)
            if v is not None and float(v) > 0:
                return float(v)
            pv = prof.get(prof_key)
            return float(pv) if pv not in (None, "") else float(default)

        sl_pct = _capped_sl_pct(_lv("slPct", "slPct", 30),
                                where="monitor", uid=uid) / 100
        tgt_pct = _lv("targetPct", "targetPct", 50) / 100
        act_pct = _lv("trailActivatePct", "trailActivatePct", 20) / 100
        buf_pct = _lv("trailBufferPct", "trailBufferPct", 10) / 100
        flr_pct = _lv("trailFloorPct", "trailFloorPct", 15) / 100

        # Segment-aware envelope (2026-07-16): MCX / index option / stock option
        # each use the SL%/target% the user chose for that trade type. Cached so
        # we resolve at most once per segment per tick; falls back to the Goal
        # profile percentages above.
        from app.services import segment_prefs as _segp
        _seg_env: dict[str, tuple[float, float]] = {}

        async def _env_for(p: dict) -> tuple[float, float, float, float, float]:
            # Classify on the DISPLAY + exchange, never the bare `sym` token: a
            # token like 48291_NFO carries no underlying, so an index option would
            # silently take the STOCK envelope — the wrong real stop on real money.
            # Returns (sl, target, trailActivate, trailBuffer, trailFloor) — the
            # trail is per-segment too (2026-07-16): one global 10% buffer handed
            # back 43% of peak profit on a fast 0DTE index winner.
            seg = _segp.classify(symbol=(p.get("display") or p.get("sym") or ""),
                                 exchange=(p.get("exchange") or ""))
            if seg not in _seg_env:
                try:
                    sp = await _segp.resolve(uid, seg)
                    _seg_env[seg] = (float(sp["slPct"]) / 100, float(sp["targetPct"]) / 100,
                                     float(sp["trailActivatePct"]) / 100,
                                     float(sp["trailBufferPct"]) / 100,
                                     float(sp["trailFloorPct"]) / 100)
                except Exception:  # noqa: BLE001 — never break an exit tick
                    _seg_env[seg] = (sl_pct, tgt_pct, act_pct, buf_pct, flr_pct)
            # Row-scoped (2026-09-21): the package now governs ONLY engine
            # bounce-news positions on real money. Manual/adopted rows and every
            # other generator keep the segment envelope returned below — see
            # exit_experiment.live_row_in_scope. The adopted flag reuses this
            # loop's own `_ADOPTED` test as a second guard beside the generator.
            _exp = _exit_exp.live_geometry(
                p, _ADOPTED in str(p.get("why") or "").lower())
            if _exp is not None:
                # FLAT EXIT + LADDER PACKAGE on real money. Applied after the
                # segment lookup so it overrides live_settings, the Goal profile
                # and segment_prefs alike. Per-position operator
                # sl/target/trail_arm_price are applied further down and still
                # win. No longer time-boxed (2026-09-10).
                _e_sl, _e_tg, _e_act = _exp
                return (_e_sl, _e_tg, _e_act, _seg_env[seg][3], _seg_env[seg][4])
            return _seg_env[seg]

        prev = _bind_own(uid, own)
        exited = []
        try:
            # BROKER TRUTH (2026-07-10, serious fix): what does the account
            # ACTUALLY hold right now? If a tracked position isn't held at the
            # broker, it was closed externally (manual / GTT / EOD) — mark it
            # closed and NEVER try to sell it. Selling a position we don't hold
            # would open an accidental SHORT (and after-hours it just spams the
            # API). This is the root cause of the phantom TITAN sells.
            try:
                bpos = await samco3.positions()
                # Publish for the fast poll — see broker_snapshot().
                _publish_broker_snap(uid, bpos)
                # Keep the full broker row (qty + product). Product is required
                # so square-off uses the same prdTyp the position was opened
                # under (Intraday vs Overnight) — Overnight-only exits were
                # rejected as "NRML orders are not allowed for cash market"
                # and SL/target never filled (2026-07-28).
                held = {p.get("sym"): p
                        for p in (bpos.get("positions") or [])}
            except Exception as _e_bp:  # noqa: BLE001 — can't verify → do nothing
                # A SKIPPED EXIT TICK MUST NOT BE SILENT (2026-08-20).
                #
                # Refusing to act on unverified state is right. Doing it with no
                # record was not: this handler swallowed every failure of
                # samco3.positions(), and each swallow means one tick in which
                # NO stop was evaluated on real money. It also skips the broker
                # snapshot published just above, so the fast poll loses its
                # price source and silently falls back to arya — which is how
                # TCS26AUG2260PE came to show 31.10 against a broker LTP of
                # 8.60. One unlogged `return` degraded both the exits and the
                # prices, and the only visible symptom was a wrong number on a
                # screen.
                #
                # Throttled to once per 30s per account so a broker outage
                # cannot flood the log, but the FIRST failure always speaks.
                import time as _t_f
                _n_f = _t_f.time()
                _cnt, _last = _snap_fail.get(uid, (0, 0.0))
                _cnt += 1
                if _n_f - _last > 30:
                    _snap_fail[uid] = (0, _n_f)
                    log.error("EXIT_TICK_SKIPPED_BROKER_UNREADABLE", uid=uid,
                              err=str(_e_bp)[:200], type=type(_e_bp).__name__,
                              suppressed=_cnt - 1,
                              detail="no stop was evaluated on this account "
                                     "this tick, and the fast poll has no "
                                     "broker price — it will fall back to arya")
                else:
                    _snap_fail[uid] = (_cnt, _last)
                return {"checked": 0, "reason": "could not read broker positions — "
                        "exits skipped this tick (won't act on unverified state)",
                        "err": str(_e_bp)[:200]}
            # PRESENCE RECONCILIATION FOR HANDS-OFF ROWS (2026-08-12).
            # "We do not impose an exit envelope" must not mean "we never notice
            # it is gone". These rows are excluded from the management loop, so
            # nothing ever marked them closed when the operator squared them off
            # at the broker — they accumulated as phantom OPEN rows that inflate
            # the position count, distort exposure, and make Exit-all report
            # failures for contracts the account does not hold.
            # NO ORDER IS EVER PLACED HERE — the position is already flat; this
            # only books the row. Uses the SAME sustained-absence discipline as
            # the main detector (a single bad read fabricated ~Rs 10,500 of
            # losses on 2026-07-30), and the same 3-minute newborn grace.
            for _sp in _skipped_adopted:
                _ssym = str(_sp.get("sym") or "")
                if not _ssym:
                    continue
                if int((held.get(_ssym) or {}).get("qty") or 0) != 0:
                    _flat_since.pop((uid, _ssym), None)
                    continue
                _opened = _sp.get("opened_at")
                if _opened is not None:
                    from datetime import datetime as _dt2
                    from zoneinfo import ZoneInfo as _ZI2
                    if (_dt2.now(_ZI2("Asia/Kolkata")).replace(tzinfo=None)
                            - _opened).total_seconds() < 180:
                        continue
                _k = (uid, _ssym)
                if _flat_since.get(_k) is None:
                    _flat_since[_k] = _time.time()
                    continue
                if (_time.time() - _flat_since[_k]) < EXTERNAL_CLOSE_CONFIRM_S:
                    continue
                _flat_since.pop(_k, None)
                try:
                    _e = float(_sp.get("entry_price") or 0)
                    _q = int(_sp.get("qty") or 0)
                    _px = float((await samco3.get_quote(_ssym)).get("ltp") or 0) or _e
                    _u = execute.units_for(_ssym, _q, _sp.get("exchange"))
                    _pl = round((_px - _e) * _u
                                * (1 if (_sp.get("side") or "BUY").upper() == "BUY" else -1), 2)
                    await book.close_position(int(_sp["id"]), round(_px, 2),
                                              "EXTERNAL_CLOSE", _pl)
                    log.warning("LIVE_ADOPTED_EXTERNAL_CLOSE", uid=uid, sym=_ssym,
                                display=_sp.get("display"), exit_px=_px, pnl=_pl,
                                detail="hands-off row confirmed flat at the broker — "
                                       "book row closed, no order placed")
                except Exception as _e2:  # noqa: BLE001 — never break the exit tick
                    log.warning("adopted_reconcile_failed", uid=uid, sym=_ssym,
                                err=str(_e2)[:120])
            # TICK-FRESH PRICE PREFETCH (user 2026-07-30: "second to second, I
            # don't want to miss any tick"). One batched arya RPC for every open
            # position, instead of N serial samco3.get_quote calls served from a
            # 4s cache. Two reasons this matters at a 1s cadence:
            #   • the 4s cache would hand back the SAME price for 3 of every 4
            #     ticks, so polling faster would change nothing;
            #   • at ~200-700ms per RPC on the beta feed, N serial calls could
            #     not finish inside a 1s tick once a few positions are open.
            # Falls back silently to the per-symbol REST path when arya is off or
            # the batch fails — exits must never depend on the feed being up.
            _tick_px: dict[str, float] = {}
            try:
                from config.config_context import config as _cfg
                if _cfg.arya.enabled:
                    _syms = [str(p["sym"]) for p in positions]
                    # PUSH FIRST (2026-07-31). The stream keeps every tick; the
                    # 1s poll saw about one in eight. Anything the stream hasn't
                    # got (just-opened position, stream down, value gone stale)
                    # still comes from the batched RPC below — which itself falls
                    # back to Samco REST. The fast path can only ever ADD speed.
                    from app.services.grpc import stream as _stream
                    _stream.subscribe(_syms, owner=f"exits:{uid}")
                    for _s in _syms:
                        _v = _stream.latest(_s)
                        if _v:
                            _tick_px[_s] = _v
                    _missing = [x for x in _syms if x not in _tick_px]
                    if _missing:
                        from app.services.grpc import grpc_client as _arya
                        for _q in await _arya.get_multi_quote(_missing):
                            _tok = str(_q.get("token") or "")
                            _l = float(_q.get("ltp") or 0)
                            if _tok and _l > 0:
                                _tick_px[_tok] = _l
            except Exception as e:  # noqa: BLE001 — never break an exit tick
                log.info("tick_prefetch_failed", uid=uid, err=str(e)[:110])

            for p in positions:
                sym = p["sym"]
                if int((held.get(sym) or {}).get("qty") or 0) > 0:
                    # Present at the broker → any prior miss was a bad read, not
                    # a close. Reset so only UNBROKEN absence can ever confirm.
                    _flat_since.pop((uid, sym), None)
                if int((held.get(sym) or {}).get("qty") or 0) == 0:
                    # GRACE PERIOD (2026-07-10): a just-placed fill can take a few
                    # seconds to reflect in the broker's positions — don't close a
                    # position opened < 3 min ago (else a legit fill gets wrongly
                    # marked externally-closed, like the CRUDEOIL false close).
                    opened = p.get("opened_at")
                    if opened is not None:
                        from datetime import datetime as _dt
                        from zoneinfo import ZoneInfo as _ZI
                        age_s = (_dt.now(_ZI("Asia/Kolkata")).replace(tzinfo=None)
                                 - opened).total_seconds()
                        if age_s < 180:
                            continue
                    # SUSTAINED ABSENCE (2026-07-31). The age guard above only
                    # protects a position for its first 3 minutes; after that a
                    # SINGLE broker read that omitted the position booked a full
                    # close at the live LTP — and reconcile re-adopted it seconds
                    # later, so the pair looped.
                    #
                    # On 2026-07-30 that fabricated ~Rs 10,500 of losses on trades
                    # that never executed: CRUDEOILM 8100CE booked three closes
                    # while its only three SELL orders were REJECTED for margin,
                    # and 8000CE booked three more with no orders at all (two rows
                    # byte-identical at -Rs 1,806). Our book read -Rs 10,526 for
                    # the day against the broker's +Rs 2,106.
                    #
                    # A real external close stays flat. A bad read does not. So
                    # require the position to be absent CONTINUOUSLY for
                    # ITB_EXTERNAL_CLOSE_CONFIRM_S before believing it — at the
                    # 1s exit cadence that is dozens of consecutive confirmations.
                    _key = (uid, sym)
                    _first = _flat_since.get(_key)
                    if _first is None:
                        _flat_since[_key] = _time.time()
                        log.info("external_close_pending", uid=uid, sym=sym,
                                 confirm_s=EXTERNAL_CLOSE_CONFIRM_S,
                                 msg="absent from broker — waiting for confirmation")
                        continue
                    if (_time.time() - _first) < EXTERNAL_CLOSE_CONFIRM_S:
                        continue
                    _flat_since.pop(_key, None)
                    # Confirmed flat at the broker → closed elsewhere; reconcile.
                    # Book what ACTUALLY happened: exit=entry/pnl=0 is a fiction
                    # that silently swallowed a real +₹487.50 on 2026-07-16 and
                    # fed the cap / analyst / track record a number that never
                    # existed. Prefer the matched fill, else the live LTP, and
                    # only fall back to entry (pnl 0) if both are unavailable.
                    _entry = float(p.get("entry_price") or 0)
                    _qty = int(p.get("qty") or 0)
                    _is_buy = (p.get("side") or "BUY").upper() == "BUY"
                    _px = await execute.external_fill_price(
                        qty=_qty, side=("SELL" if _is_buy else "BUY"),
                        exchange=(p.get("exchange") or ""))
                    _how = "matched fill"
                    if not _px:
                        try:
                            _px = float((await samco3.get_quote(sym)).get("ltp") or 0) or None
                            _how = "live ltp (order unmatched)"
                        except Exception:  # noqa: BLE001
                            _px = None
                    if not _px:
                        _px, _how = _entry, "UNKNOWN — booked flat"
                    _units = execute.units_for(sym, _qty, p.get("exchange"))
                    _pnl = round((_px - _entry) * _units * (1 if _is_buy else -1), 2)
                    await book.close_position(p["id"], round(_px, 2), "EXTERNAL_CLOSE", _pnl)
                    log.warning("LIVE_EXTERNAL_CLOSE_DETECTED", uid=uid, sym=sym,
                                display=p.get("display"), exit_px=_px, pnl=_pnl, how=_how)
                    continue
                # HARD market-hours gate (2026-07-10): never quote/place an exit
                # when this instrument's market is closed — it only bounces
                # ("Adapter is Not Ready") and spams the production API. The
                # position is simply carried and managed at the next session.
                if not market_hours.is_open(p.get("exchange")):
                    continue
                # THE BROKER'S OWN PRICE DECIDES REAL-MONEY EXITS (2026-08-20).
                #
                # This read arya first. arya is a replica of an upstream feed
                # that currently drops the connection every ~2-3 seconds (181
                # reconnects in a one-minute log sample), so a token that gets
                # no tick between reconnects keeps whatever it last held —
                # TCS26AUG2260PE served 31.10 against a broker LTP of 8.60,
                # ASHOKLEY served 0.00.
                #
                # A stale HIGH price is not a cosmetic error here. It sets the
                # peak, the peak sets the ladder rung, and the rung writes a
                # stop. HINDALCO26AUG1020CE was entered at 12.90, given a peak
                # of 18.85 it never traded, and locked a stop of 18.06 while
                # the broker showed 11.90 — a stop ABOVE the market, which
                # sells on the next honest tick. SENSEX2682077600CE did exactly
                # that today: opened and "SL_HIT" one second later, -Rs 475.
                #
                # `held` is the broker's position payload, already fetched at
                # the top of this same tick, and it carries an ltp per leg. It
                # costs nothing extra and it is the number the Samco app shows.
                # arya stays as the fallback for anything the broker payload
                # does not carry.
                _b_row = held.get(sym) or {}
                _b_ltp = float(_b_row.get("ltp") or 0)
                if _b_ltp <= 0:
                    # NEVER EXIT ON A PRICE THE BROKER DOES NOT CORROBORATE
                    # (2026-08-20). Preferring the broker was not enough on its
                    # own: a position opened seconds ago is not in the broker
                    # payload yet, so the fallback handed the decision straight
                    # back to the replica feed for exactly the positions most
                    # likely to be mispriced.
                    #
                    # IEX26AUG122.5CE was entered at 1.87 and booked TARGET_HIT
                    # at 11.65 — 34 seconds later, +Rs 42,468 of profit that
                    # never existed. SENSEX2682077600CE went the other way and
                    # "SL_HIT" one second after opening.
                    #
                    # This function already refuses to act when it cannot read
                    # the broker's positions at all ("won't act on unverified
                    # state"). The same principle applies per leg: no broker
                    # price, no exit decision. Waiting a tick costs nothing —
                    # the position keeps its stop and the broker lists it
                    # within a tick or two. Acting costs a fabricated fill.
                    _uncorroborated[sym] = float(_tick_px.get(sym) or 0)
                    _tick_skip(uid, "no broker price for this leg — exit "
                                    "decision deferred rather than taken on "
                                    "the replica feed",
                               sym=p.get("display") or sym,
                               arya_px=_tick_px.get(sym))
                    continue
                ltp = _b_ltp   # corroborated above; nothing else may set it
                entry = float(p["entry_price"] or 0)
                if entry <= 0:
                    continue

                # ── VERIFY AN IMPLAUSIBLE STREAM PRICE BEFORE ACTING ON IT ──
                #
                # Every stop decision below is only as good as this number, and
                # on 2026-08-17 the stream was wrong on all three entries of the
                # morning — RELIANCE quoted at 100.00 against a 13.90 fill
                # (7.2x), VOLTAS 59.85 against 24.00 (2.5x), MARUTI 269.00
                # against 172.60 (1.6x) — and each held its wrong value for
                # minutes before correcting.
                #
                # The cost was not a wrong number on a screen. At 59.85 a
                # position bought at 24.00 looks 149% up, so the 8% stop cannot
                # fire; VOLTAS was unprotected for ten minutes and the first
                # honest tick it saw was already 21% below entry. It sold at
                # -18.5% on a stop set at -8%.
                #
                # The BROKER's fill is ground truth, so a price wildly away from
                # it is treated as suspect and re-read from the authoritative
                # REST quote before anything acts on it. Only outliers pay the
                # extra call, so the fast path stays fast. If the REST quote
                # agrees, the move is real and we proceed — a genuine 3x move
                # is not blocked, merely confirmed.
                _dev = abs(ltp - entry) / entry
                if _dev > VERIFY_DEVIATION:
                    try:
                        _rest = float((await samco3.get_quote(sym)).get("ltp") or 0)
                    except Exception:  # noqa: BLE001
                        _rest = 0.0
                    if _rest > 0 and abs(_rest - ltp) / max(ltp, 0.01) > 0.15:
                        log.error("STREAM_PRICE_REJECTED",
                                  uid=uid, sym=sym,
                                  display=p.get("display"),
                                  stream_ltp=round(ltp, 2), broker_ltp=round(_rest, 2),
                                  entry=round(entry, 2),
                                  detail="stream price disagreed with the broker "
                                         "beyond tolerance — using the broker's. "
                                         "A stop is only as good as this number")
                        ltp = _rest
                    elif _rest <= 0:
                        # Cannot confirm: refuse to act rather than act on a
                        # number that may be fiction. The position keeps its
                        # existing stop and is re-evaluated next tick.
                        log.warning("STREAM_PRICE_UNVERIFIABLE", uid=uid, sym=sym,
                                    stream_ltp=round(ltp, 2), entry=round(entry, 2),
                                    detail="deviation beyond tolerance and no "
                                           "broker quote to check it against — "
                                           "skipping this tick")
                        continue
                # The high-water mark the LADDER is judged against. The
                # streamed peak is included because this loop samples once a
                # second and a rung crossed between two samples would otherwise
                # never be recorded — see services/fast_peak.py.
                # STREAMED PEAK REMOVED FROM THE LADDER (2026-08-17). See
                # services/fast_peak.py: its marks are keyed by the stream's
                # token and looked up here by `sym`, and when those disagree an
                # option inherits its UNDERLYING's price. The ladder then locks
                # a stop above entry and the position stops out on the next
                # tick. Real money, three instant round trips this morning.
                #
                # A sanity bound as well as the removal: a peak below entry is
                # not a peak, and nothing here may exceed what this position has
                # actually printed.
                peak = max(float(p["peak_price"] or entry), ltp, entry)
                _sl_p, _tgt_p, _act_p, _buf_p, _flr_p = await _env_for(p)   # per-segment
                base_sl = entry * (1 - _sl_p)                # SL% below entry
                # A per-position hard SL (operator-set on this specific trade)
                # OVERRIDES the profile %—it acts as the base stop and as the
                # floor the trail can still ratchet above.
                pos_sl = float(p["sl"] or 0)
                if pos_sl > 0:
                    base_sl = pos_sl
                # THE SEEDED stop_price MUST NOT OUTRANK THAT OVERRIDE either.
                # It enters the max() below as the ratchet's memory — the
                # highest level ever locked — but a fresh position carries
                # entry x 0.70 in that column and has locked nothing. Once the
                # trail arms, that seed would beat an operator stop set lower
                # and the position would exit at a level nobody chose. A real
                # ratchet is always above entry (trail floor entry x (1+floor%),
                # first ladder rung +10%), so that is the test. Without an
                # operator SL the seed still governs and is left alone.
                _ratchet = float(p["stop_price"] or 0)
                if pos_sl > 0 and _ratchet <= entry:
                    _ratchet = 0.0
                target_price = entry * (1 + _tgt_p)          # Target% above entry
                # A per-position hard target (operator-set from the live UI)
                # OVERRIDES the profile % — same as the per-position SL above.
                pos_tgt = float(p["target"] or 0)
                if pos_tgt > 0:
                    target_price = pos_tgt
                profit_pct = (ltp - entry) / entry
                # A per-position trail ARM PRICE (operator-set from the live UI)
                # OVERRIDES the profile % — exactly as the per-position SL and
                # target above do. It was the one leg of the envelope with no
                # override, and the omission was not cosmetic: an operator moved
                # NIFTY's trail and the position still armed and exited on the
                # envelope's 70.03, because only the DISPLAY honoured the edit
                # while this line kept reading the percentage. An edit that the
                # screen accepts and the exit engine ignores is worse than no
                # edit at all.
                pos_arm = float(p["trail_arm_price"] or 0)
                trail_active = ((ltp >= pos_arm) if pos_arm > 0
                                else profit_pct >= _act_p)   # trail replaces base SL past this

                if trail_active:
                    # Trailing stop = peak − buffer%, floored at entry + floor%
                    # (locks minimum profit), ratcheting up (never down).
                    trail_stop = max(peak * (1 - _buf_p), entry * (1 + _flr_p))
                    stop = max(_ratchet, trail_stop, base_sl)
                else:
                    stop = base_sl

                # RATCHET LADDER (2026-08-14 directive, real money included).
                # Once the PEAK clears +13%, lock the stop at +10% and push the
                # target to +25%; every further +10% of peak moves both up a
                # rung. Unlike the trail this never gives profit back on a
                # pullback — it only ever raises the floor.
                # live_ladder, NOT ladder (2026-09-10). THIS IS THE CALL THAT
                # SELLS. Paper now runs the ladder permanently; real money must
                # not follow until ITB_FLAT_EXIT_LIVE is set, or enabling the
                # paper book would rewrite the stop on open real positions.
                # Row-scoped (2026-09-21): engine bounce-news only — manual rows
                # and other generators never get a ladder rung on real money.
                _rung = _exit_exp.live_ladder(
                    entry, peak, p, _ADOPTED in str(p.get("why") or "").lower())
                if _rung is not None and _rung[0] >= ltp:
                    # A RATCHET LOCKS PROFIT BELOW THE MARKET, NEVER ABOVE IT.
                    #
                    # A stop at or above the current price is already breached
                    # the moment it is written, so the next tick sells — it is a
                    # market order wearing a stop's name. On 17-Aug this fired
                    # three times on real money before the cause was found
                    # (a bad peak; see services/fast_peak.py): RELIANCE opened
                    # and closed inside two seconds, and MARUTI booked a "SL_HIT"
                    # at a PROFIT, which is the tell that the stop was above
                    # entry rather than below it.
                    #
                    # Refusing the rung is always safe: the position keeps the
                    # stop it already had. Silently accepting one is not.
                    log.error("LADDER_RUNG_REFUSED_ABOVE_MARKET",
                              uid=uid, sym=p.get("display") or p.get("sym"),
                              entry=round(entry, 2), ltp=round(ltp, 2),
                              peak=round(peak, 2), rung=_rung[2],
                              would_have_set=round(_rung[0], 2),
                              detail="ladder tried to lock a stop at or above "
                                     "the market — refused; a stop above price "
                                     "sells on the next tick")
                    _rung = None
                if _rung is not None:
                    _l_sl, _l_tg, _n = _rung
                    # max() so the stop can only ratchet UP: an operator-set SL,
                    # a previously locked rung and the ladder all compete, and
                    # the most protective wins.
                    stop = max(stop, _l_sl, _ratchet)
                    # An operator-set target is a deliberate act on this trade
                    # and still wins; otherwise the ladder extends the ceiling.
                    if pos_tgt <= 0:
                        target_price = max(target_price, _l_tg)
                    log.info("ladder_rung", uid=uid, sym=p.get("display") or p.get("sym"),
                             rung=_n, entry=round(entry, 2), peak=round(peak, 2),
                             stop=round(stop, 2), target=round(target_price, 2))
                # LAST LINE OF DEFENCE, applied to whatever produced `stop`.
                # The trail, the ladder and an operator override all write here;
                # any of them raising the stop into the market costs a round trip
                # in brokerage and books a loss the setup never took.
                # THE GUARD RESTRAINS THE ENGINE, NOT THE OPERATOR.
                #
                # An operator who sets a stop above the market is saying "get me
                # out" — that is a deliberate instruction and it must fire on the
                # next tick, exactly as typed. The guard exists to stop the trail
                # and the ladder from writing an absurd level on their own (see
                # 17-Aug: a bad peak produced a stop 7x above entry), and those
                # have no intent to respect.
                # A BREACHED STOP MUST FIRE. IT MUST NEVER BE LOWERED.
                #
                # An earlier version of this guard clamped any stop at or above
                # the last price down to just under the market. It was written
                # for the 17-Aug bad-peak case (a stop 7x above entry) but it
                # could not tell that apart from the ORDINARY case — price
                # falling through a perfectly good stop — and in that case it
                # quietly widened the stop instead of selling.
                #
                # Measured within the hour: NAUKRI, entry 24.85, 8% stop 22.86,
                # price 22.25 and through it. The clamp rewrote the stop to
                # 20.24 and the position stayed open, unprotected, 2.4% below
                # where it should have exited. A guard that disables the stop
                # loss is far worse than the bug it was guarding against.
                #
                # The absurd-stop case is already prevented upstream, where it
                # belongs: the ladder refuses any rung at or above the market,
                # and fast_peak (which produced the bad peaks) is off. So this
                # only OBSERVES now — it never modifies the stop.
                if stop >= ltp and ltp > 0:
                    log.info("stop_breached_will_exit",
                             uid=uid, sym=p.get("display") or p.get("sym"),
                             entry=round(entry, 2), ltp=round(ltp, 2),
                             stop=round(stop, 2),
                             source=("operator" if (pos_sl > 0 or pos_arm > 0)
                                     else "engine"),
                             detail="price is at or through the stop — exiting "
                                    "on this tick")
                await book.update_position_trail(p["id"], round(peak, 2), round(stop, 2))

                # ── Partial profit-book (plan step 3, 2026-08-11) ─────────
                # Bank a tranche at the trigger, ratchet the runner's SL to
                # breakeven-plus. Dark until ITB_LIVE_PARTIAL_BOOK=1. Only
                # engine-placed LONGS, never inside the square-off window
                # (splitting a position seconds before it is flattened just
                # doubles the exit orders), and only once per position.
                if (LIVE_PARTIAL_BOOK
                        and not p.get("partial_booked")
                        and (p.get("side") or "BUY").upper() == "BUY"
                        and _ADOPTED not in str(p.get("why") or "").lower()
                        and not market_hours.in_squareoff_window(p.get("exchange"))):
                    _pat = LIVE_PARTIAL_AT_PCT
                    try:
                        # Same per-generator overrides as the paper monitor —
                        # one map, or mcx-momentum's late booking would hold on
                        # paper and silently not on real money.
                        from app.services.monitor import _GENERATOR_EXITS as _gx
                        _pat = float((_gx.get(str(p.get("generator") or "").lower())
                                      or {}).get("partialAtPct", _pat))
                    except Exception:  # noqa: BLE001
                        pass
                    _tranche = _partial_book_qty(sym, int(p["qty"]), p.get("exchange"))
                    if profit_pct >= _pat / 100 and _tranche > 0:
                        _xside = "SELL" if (p["side"] or "BUY").upper() == "BUY" else "BUY"
                        _prod = execute.normalize_product(
                            (held.get(sym) or {}).get("product") or "Overnight")
                        if _auto_exit_blocked(uid, sym, "PARTIAL_TARGET",
                                              sleeve_off=_sleeve_off,
                                              qty=_tranche):
                            continue
                        _res = await execute.place_order_with_product_fallback(
                            sym=sym, qty=_tranche, side=_xside, order_type="MKT",
                            product=_prod)
                        await book.record(
                            uid, sym=sym, display=p.get("display"), side=_xside,
                            qty=_tranche, product=_res.get("productUsed") or _prod,
                            order_type="MKT", price=ltp, exchange=p.get("exchange"),
                            segment="MCX" if p["exchange"] == "MCX" else "FNO",
                            result={**_res, "exit": "PARTIAL_TARGET"},
                            strategy="exit:PARTIAL_TARGET")
                        if _res.get("ok"):
                            _units = execute.units_for(sym, _tranche, p["exchange"])
                            _gross = round((ltp - entry) * _units, 2)
                            # Breakeven-plus for the runner, charge-aware on the
                            # REMAINING size (halved notional needs roughly twice
                            # the percent to clear the same rupee charges).
                            try:
                                from app.services.monitor import _charge_aware_lock
                                _rem_units = execute.units_for(
                                    sym, int(p["qty"]) - _tranche, p["exchange"])
                                _be = round(entry * (1 + _charge_aware_lock(
                                    entry, _rem_units, 0.0)), 2)
                            except Exception:  # noqa: BLE001
                                _be = None
                            booked = await book.partial_close(
                                p["id"], _tranche, round(ltp, 2), _gross,
                                raise_sl_to=_be)
                            _partial_pending[(uid, sym)] = (
                                int(p["qty"]) - _tranche, _time.time())
                            log.warning("LIVE_PARTIAL_BOOKED", uid=uid, sym=sym,
                                        display=p.get("display"), qty=_tranche,
                                        remaining=int(p["qty"]) - _tranche,
                                        ltp=ltp, pnl=(booked or {}).get("pnl"),
                                        sl_raised_to=_be,
                                        ord_num=_res.get("ordNum"))
                            try:
                                from app.services import ops_alert as _oa3
                                _oa3.notify_real_trade(
                                    side="SELL", symbol=sym, qty=_tranche,
                                    price=round(ltp, 2), uid=uid,
                                    reason=f"PARTIAL_TARGET · banked "
                                           f"₹{(booked or {}).get('pnl') or 0:,.0f}",
                                    order_num=str(_res.get("ordNum") or ""))
                            except Exception:  # noqa: BLE001
                                pass
                            # The tranche sell will drop the broker's qty this
                            # tick; our row already matches, so reconcile's qty
                            # sync converges instead of fighting it. Skip the
                            # rest of this tick for the symbol — stop/target
                            # math re-runs next second on the reduced size.
                            continue
                        log.error("LIVE_PARTIAL_FAILED", uid=uid, sym=sym,
                                  err=_res.get("reason"))

                hit = None
                # Below the trail: a hard target exit. Above it: the trailing
                # stop carries the winner past target ("trailing target").
                if not trail_active and ltp >= target_price:
                    hit = "TARGET_HIT"
                elif ltp <= stop:
                    hit = "TRAIL_SL" if trail_active else "SL_HIT"
                    # Smart-SL (2026-07-16): a stop touch may be a single-tick
                    # wick (L1 dwell) or a confident dip the underlying still
                    # supports (L3, shadow by default). decide_stop returns
                    # action="hold" to skip this exit tick; it FAILS OPEN, so any
                    # error still fires the stop. Only base/trail stops route
                    # through it — TARGET_HIT / EOD never do.
                    try:
                        from . import sl_intelligence as _slx
                        _dec = await _slx.decide_stop(uid, p, ltp=ltp, stop=stop,
                                                      entry=entry, reason=hit)
                        if _dec.get("action") == "hold":
                            log.info("SL_HELD", uid=uid, sym=sym, reason=hit,
                                     why=_dec.get("why"))
                            continue          # keep managing; do NOT exit this tick
                    except Exception:  # noqa: BLE001 — fail open: fall through and fire
                        pass
                else:
                    # Price is above the stop → reset the dwell timer and, if the
                    # position is nearing its stop while the setup still holds,
                    # nudge the user (L2, non-destructive, throttled).
                    try:
                        from . import sl_intelligence as _slx
                        from app.services import ops_alert as _oa
                        await _slx.clear_breach(p["id"])
                        await _slx.maybe_alert(
                            uid, p, ltp=ltp, stop=stop,
                            alert_fn=lambda t, m: _oa.alert_bg("sl_proximity", t, m,
                                                               priority="high"))
                    except Exception:  # noqa: BLE001
                        pass
                # PROVE-IT EXIT on real money (2026-09-21, operator directive).
                # Only when neither target nor stop fired this tick: it acts ABOVE
                # the stop, never instead of it, so a real stop-out keeps its
                # SL_HIT label. All safeguards live in prove_it_due_live — engine
                # bounce-news only, armed only for positions opened after this
                # process started (the open book at restart is never touched),
                # 30-min grace, red-not-flat, and a 20s dwell against stale ticks.
                # Setting `hit` sends it down the SAME real-order path below, so
                # every existing exit guard applies unchanged.
                if not hit and _exit_exp.prove_it_due_live(
                        p, entry, peak, ltp,
                        _ADOPTED in str(p.get("why") or "").lower()):
                    hit = "PROVE_IT_EXIT"
                    log.warning("LIVE_PROVE_IT", uid=uid, sym=sym, ltp=ltp,
                                entry=round(entry, 2), peak=round(peak, 2),
                                generator=p.get("generator"))
                # EOD force square-off (2026-07-14 fix): in the last 10 min before
                # this exchange's close, flatten REGARDLESS of SL/target — so a
                # position that hit neither can never carry overnight (the bug that
                # left ASIANPAINT open past 15:30). Runs while the market is still
                # open, so the MKT exit fills.
                if not hit and market_hours.in_squareoff_window(p.get("exchange")):
                    # CARRY-FORWARD exemption (2026-08-06, user request: hold
                    # NIFTY2681124650CE on AB10002 overnight). Everything else
                    # still force-flattens — this is a named allow-list, not a
                    # switch that turns the safety net off.
                    #
                    # FAILS SAFE: any error resolving the list means the position
                    # is squared off exactly as before. An exemption that breaks
                    # open would carry unintended overnight risk, which is the
                    # precise bug this square-off exists to prevent.
                    if not _carry_forward(uid, sym, p.get("display")):
                        hit = "EOD_SQUAREOFF"
                    else:
                        log.warning("LIVE_CARRY_FORWARD", uid=uid, sym=sym,
                                    display=p.get("display"),
                                    detail="exempt from EOD square-off by config "
                                           "— will carry overnight; SL/target still managed")
                if hit:
                    # Do not re-fire an exit the broker keeps refusing. See the
                    # breaker at the top of this module: NAUKRI's square-off was
                    # rejected for margin and the 1s loop resent it 60+ times in
                    # 90 seconds, none of which could ever fill.
                    _skip, _fails = _exit_blocked(p["id"])
                    if _skip:
                        continue
                    _pend = _exit_pending.get(p["id"])
                    if _pend:
                        import time as _t_p
                        _waited = _t_p.time() - _pend[1]
                        if _waited > EXIT_PENDING_ALERT_S:
                            log.error("LIVE_EXIT_STUCK_PENDING",
                                      uid=uid, sym=sym, display=p.get("display"),
                                      ord_num=_pend[0], waited_s=round(_waited),
                                      detail="an accepted square-off has not "
                                             "filled and is holding margin — "
                                             "cancel it at the broker; sending "
                                             "another would only reserve more")
                            _exit_pending[p["id"]] = (_pend[0], _t_p.time())
                        continue
                    exit_side = "SELL" if (p["side"] or "BUY").upper() == "BUY" else "BUY"
                    qty = int(p["qty"])
                    # Prefer the broker's product for THIS open row; fall back
                    # through Overnight → Intraday on product rejects so SL /
                    # target / trail actually fill (see execute.place_order_with_product_fallback).
                    broker_prod = (held.get(sym) or {}).get("product")
                    preferred = execute.normalize_product(broker_prod or "Overnight")
                    # `hit` is this loop's exit label ("SL_HIT" / "TRAIL_SL" /
                    # "TARGET_HIT"). It was written as `reason` on 2026-08-20 —
                    # a name that does not exist here — so this line raised
                    # NameError on EVERY real exit and the whole square-off was
                    # abandoned. Python evaluates arguments BEFORE the call, so
                    # it raised even with the guard switched OFF: the flag being
                    # 1 did not protect anything. BANKNIFTY26AUG57700CE sat 121
                    # ticks past its stop (285.00 operator-set, price 283.00)
                    # while `exit_monitor_error: name 'reason' is not defined`
                    # scrolled past once a second.
                    if _auto_exit_blocked(uid, sym, hit, qty=qty,
                                          sleeve_off=_sleeve_off,
                                          stop=round(stop, 2), ltp=round(ltp, 2),
                                          display=p.get("display")):
                        continue
                    res = await execute.place_order_with_product_fallback(
                        sym=sym, qty=qty, side=exit_side, order_type="MKT",
                        product=preferred)
                    used_prod = res.get("productUsed") or preferred
                    units = execute.units_for(sym, qty, p["exchange"])
                    pnl = round((ltp - entry) * units *
                                (1 if (p["side"] or "BUY").upper() == "BUY" else -1), 2)
                    await book.record(uid, sym=sym, display=p.get("display"),
                                      side=exit_side, qty=qty, product=used_prod,
                                      order_type="MKT", price=ltp, exchange=p.get("exchange"),
                                      segment="MCX" if p["exchange"] == "MCX" else "FNO",
                                      result={**res, "exit": hit}, strategy=f"exit:{hit}")
                    if not res.get("ok"):
                        _n = _exit_failed(p["id"])
                        if _n == EXIT_FAIL_ALERT_AT or _n % 20 == 0:
                            log.error("LIVE_EXIT_REPEATEDLY_REFUSED",
                                      uid=uid, sym=sym, display=p.get("display"),
                                      qty=qty, reason=hit, failures=_n,
                                      broker_said=str(res.get("reason"))[:160],
                                      detail="the broker keeps refusing this "
                                             "square-off — the position is OPEN "
                                             "and UNPROTECTED and needs an "
                                             "operator, not another retry")
                            try:
                                from app.services import ops_alert as _oa3
                                _oa3.notify_real_trade(
                                    side="EXIT-FAILED", symbol=sym, qty=qty,
                                    price=round(ltp, 2), uid=uid,
                                    reason=f"{hit} refused x{_n}: "
                                           f"{str(res.get('reason'))[:70]}",
                                    order_num="")
                            except Exception:  # noqa: BLE001
                                pass
                    # ACCEPTED IS NOT FILLED (2026-08-17).
                    #
                    # `ok` means the OMS took the order, not that the position
                    # left the account. Samco returns
                    #     status: "Order Placed Successfully"
                    # alongside
                    #     reason: "Required margin exceeds available margin"
                    # on the SAME response, so acceptance says very little.
                    #
                    # Closing the row on acceptance made our book disagree with
                    # the broker: at 11:53:47 AUBANK was marked CLOSED, never
                    # filled, and the reconcile sweep re-adopted it seconds later
                    # as a fresh row. That churn is the phantom-position problem
                    # from this morning seen from the other end, and it is why a
                    # position the operator had watched exit kept reappearing.
                    #
                    # So confirm against the broker's own position book before
                    # closing. If the contract is still held, the exit did not
                    # complete: leave the row OPEN and managed, and let the
                    # breaker pace the retries.
                    _filled = False
                    if res.get("ok"):
                        try:
                            _chk = await samco3.positions()
                            _still = next(
                                (int(float(_c.get("qty") or 0))
                                 for _c in (_chk.get("positions") or [])
                                 if str(_c.get("sym")) == sym), 0)
                            _filled = _still < qty
                            if not _filled:
                                import time as _t_pf
                                _exit_pending[p["id"]] = (
                                    str(res.get("ordNum") or ""), _t_pf.time())
                                _n = _exit_failed(p["id"])
                                log.error(
                                    "LIVE_EXIT_ACCEPTED_BUT_NOT_FILLED",
                                    uid=uid, sym=sym, display=p.get("display"),
                                    qty=qty, still_held=_still, reason=hit,
                                    ord_num=res.get("ordNum"), failures=_n,
                                    detail="broker accepted the square-off but "
                                           "still holds the position — keeping "
                                           "the row OPEN and managed")
                        except Exception as _e:  # noqa: BLE001
                            # Cannot confirm → assume filled, which is the
                            # pre-existing behaviour. Never leave a row open on
                            # a read failure alone; the reconcile sweep will
                            # re-adopt it if we are wrong.
                            _filled = True
                            log.warning("exit_fill_check_failed", uid=uid,
                                        sym=sym, err=str(_e)[:110])
                    if res.get("ok") and _filled:
                        # Only mark closed on a CONFIRMED square-off — else the
                        # position is still open and MUST keep being managed
                        # (retry the exit next tick, subject to the breaker).
                        _exit_succeeded(p["id"])
                        _exit_pending.pop(p["id"], None)
                        await book.close_position(p["id"], round(ltp, 2), hit, pnl)
                        log.warning("LIVE_EXIT", uid=uid, sym=sym, reason=hit, ltp=ltp,
                                    pnl=pnl, ord_num=res.get("ordNum"), product=used_prod)
                        # Mac banner on the SELL side too (2026-08-06). A fill
                        # that closes real money matters at least as much as one
                        # that opens it — the P&L is only known here.
                        try:
                            from app.services import ops_alert as _oa2
                            _sign = "+" if (pnl or 0) >= 0 else "-"
                            _oa2.notify_real_trade(
                                side="SELL", symbol=sym, qty=int(p.get("qty") or 0),
                                price=round(ltp, 2), uid=uid,
                                reason=f"{hit} · P&L {_sign}\u20b9{abs(pnl or 0):,.0f}",
                                order_num=str(res.get("ordNum") or ""))
                        except Exception:  # noqa: BLE001 — never break the exit
                            pass
                        exited.append({"sym": sym, "reason": hit, "pnl": pnl})
                    else:
                        log.error("LIVE_EXIT_FAILED", uid=uid, sym=sym, reason=hit,
                                  err=res.get("reason"), product=used_prod)
                                  # stays OPEN, retried next tick
        finally:
            _restore(prev)
        return {"checked": len(positions), "exited": exited}
    except Exception as e:  # noqa: BLE001
        log.error("exit_monitor_error", uid=uid, err=str(e)[:200])
        return {"checked": 0, "error": str(e)[:200]}


_MANAGED_EXCH = {"MCX", "MFO", "NFO", "BFO"}   # derivative segments we can trail


async def reconcile(uid: str) -> dict[str, Any]:
    """Adopt untracked REAL derivative positions — ones opened MANUALLY (or
    outside the sleeve) — into live_positions, so they SHOW in the portal AND get
    managed by the exit monitor (trailing SL / target). Equity/cash positions are
    reported but NOT adopted (option exit logic doesn't apply to a share). SL /
    target are left to the profile envelope; set a per-position SL to override."""
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"adopted": [], "skipped": [], "reason": "no session"}
    prev = _bind_own(uid, own)
    try:
        pos = await samco3.positions()
    except Exception as e:  # noqa: BLE001
        _restore(prev)
        return {"adopted": [], "skipped": [], "reason": f"positions read failed: {str(e)[:120]}"}
    finally:
        _restore(prev)

    tracked = {p["sym"]: p for p in await book.open_live_positions(uid)}
    adopted, skipped, synced = [], [], []
    for p in (pos.get("positions") or []):
        sym = p.get("sym")
        qty = int(p.get("qty") or 0)
        exch = (p.get("exchange") or "").upper()
        if not sym or qty == 0:
            continue
        if sym in tracked:
            # Already tracked — snap our entry to the broker's ACTUAL fill so
            # SL/target/trailing use the real cost basis (fill settles a moment
            # after the order, so the placement-time estimate can be off).
            # Prefer THIS position's own order fill over the broker's avgPrice:
            # avgPrice is a DAY AVERAGE across every trade in the symbol, so after
            # a round-trip it describes no real position (2026-07-16: a SENSEX leg
            # bought at 95.00 showed avgPrice 114.92 because an earlier buy at
            # 134.85 had already been closed — snapping to it would have put the
            # stop ABOVE the market and squared the position off instantly).
            avg = 0.0
            _on = tracked[sym].get("ord_num")
            if _on:
                try:
                    avg = float(await execute.fill_price_for(str(_on), tries=1) or 0)
                except Exception:  # noqa: BLE001
                    avg = 0.0
            if avg <= 0:            # adopted/manual positions have no order of ours
                avg = float(p.get("avgPrice") or 0)
            cur = float(tracked[sym].get("entry_price") or 0)
            if avg > 0 and abs(avg - cur) >= 0.01:
                await book.update_entry_price(int(tracked[sym]["id"]), round(avg, 2))
                synced.append({"sym": sym, "was": cur, "now": round(avg, 2)})
                log.warning("LIVE_ENTRY_SYNCED", uid=uid, sym=sym, was=cur, now=avg)
            # Sync qty too: the user may have ADDED lots to this open contract.
            # Without this the exit monitor sells only the ORIGINAL lot count and
            # leaves the added lots unmanaged on real money (2026-07-27).
            cur_qty = int(tracked[sym].get("qty") or 0)
            # ...unless a PARTIAL booking just reduced our row and the broker
            # read hasn't caught up yet — that mismatch is lag, not an added
            # lot, and syncing it back up would make the next exit over-sell
            # (see _partial_pending). Cleared on confirmation or after grace.
            _pp = _partial_pending.get((uid, sym))
            if _pp is not None:
                _exp_qty, _at = _pp
                if qty == _exp_qty or (_time.time() - _at) > PARTIAL_SYNC_GRACE_S:
                    _partial_pending.pop((uid, sym), None)
                elif qty != cur_qty:
                    log.info("live_qty_sync_deferred", uid=uid, sym=sym,
                             broker_qty=qty, tracked_qty=cur_qty,
                             expected_after_partial=_exp_qty,
                             detail="partial tranche sell not yet reflected at broker")
                    continue
            if qty > 0 and qty != cur_qty:
                await book.update_qty(int(tracked[sym]["id"]), qty)
                synced.append({"sym": sym, "was_qty": cur_qty, "now_qty": qty})
                log.warning("LIVE_QTY_SYNCED", uid=uid, sym=sym, was=cur_qty, now=qty)
            continue
        if exch not in _MANAGED_EXCH:
            skipped.append({"sym": sym, "display": p.get("display"),
                            "why": f"{exch or '?'} — not a managed derivative"})
            continue
        entry = float(p.get("avgPrice") or 0)
        if entry <= 0:
            skipped.append({"sym": sym, "display": p.get("display"), "why": "no avg price"})
            continue
        side = (p.get("side") or "BUY").upper()
        # ENTRY BASIS (user 2026-07-30: "sl and target should be based on the
        # order entered and not based on the average price").
        #
        # `avgPrice` is the broker's DAY AVERAGE across every trade in the
        # symbol, so after a round-trip it describes no position that exists.
        # SENSEX26JUL77700PE read avgPrice 69.07 while the lots had just been
        # bought near 48.3 — because two earlier round-trips at 153.85 and 84.18
        # were still in that average. Every stop derived from it sat ABOVE the
        # market, and three positions were liquidated within seconds of adoption.
        # The `already tracked` branch above has guarded against exactly this
        # since 2026-07-16; adoption never got the same treatment.
        #
        # Preference order: the ACTUAL fill from the order book, else the live
        # LTP (adoption runs every tick, so a manual buy is seen within ~30s and
        # LTP is a close proxy for what was paid), else the day average.
        _basis = "avgPrice"
        try:
            _fill = await execute.external_fill_price(
                qty=abs(qty), side=side, exchange=(exch or ""))
            if _fill and _fill > 0:
                entry, _basis = float(_fill), "order-book fill"
            else:
                # No unambiguous fill (several same-qty orders today). Fall back
                # to LTP only when this symbol ALREADY round-tripped today —
                # that is precisely when the day average is polluted.
                from app.database import client as _db
                from app.repositories import users as _users
                _prior = await _db.query_one(
                    "SELECT COUNT(*) AS n FROM live_positions WHERE user_id=:u "
                    "AND sym=:s AND status='CLOSED' AND DATE(opened_at)=UTC_DATE()",
                    {"u": await _users.ensure_user(uid), "s": sym})
                if int((_prior or {}).get("n") or 0) > 0:
                    _ltp = float((await samco3.get_quote(sym)).get("ltp") or 0)
                    if _ltp > 0:
                        entry, _basis = _ltp, "live LTP (day average polluted)"
        except Exception as e:  # noqa: BLE001 — never block adoption on a lookup
            log.info("adopt_entry_basis_failed", uid=uid, sym=sym, err=str(e)[:110])
        if _basis != "avgPrice":
            log.warning("LIVE_ADOPT_ENTRY_BASIS", uid=uid, sym=sym,
                        display=p.get("display"), avg_price=float(p.get("avgPrice") or 0),
                        used=round(entry, 2), basis=_basis)
        # ADOPTION STOP (2026-07-30). Adopting with sl=None makes the exit
        # monitor derive the stop from ENTRY — but a manually-bought position may
        # ALREADY be below that level when we first see it, in which case the
        # very next tick liquidates it. SENSEX26JUL77700PE was adopted at 13:39:20
        # with entry 84.18 (stop 71.55) while the option traded at ~56, and was
        # sold 11 SECONDS later for −₹1,109. The position was past its stop before
        # Green Book ever saw it; applying that stop retroactively is not risk
        # management, it's an instant liquidation of someone else's trade.
        #
        # So when the entry-derived stop is already breached, seed a per-position
        # stop from the CURRENT price instead: the position gets the same
        # percentage of room it would have had if we'd opened it here, and the
        # trail ratchets up from there. An operator SL set via /position/protect
        # still overrides this. Positions that are healthy on adoption are
        # untouched (sl stays None → normal envelope).
        _adopt_sl = None
        try:
            _ltp = float((await samco3.get_quote(sym)).get("ltp") or 0)
            if _ltp > 0 and entry > 0:
                from app.services import segment_prefs as _segp
                # Classify on the DISPLAY, never the bare token — a token like
                # 1141257_BFO carries no underlying, so it would silently take
                # the wrong segment's stop percentage.
                _seg = _segp.classify(symbol=(p.get("display") or sym),
                                      exchange=(exch or ""))
                _slp = float((await _segp.resolve(uid, _seg)).get("slPct") or 20) / 100
                _entry_stop = entry * (1 - _slp)
                if _ltp <= _entry_stop:            # already past the entry-based stop
                    _adopt_sl = round(_ltp * (1 - _slp), 2)
                    log.warning("LIVE_ADOPT_STOP_RESEEDED", uid=uid, sym=sym,
                                display=p.get("display"), entry=entry, ltp=_ltp,
                                entry_stop=round(_entry_stop, 2), seeded_sl=_adopt_sl,
                                msg="adopted below its entry stop — stop re-seeded "
                                    "from current price to avoid instant square-off")
        except Exception as e:  # noqa: BLE001 — never block an adoption on a quote read
            log.info("adopt_stop_reseed_skipped", uid=uid, sym=sym, err=str(e)[:110])
        pid = await book.record_position(
            uid, sym=sym, display=p.get("display"), side=side, qty=abs(qty),
            exchange=("MCX" if exch in ("MCX", "MFO") else exch),
            entry_price=entry, sl=_adopt_sl, target=None, trail_pct=0.20, ord_num=None,
            why="Manually opened (outside Green Book) — adopted for management",
            # An adopted trade has no engine evidence — record that explicitly
            # rather than leaving the field null and ambiguous.
            drivers=[{"title": "Opened manually outside Green Book",
                      "source": "adoption", "score": None}])
        adopted.append({"sym": sym, "display": p.get("display"), "entry": entry,
                        "qty": abs(qty), "side": side, "id": pid})
        log.warning("LIVE_RECONCILE_ADOPT", uid=uid, sym=sym, display=p.get("display"),
                    entry=entry, qty=abs(qty))
    return {"adopted": adopted, "skipped": skipped, "synced": synced}


async def exit_all(uid: str) -> dict[str, Any]:
    """EMERGENCY: square off EVERY open real position now (user 2026-07-31).

    One button for "I'm done, get me flat" — the case where you do not want to
    close six positions one at a time while the tape moves. Each leg goes through
    the SAME exit_position path the manual close uses (opposite-side MKT for the
    full broker qty, tracked row closed), so there is no second, less-tested
    order path for the moment that matters most.

    Sequential on purpose: firing six market orders concurrently into one account
    invites partial fills and margin races. One failure never stops the rest —
    every leg is attempted and reported, because a half-finished emergency exit
    is worse than a slow one. Never gated on the sleeve kill switch: an open
    position must always be closable.
    """
    positions = await book.open_live_positions(uid)
    if not positions:
        return {"ok": True, "closed": 0, "results": [], "reason": "nothing open"}
    log.warning("LIVE_EXIT_ALL_REQUESTED", uid=uid, n=len(positions),
                syms=[p.get("sym") for p in positions])
    results: list[dict[str, Any]] = []
    for p in positions:
        sym = str(p.get("sym") or "")
        if not sym:
            continue
        try:
            r = await exit_position(uid, sym)
        except Exception as e:  # noqa: BLE001 — one failure must not strand the rest
            r = {"ok": False, "reason": str(e)[:140]}
        results.append({"sym": sym, "display": p.get("display"),
                        "ok": bool(r.get("ok")), "ordNum": r.get("ordNum"),
                        "reason": r.get("reason")})
    closed = sum(1 for r in results if r["ok"])
    log.warning("LIVE_EXIT_ALL_DONE", uid=uid, requested=len(results), closed=closed,
                failed=[r for r in results if not r["ok"]])
    return {"ok": closed == len(results), "closed": closed,
            "requested": len(results), "results": results}


async def exit_position(uid: str, sym: str) -> dict[str, Any]:
    """Square off ONE real open position NOW (user-initiated from the live UI).
    Places an opposite-side MKT order for the FULL broker qty — the exact call
    the exit monitor uses — and closes the tracked book row. Real money. Never
    gated on the sleeve enable flag: an open position must always be closable."""
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"ok": False, "reason": "no Samco session"}
    prev = _bind_own(uid, own)
    try:
        pos = await samco3.positions()
        bp = next((p for p in (pos.get("positions") or [])
                   if p.get("sym") == sym and int(p.get("qty") or 0) != 0), None)
        if not bp:
            return {"ok": False, "reason": "position not open at the broker"}
        qty = abs(int(bp.get("qty") or 0))
        is_buy = (bp.get("side") or "BUY").upper() == "BUY"
        exit_side = "SELL" if is_buy else "BUY"
        exch = (bp.get("exchange") or "").upper()
        ltp = float(bp.get("ltp") or 0)
        preferred = execute.normalize_product(bp.get("product") or "Overnight")
        res = await execute.place_order_with_product_fallback(
            sym=sym, qty=qty, side=exit_side, order_type="MKT", product=preferred)
        used_prod = res.get("productUsed") or preferred
    finally:
        _restore(prev)
    if not res.get("ok"):
        log.warning("LIVE_EXIT_MANUAL_FAILED", uid=uid, sym=sym, reason=res.get("reason"),
                    product=res.get("productUsed"))
        return {"ok": False, "sym": sym, "qty": qty,
                "reason": res.get("reason") or res.get("statusMessage") or "order rejected"}
    # Close the tracked row (best-effort; the exit monitor also reconciles closes).
    try:
        lp = next((p for p in await book.open_live_positions(uid) if p["sym"] == sym), None)
        if lp:
            entry = float(lp.get("entry_price") or 0)
            units = execute.units_for(sym, qty, exch)
            pnl = round((ltp - entry) * units * (1 if is_buy else -1), 2)
            await book.record(uid, sym=sym, display=lp.get("display"), side=exit_side,
                              qty=qty, product=used_prod, order_type="MKT", price=ltp,
                              exchange=lp.get("exchange"),
                              segment="MCX" if lp.get("exchange") == "MCX" else "FNO",
                              result={**res, "exit": "MANUAL_UI"}, strategy="exit:MANUAL_UI")
            await book.close_position(int(lp["id"]), round(ltp, 2), "MANUAL_UI", pnl)
    except Exception as e:  # noqa: BLE001 — order already placed; book close is best-effort
        log.warning("manual_exit_book_close_failed", uid=uid, sym=sym, err=str(e)[:120])
    log.warning("LIVE_EXIT_MANUAL", uid=uid, sym=sym, qty=qty, ord_num=res.get("ordNum"))
    return {"ok": True, "sym": sym, "qty": qty, "ordNum": res.get("ordNum")}


async def place_approved(uid: str, candidate: dict[str, Any],
                         strategy: str | None = None) -> dict[str, Any]:
    """Place a phone-APPROVED live order: re-run preflight (funds/caps/breaker
    may have changed since it was proposed), bind the user's own session, and
    fire it with approved=True (bypasses the approval gate)."""
    pre = await preflight(uid)
    if not pre.get("ok"):
        return {"ok": False, "reason": pre.get("reason")}
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"ok": False, "reason": "no session"}
    prev = _bind_own(uid, own)
    try:
        risk = float((pre.get("settings") or {}).get("perTradeRiskInr") or 2000)
        avl = float(pre.get("cash") or pre.get("funds") or 0)
        return await execute.place_live(uid, candidate, per_trade_risk_inr=risk,
                                        avl_funds=avl, strategy=strategy, approved=True)
    finally:
        _restore(prev)


async def place_manual(uid: str, candidate: dict[str, Any], *,
                       lots: int | None = None,
                       strategy: str | None = None) -> dict[str, Any]:
    """Place a REAL order the user asked for by hand (the BUY button on the
    Signals page), at their chosen lot count.

    Deliberate gate split (user directive 2026-07-29). A manual buy SKIPS the
    ADVISORY filters — the LLM judge, the conviction threshold, staleness — that
    live upstream in ``auto_trader``. Those exist to decide what the machine
    fires unattended; when the user picks a signal off the screen themselves,
    that judgement is theirs, and a button that answers "AI judge held it" is
    useless. It does NOT skip any RISK gate: preflight (kill switch, master
    switch, session, daily order cap, consecutive-loss breaker, funds) runs
    first, then place_live enforces the segment kill switch, strict
    one-position-per-contract, the trading window and the margin/sizing cap —
    identical to an auto-fire.

    ``approved=True`` because the click IS the approval; re-prompting the user's
    phone for an order they just tapped would be nonsense. Sends nothing and
    returns a reason when any gate refuses."""
    pre = await preflight(uid)
    if not pre.get("ok"):
        return {"ok": False, "reason": pre.get("reason")}
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"ok": False, "reason": "no Samco trading session — log in again"}
    prev = _bind_own(uid, own)
    try:
        risk = float((pre.get("settings") or {}).get("perTradeRiskInr") or 2000)
        avl = float(pre.get("cash") or pre.get("funds") or 0)
        res = await execute.place_live(
            uid, candidate, per_trade_risk_inr=risk, avl_funds=avl,
            strategy=strategy or "manual", approved=True, lots=lots)
    finally:
        _restore(prev)
    log.warning("LIVE_ORDER_MANUAL", uid=uid, symbol=candidate.get("symbol"),
                option=candidate.get("optionSymbol"), lots=lots,
                ok=res.get("ok"), ord_num=res.get("ordNum"),
                reason=(res.get("reason") or "")[:120])
    return res


async def squareoff_stale(uid: str, reason: str = "STALE_SQUAREOFF") -> dict[str, Any]:
    """Force-close LIVE positions carried over from a PRIOR IST day — the strict
    no-overnight-F&O rule for the live sleeve (mirrors the paper stale sweep, and
    reuses its exact prior-day test so the two agree). TODAY's positions are NEVER
    touched — only a confirmed prior-day open triggers a real market square-off.
    NOT run while the account's sleeve is OFF (2026-08-24). It used to run
    "regardless of the entry kill switch, open risk is always managed" — the
    operator has since scoped OFF to mean the engine places no real order on
    that account, and this sweep places one. The consequence is stated on the
    switch: a position held on an OFF account carries until closed by hand."""
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"closed": [], "reason": "no session"}
    stale = await book.stale_live_positions(uid)   # DB-clock prior-day filter
    if not stale:
        return {"closed": []}
    try:
        _sleeve_off = not bool((await live_settings.get(uid)).get("enabled"))
    except Exception as e:  # noqa: BLE001
        # FAIL OPEN, LOUDLY — the same reasoning as freeze.state(). Failing
        # closed here would strand a prior-day position with no stop on a DB
        # hiccup. A block is a deliberate act; never infer it from a failure.
        log.warning("stale_squareoff_sleeve_read_failed", uid=uid, err=str(e)[:120])
        _sleeve_off = False
    prev = _bind_own(uid, own)
    closed = []
    try:
        # Broker product map so we square off with the same prdTyp the position
        # is held under (Intraday vs Overnight) — critical for MCX carry + stock
        # options that reject NRML on expiry.
        try:
            bpos = await samco3.positions()
            held_prod = {bp.get("sym"): bp.get("product")
                         for bp in (bpos.get("positions") or [])}
        except Exception:  # noqa: BLE001
            held_prod = {}
        for p in stale:
            sym = p["sym"]
            # CARRY-FORWARD applies here too (2026-08-07). This sweep exists to
            # enforce "no overnight F&O", and it runs at 08:55 — so a position
            # deliberately held overnight would be force-closed the next morning
            # by a different code path than the one the exemption was added to.
            # The exemption has to hold on EVERY path that can flatten it, or it
            # is not an exemption at all.
            if _carry_forward(uid, sym, p.get("display")):
                log.warning("LIVE_CARRY_FORWARD_STALE", uid=uid, sym=sym,
                            display=p.get("display"),
                            detail="exempt from the pre-open stale sweep — held by config")
                continue
            side = (p["side"] or "BUY").upper()
            exit_side = "SELL" if side == "BUY" else "BUY"
            qty = int(p["qty"])
            preferred = execute.normalize_product(held_prod.get(sym) or "Overnight")
            if _auto_exit_blocked(uid, sym, reason, sleeve_off=_sleeve_off,
                                  qty=qty):
                continue
            res = await execute.place_order_with_product_fallback(
                sym=sym, qty=qty, side=exit_side, order_type="MKT",
                product=preferred)
            used_prod = res.get("productUsed") or preferred
            if not res.get("ok"):
                log.error("LIVE_STALE_SQUAREOFF_FAILED", uid=uid, sym=sym,
                          err=res.get("reason"), product=used_prod)
                          # stays OPEN, retried next run
                continue
            try:
                q = await samco3.get_quote(sym)
                ltp = float(q.get("ltp") or 0) or float(p["entry_price"] or 0)
            except Exception:  # noqa: BLE001
                ltp = float(p["entry_price"] or 0)
            entry = float(p["entry_price"] or 0)
            units = execute.units_for(sym, qty, p["exchange"])
            pnl = round((ltp - entry) * units * (1 if side == "BUY" else -1), 2)
            await book.record(uid, sym=sym, display=p.get("display"), side=exit_side,
                              qty=qty, product=used_prod, order_type="MKT", price=ltp,
                              exchange=p.get("exchange"),
                              segment="MCX" if p["exchange"] == "MCX" else "FNO",
                              result={**res, "exit": reason}, strategy=f"exit:{reason}")
            await book.close_position(p["id"], round(ltp, 2), reason, pnl)
            closed.append({"sym": sym, "pnl": pnl})
            log.warning("LIVE_STALE_SQUAREOFF", uid=uid, sym=sym, pnl=pnl, ltp=ltp,
                        product=used_prod)
    finally:
        _restore(prev)
    return {"closed": closed}


async def status(uid: str) -> dict[str, Any]:
    """Full live-sleeve picture for the UI — settings, real funds, caps, and
    exactly why a real order can or can't fire right now."""
    pre = await preflight(uid)
    s = pre.get("settings") or await live_settings.get(uid)
    n = await book.orders_today(uid)
    return {
        "settings": s,
        "ready": pre["ok"],
        "reason": pre["reason"],
        "realFundsInr": pre.get("funds"),
        "dayPnlInr": pre.get("dayPnl"),
        "ordersToday": n,
        "dryRun": live_config.DRY_RUN,
        "masterEnabled": live_config.master_enabled(),
        "circuit": samco3.circuit_state(),   # backoff state (open ⇒ Samco paused)
        "sessionHealth": session_health.state(uid),  # keep-alive/expiry watch
        "consecutiveLosses": await book.consecutive_losses_today(uid),
        "maxConsecutiveLosses": s.get("maxConsecutiveLosses"),
    }


async def readiness(uid: str) -> dict[str, Any]:
    """Morning go/no-go checklist — every gate that must hold for the live sleeve
    to trade at market open, each with a pass/fail and a plain-English detail.
    Powers the frontend readiness panel so the user knows at a glance the system
    is up (and, if not, exactly what to fix — usually the daily Samco re-login)."""
    s = await live_settings.get(uid)
    checks: list[dict[str, Any]] = []

    def add(key, label, ok, detail, fix=None):
        checks.append({"key": key, "label": label, "ok": bool(ok),
                       "detail": detail, "fix": fix})

    # 1. Server-side switches (no session needed)
    add("master", "Live execution enabled", live_config.master_enabled(),
        "on" if live_config.master_enabled() else "server master switch OFF",
        None if live_config.master_enabled() else "set ITB_LIVE_EXECUTION_ENABLED=1 + restart")
    add("realOrders", "Real orders (not simulation)", not live_config.DRY_RUN,
        "live" if not live_config.DRY_RUN else "DRY-RUN — orders would be simulated",
        None if not live_config.DRY_RUN else "set ITB_LIVE_DRY_RUN=0 + restart")
    add("sleeve", "Sleeve armed (kill switch)", s["enabled"],
        "armed" if s["enabled"] else "OFF",
        None if s["enabled"] else "turn the sleeve ON")

    # 2. Session + funds (the daily re-login gate)
    own = await samco_auth.get_token_for(uid)
    funds = cash = day_pnl = None
    if not own:
        add("session", "Samco session", False, "not logged in",
            "sign into your Samco account in the app")
    else:
        prev = _bind_own(uid, own)
        try:
            f = await samco3.account_summary(s["fundSegment"])
            p = await samco3.funds_pnl(s["fundSegment"])
            funds = float(f.get("avlToTrade") or 0)
            cash = float(f.get("cashBal") or 0)
            day_pnl = p["relPnL"] + p["unRelPnL"]
            add("session", "Samco session", True, "valid")
        except Exception:  # noqa: BLE001
            add("session", "Samco session", False, "EXPIRED (overnight)",
                "re-login to Samco — expires daily")
        finally:
            _restore(prev)

    if funds is not None:
        add("funds", "Funds available", funds >= MIN_FUNDS_INR,
            f"₹{funds:,.0f} to trade · ₹{cash:,.0f} cash")

    # 3. Capacity + safety gates
    n = await book.orders_today(uid)
    add("capacity", "Daily entry slots", n < s["maxOrdersPerDay"],
        f"{n}/{s['maxOrdersPerDay']} used")
    streak = await book.consecutive_losses_today(uid)
    mcl = int(s.get("maxConsecutiveLosses") or 0)
    add("breaker", "Circuit breaker", (mcl == 0 or streak < mcl),
        f"{streak}/{mcl} losses today" if mcl else "off")
    if day_pnl is not None:
        add("dayloss", "Day-loss cap", day_pnl > -abs(s["dayLossCapInr"]),
            f"day P&L ₹{day_pnl:,.0f} (cap −₹{s['dayLossCapInr']:,.0f})")
    cb = samco3.circuit_state()
    add("samco", "Samco API", not cb.get("open"),
        "ok" if not cb.get("open") else f"backing off {cb.get('cooldownRemaining')}s")

    ready = all(c["ok"] for c in checks)
    return {"ready": ready, "checks": checks,
            "summary": "Ready for market open" if ready
                       else f"{sum(1 for c in checks if not c['ok'])} item(s) need attention"}
