"""
End-of-day squareoff. Closes every open paper position at 15:10 IST.
Python port of `src/core/eod.js`.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from . import paper_broker
from . import samco_auth
from app.repositories import users as users_data
from .user_context import using_uid

log = structlog.get_logger("eod")

IST = ZoneInfo("Asia/Kolkata")


# ── Session-close registry — the ONE source of truth for when each
# exchange's session ends (IST). EOD square-off closes a position ONLY
# after its exchange's session has ended, so equities (15:30) and MCX
# commodities (23:30) each get squared off at their OWN close instead of
# everything being flattened at 15:25 (the bug that closed live MCX
# positions 8h early, 2026-07-03). Add an exchange here and it's handled
# everywhere — no new cron, no per-exchange special-casing. ──
def mcx_squareoff_hm() -> tuple[int, int]:
    """MCX square-off (HH, MM) IST — ONE setting, ITB_MCX_SQUAREOFF, read by the
    paper session table, the paper square-off cron and the live sleeve's
    force-close window, so paper and real money cannot drift apart.
    22:35 since 2026-11-17 (operator: "the autosquare of MCX is 10.35 pm");
    23:20 before that (user rule 2026-08-03)."""
    try:
        hh, mm = os.getenv("ITB_MCX_SQUAREOFF", "22:35").split(":")
        return int(hh), int(mm)
    except Exception:  # noqa: BLE001 — a typo must not move the square-off
        return 22, 35


EXCHANGE_SESSION_CLOSE: dict[str, tuple[int, int]] = {
    "NSE": (15, 30), "BSE": (15, 30),
    "NFO": (15, 30), "BFO": (15, 30),
    "CDS": (17, 0),          # currency derivatives
    # 23:20, not the 23:30 print (user rule 2026-08-03): every MCX position must
    # be FLAT by 23:20. _PRE_CLOSE_BUFFER_MIN pulls the sweep 5 min earlier still.
    "MCX": mcx_squareoff_hm(),   # commodities — flat by ITB_MCX_SQUAREOFF (22:35)
}
# How early the sweep may act, in minutes before the exchange's print.
#
# RAISED 5 → 20 on 2026-09-01, because the equity EOD cron was moved to 15:10
# (user rule 2026-08-05) and this threshold was left at 15:30-5 = 15:25. So the
# 15:10 job called squareoff_ended_sessions(), _ended_exchanges() returned an
# EMPTY set, and it returned {} before even logging — every weekday, silently.
# Nothing else sweeps NFO: the only other session job is MCX-only at 23:20.
# Net effect, combined with the MIS_CUTOFF_1510 label bug, was that NFO
# positions were NEVER squared off intraday and survived to the next morning's
# stale sweep (found live at 20:57 with the market shut since 15:30).
#
# 20 makes the threshold 15:10 for NSE/BSE/NFO/BFO, exactly matching the cron.
# THE CRON TIME AND THIS BUFFER ARE A PAIR — move one and you must move the
# other, or the sweep silently no-ops again. MCX is unaffected in practice: its
# threshold becomes 23:00 and its only trigger is the 23:20 job.
_PRE_CLOSE_BUFFER_MIN = 20


def _ended_exchanges(now=None) -> set[str]:
    """Exchanges whose session has closed (or closes within the buffer)
    as of ``now`` IST."""
    now = now or datetime.now(IST)
    now_hm = now.hour * 60 + now.minute
    return {ex for ex, (h, m) in EXCHANGE_SESSION_CLOSE.items()
            if now_hm >= h * 60 + m - _PRE_CLOSE_BUFFER_MIN}


async def squareoff_ended_sessions(reason: str = "EOD_SQUAREOFF") -> dict[str, Any]:
    """Square off positions ONLY for exchanges whose session has ended by
    now (session-aware EOD — 2026-07-03). Called by every EOD cron; each
    firing closes exactly the exchanges that just shut, leaving the ones
    still trading alone. Idempotent: an already-closed exchange has no
    open positions to act on."""
    ended = _ended_exchanges()
    if not ended:
        return {}
    log.info("eod_session_squareoff_start", t=datetime.now(IST).isoformat(),
             ended=sorted(ended))
    summary: dict[str, list[dict[str, Any]]] = {}
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await samco_auth.get_token_for(uid):
            continue
        try:
            with using_uid(uid):
                results = await paper_broker.square_off_all(
                    reason=reason, exchanges=ended)
                if results:
                    summary[uid] = results
        except Exception as e:
            log.error("eod_user_failed", uid=uid, err=str(e))
    log.info("eod_session_squareoff_done", users=len(summary), ended=sorted(ended))
    return summary


def scheduled_close_time(exchange: str, day) -> datetime:
    """When a position on `exchange` should have been flattened on `day` (IST,
    naive): the MCX square-off setting for MCX, otherwise the session close less
    the sweep buffer (15:10 for NSE/BSE F&O) — the same times the crons use."""
    ex = (exchange or "NFO").upper()
    if ex in ("MCX", "MFO"):
        h, m = mcx_squareoff_hm()
    else:
        h, m = EXCHANGE_SESSION_CLOSE.get(ex, (15, 30))
        total = h * 60 + m - _PRE_CLOSE_BUFFER_MIN
        h, m = divmod(total, 60)
    return datetime(day.year, day.month, day.day, h, m)


def _entry_ist(entry_time: Any) -> datetime | None:
    et = entry_time
    if isinstance(et, str):
        try:
            et = datetime.fromisoformat(et.replace("Z", "").strip())
        except ValueError:
            return None
    if not isinstance(et, datetime):
        return None
    from datetime import timezone as _tz
    if et.tzinfo is None:
        et = et.replace(tzinfo=_tz.utc)          # stored UTC-naive
    return et.astimezone(IST).replace(tzinfo=None)


async def settle_price_for_missed_close(pos: dict[str, Any]) -> tuple[float | None, str]:
    """The price a position SHOULD have closed at when downtime made us miss
    its scheduled square-off: the close of the 1-minute bar at that minute.
    Falls back to the last price the monitor recorded before the outage, and
    only then to a live quote. Never the next morning's price by default —
    that turned infrastructure outages into fake strategy losses."""
    from datetime import timezone as _tz
    from . import samco3
    ent = _entry_ist(pos.get("entryTime") or pos.get("entry_time"))
    if ent is not None:
        due = scheduled_close_time(pos.get("exchange") or "NFO", ent.date())
        if due > ent:
            try:
                bars = await samco3.candles(
                    pos["symbol"], start_iso=(due.replace(minute=0)).isoformat(),
                    end_iso=due.isoformat())
                cutoff = int(due.replace(tzinfo=_tz.utc).timestamp() * 1000)   # IST wall clock as UTC
                at = [b for b in bars if 0 < b.get("t", 0) <= cutoff and b.get("close", 0) > 0]
                if at:
                    return float(at[-1]["close"]), "scheduled_bar"
            except Exception as e:  # noqa: BLE001 — fall through to the last mark
                log.info("settle_bar_unavailable", symbol=pos.get("symbol"), err=str(e)[:120])
    last = float(pos.get("ltp") or 0)
    if last > 0:
        return last, "last_mark"
    return None, "live"


async def squareoff_stale_positions(reason: str = "STALE_SQUAREOFF") -> dict[str, Any]:
    """STRICT no-overnight-F&O rule (2026-07-07). Force-close any F&O/commodity
    position opened on a PRIOR IST day. This is the RECOVERY net the session
    crons lacked: they fire at a fixed 15:25/23:25 and skip users without a
    live Samco token — so a missed cron (backend down at 23:25) OR an expired
    token used to strand positions open for DAYS (found: SILVER100/ZINC/NATURALGAS
    opened 2026-07-03 still open on 2026-07-07). Runs on startup and at pre-open.

    Crucially, unlike the session sweep this does NOT require a Samco token — a
    PAPER position closes at its last cached LTP (paper_broker.close_position),
    so an expired token can no longer strand a position overnight."""
    summary: dict[str, list[dict[str, Any]]] = {}
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        try:
            # Bind a quote session so the missed-close bar can be read; without
            # one the settlement falls back to the last recorded mark.
            try:
                from . import samco3
                q = await samco_auth.quote_session_for(uid)
                if q:
                    samco3.set_session(*q)
            except Exception:  # noqa: BLE001
                pass
            with using_uid(uid):
                results = await paper_broker.square_off_all(
                    reason=reason, stale_only=True,
                    settle_price_for=settle_price_for_missed_close)
                if results:
                    summary[uid] = results
        except Exception as e:  # noqa: BLE001
            log.error("stale_squareoff_user_failed", uid=uid, err=str(e))
    if summary:
        # PAGE, DO NOT WHISPER (2026-09-01). This sweep firing is never routine:
        # it can only happen when a session-close cron did NOT run, which means
        # positions sat unmanaged through a closed market. It used to log at
        # info() and vanish.
        #
        # What that cost on 31-Aug: the whole stack was down overnight (a reboot
        # — /tmp/supervisor.log restarted at 09:17), so the 23:25 IST MCX
        # squareoff never ran. Six MCX positions entered around 10:30 were
        # flushed here the next morning at -16% to -18%: -Rs 298,153 in one
        # sweep, which then read as a strategy loss and made mcx-momentum — the
        # book's only positive-edge generator — look like its worst.
        # Three such incidents in 14 days totalled -Rs 385,058.
        #
        # MCX is the most exposed segment: its session runs to 23:30 IST, so any
        # evening outage straddles its close, and a wide (30%) stop will not
        # rescue a position drifting -18% overnight.
        closed = sum(len(v) for v in summary.values())
        pnl = sum(float(r.get("pnl") or 0) for v in summary.values() for r in v)
        log.warning(
            "STALE_SQUAREOFF_CARRIED_OVERNIGHT",
            users=len(summary), closed=closed, realised_pnl=round(pnl, 2),
            detail=("positions survived a MISSED session-close cron and were "
                    "force-flushed at boot — the stack was down when the market "
                    "closed. This P&L is an INFRASTRUCTURE artifact, not a "
                    "strategy result: exclude STALE_SQUAREOFF rows before "
                    "judging any generator. Check the wake-guard/heartbeat "
                    "launchd jobs."),
            symbols=[r.get("symbol") for v in summary.values() for r in v][:20])
    return summary


async def flag_expired_live_positions() -> list[dict[str, Any]]:
    """Report REAL-book rows still marked OPEN on a contract that no longer exists.

    An expired contract cannot be an open position: it has been settled or
    squared off, and it will never quote again. But `live_positions` keeps the
    row, so the panel shows phantom exposure and every "open real positions"
    read is wrong. Found 2026-09-01 with three rows OPEN — the broker reported
    ZERO — two of them on contracts that expired 26-Aug:

        LT26AUG4100CE       122639_NFO   opened 24-Aug   gone from ScripMaster
        SENSEX26AUG77200PE  826547_BFO   opened 27-Aug   gone from ScripMaster

    The 30-second `live_reconcile` job does not clear them because the live
    sleeve is OFF, and OFF means hands-off by directive — so this is reported,
    never auto-closed. Closing a real-money row from here would be guessing at
    a settlement we cannot see; a human reconciles it against the broker.

    Detection is deliberately unambiguous: the token is absent from ScripMaster,
    which is refreshed daily. No date parsing, no expiry arithmetic.
    """
    try:
        from app.database import client as db
        from app.live_sleeve.execute import contract_meta
        rows = await db.query(
            "SELECT id, user_id, sym, display, qty, opened_at "
            "FROM live_positions WHERE status = 'OPEN'")
    except Exception as e:  # noqa: BLE001 — a report must never break the caller
        log.info("expired_live_scan_failed", err=str(e)[:120])
        return []
    stale: list[dict[str, Any]] = []
    for r in rows:
        tok = r.get("sym") or ""
        try:
            if not tok or (contract_meta(tok) or {}).get("exp"):
                continue          # resolves fine → live contract, nothing to say
        except Exception:  # noqa: BLE001
            continue
        stale.append({"id": r.get("id"), "sym": tok, "display": r.get("display"),
                      "qty": r.get("qty"), "opened_at": str(r.get("opened_at"))})
    if stale:
        log.warning(
            "LIVE_POSITIONS_EXPIRED_CONTRACT",
            n=len(stale), rows=stale,
            detail=("real-book rows are OPEN on contracts absent from "
                    "ScripMaster — they cannot be open and cannot be priced. "
                    "Reconcile against the broker and close by hand; NOT "
                    "auto-closed because the live sleeve is OFF."))
    return stale


async def squareoff_all_users(product: str | None = None,
                              reason: str = "EOD_SQUAREOFF",
                              exchange: str | None = None) -> dict[str, Any]:
    """Run an EOD squareoff cron — closes every OPEN position across
    every authenticated user. When ``product`` is set, only positions
    of that product are closed (segment-specific cutoff per BRD 4.5.5);
    ``exchange`` filters the same way (MCX evening cutoff, 2026-07-03).
    """
    log.info("eod_squareoff_start", t=datetime.now(IST).isoformat(),
             product=product or "ALL", exchange=exchange or "ALL")
    summary: dict[str, list[dict[str, Any]]] = {}
    # NEVER INITIALISED UNTIL 2026-08-21. `leftover` is written inside the
    # per-user try (so a NameError there was swallowed as "eod_user_failed")
    # and read at the summary line BELOW the loop, which is not inside any
    # try — so every run of this function raised NameError AFTER doing the
    # square-offs but BEFORE the "positions survived TWO attempts" page could
    # fire. The one alert that exists for real overnight risk could never
    # reach the operator. Found by `ruff --select F821`.
    leftover: dict[str, list[str]] = {}
    for uid in await users_data.list_users():
        if not await users_data.is_onboarded(uid):
            continue
        if not await samco_auth.get_token_for(uid):
            continue
        try:
            with using_uid(uid):
                results = await paper_broker.square_off_all(
                    product=product, reason=reason, exchange=exchange)
                if results:
                    summary[uid] = results
                # FAILURES MUST BE LOUD (2026-08-05). square_off_all records
                # {"success": False, "error": ...} per position and returns it;
                # nothing ever read that, so a run in which EVERY close failed
                # still logged "eod_squareoff_done" and looked successful. On
                # 05-08 eight MIS positions survived the 15:20 sweep exactly this
                # way and were still open at 15:52 — carrying overnight risk that
                # the operator believed had been flattened.
                bad = [r for r in (results or []) if not r.get("success")]
                if bad:
                    log.error("eod_squareoff_failures", uid=uid, n=len(bad),
                              symbols=[r.get("symbol") for r in bad][:10],
                              first_error=str(bad[0].get("error"))[:160])

                # VERIFY, then RETRY ONCE. A sweep that reports success while
                # positions remain is worse than one that fails loudly: re-read
                # the book and try again before declaring the day flat.
                still = await paper_broker.get_positions()
                if product:
                    still = [x for x in still if x.get("product") == product]
                if exchange:
                    still = [x for x in still
                             if (x.get("exchange") or "").upper() == exchange.upper()]
                if still:
                    log.error("eod_squareoff_incomplete_retrying", uid=uid,
                              remaining=len(still),
                              symbols=[x.get("symbol") for x in still][:10])
                    retry = await paper_broker.square_off_all(
                        product=product, reason=reason, exchange=exchange)
                    summary.setdefault(uid, []).extend(retry or [])
                    left = await paper_broker.get_positions()
                    if product:
                        left = [x for x in left if x.get("product") == product]
                    if exchange:
                        left = [x for x in left
                                if (x.get("exchange") or "").upper() == exchange.upper()]
                    if left:
                        leftover[uid] = [x.get("symbol") for x in left]
                        log.error("EOD_SQUAREOFF_STILL_OPEN", uid=uid,
                                  remaining=len(left),
                                  symbols=leftover[uid][:10],
                                  msg="positions survived TWO square-off attempts "
                                      "— they will carry overnight unless closed by hand")
        except Exception as e:
            log.error("eod_user_failed", uid=uid, err=str(e))
    log.info("eod_squareoff_done", users=len(summary), product=product or "ALL",
             leftover_users=len(leftover) or None)
    if leftover:
        # A position that survives the sweep is real, unmanaged, overnight risk.
        # Page the operator rather than leave it in a log nobody greps.
        try:
            from app.services import ops_alert
            await ops_alert.alert(
                "eod_squareoff_incomplete",
                f"EOD square-off INCOMPLETE — {sum(len(v) for v in leftover.values())} "
                f"position(s) still open across {len(leftover)} account(s)",
                "; ".join(f"{u}: {', '.join(v[:6])}" for u, v in leftover.items()),
                priority="high")
        except Exception as e:  # noqa: BLE001
            log.warning("eod_alert_failed", err=str(e)[:110])
    return summary


async def squareoff_mcx_close() -> dict[str, Any]:
    """23:25 IST — square off MCX before the commodity session's 23:30
    close. The 15:25 equity sweep runs long before the MCX evening
    session, so evening commodity entries used to carry overnight with
    no rule closing them (found 2026-07-03: SILVER100 + GOLDTEN opened
    22:14 the night before were still open at the next day's open)."""
    return await squareoff_all_users(exchange="MCX", reason="MCX_EOD_SQUAREOFF")


async def squareoff_mis_cutoff() -> dict[str, Any]:
    """BRD 4.5.5 — 15:15 IST MIS-only cutoff. Samco enforces ~15:15
    intraday cutoff so we mirror it. F&O NRML continues until the
    general 15:25 sweep."""
    return await squareoff_all_users(product="MIS", reason="MIS_CUTOFF_1510")
