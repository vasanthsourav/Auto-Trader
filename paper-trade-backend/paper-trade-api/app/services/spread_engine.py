"""Credit-spread sleeve — Phase 3/4: the engine that runs the sleeve.

Ties the brain (spread_signals) to the position model (spread_broker):
  • marks every open spread to its live value,
  • auto-exits on profit-take (captured PROFIT_TAKE_FRAC of the credit),
    stop (lost STOP_MULT× the credit), or EOD square-off,
  • opt-in auto-opens a regime-appropriate spread when the sleeve is enabled
    and under the open-spread cap.

Auto-opening is GATED OFF by default (ITB_SPREAD_SLEEVE=1 to enable) so the
sleeve is built, wired and managing exits, but never opens real paper spreads
until you flip it on. The long-option engine is untouched either way.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

import structlog

from . import spread_broker, spread_signals
from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("spread-engine")

IST = timezone(timedelta(hours=5, minutes=30))

SPREAD_SLEEVE_ENABLED = os.getenv("ITB_SPREAD_SLEEVE", "0") == "1"
MAX_OPEN_SPREADS = int(os.getenv("ITB_MAX_OPEN_SPREADS", "5"))
PROFIT_TAKE_FRAC = float(os.getenv("ITB_SPREAD_PROFIT_FRAC", "0.5"))   # take 50% of max credit
STOP_MULT = float(os.getenv("ITB_SPREAD_STOP_MULT", "2.0"))           # stop at 2× credit loss

# ── Sleeve scaling (2026-07-02) ─────────────────────────────────────────
# Entry windows: skip the opening noise and the last-hour gamma; open only
# inside these IST windows (comma-separated HH:MM-HH:MM).
SPREAD_WINDOWS = os.getenv("ITB_SPREAD_WINDOWS", "09:40-11:00,13:30-14:30")
# Lot ladder: size follows the PROVEN record, not enthusiasm. 1 lot base,
# +1 per SPREAD_LOTS_STEP_WINS closed wins (30-day window), capped at
# SPREAD_MAX_LOTS — and any loss in the last 5 sessions drops back to 1.
SPREAD_LOTS_STEP_WINS = int(os.getenv("ITB_SPREAD_LOTS_STEP_WINS", "10"))
SPREAD_MAX_LOTS = int(os.getenv("ITB_SPREAD_MAX_LOTS", "3"))
# Expiry-day playbook: spreads expiring TODAY are force-closed at this IST
# time — never carry intraday-gamma risk into the settlement print.
EXPIRY_SQUAREOFF_HHMM = os.getenv("ITB_SPREAD_EXPIRY_SQUAREOFF", "14:45")


def _in_entry_window(now: datetime | None = None) -> bool:
    now = now or datetime.now(IST)
    hm = now.hour * 60 + now.minute
    for w in SPREAD_WINDOWS.split(","):
        try:
            a, b = w.strip().split("-")
            ah, am = map(int, a.split(":")); bh, bm = map(int, b.split(":"))
        except ValueError:
            continue
        if ah * 60 + am <= hm <= bh * 60 + bm:
            return True
    return False


def _expiry_of(s: dict[str, Any]) -> date | None:
    for fmt in ("%d%b%Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(s.get("expiry") or ""), fmt).date()
        except ValueError:
            continue
    return None


async def high_impact_event_today() -> str | None:
    """Name of today's High-impact calendar event, or None. Premium
    selling's worst days are event gaps (RBI/Fed/budget) — the sleeve
    skips opening on them (2026-07-03). Reads calendar_events; an empty
    calendar means no guard, so populate it for the dates that matter."""
    try:
        row = await db.query_one(
            """SELECT name FROM calendar_events
               WHERE impact = 'High'
                 AND DATE(CONVERT_TZ(event_time, '+00:00', '+05:30')) =
                     DATE(CONVERT_TZ(NOW(), @@session.time_zone, '+05:30'))
               ORDER BY event_time LIMIT 1""", {})
        return row["name"] if row else None
    except Exception:  # noqa: BLE001
        return None


async def max_open_spreads() -> int:
    """Open-spread cap, analyst-tunable (2026-07-02: default raised 3→5 —
    the sleeve is the profitable book; at 1-lot condors a cap of 3 limits
    its whole day to a few thousand rupees)."""
    from app.services import analyst
    return int(await analyst.tuned("MAX_OPEN_SPREADS", MAX_OPEN_SPREADS))


async def sleeve_lots(uid: str) -> int:
    """Position size earned by the closed-spread record (see ladder note
    above). Analyst-tunable step/cap so scaling pace itself can be tuned."""
    from app.services import analyst
    step = int(await analyst.tuned("SPREAD_LOTS_STEP_WINS", SPREAD_LOTS_STEP_WINS))
    cap = int(await analyst.tuned("SPREAD_MAX_LOTS", SPREAD_MAX_LOTS))
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        """SELECT COALESCE(SUM(pnl > 0), 0) wins,
                  COALESCE(SUM(pnl <= 0 AND exit_time >= NOW() - INTERVAL 5 DAY), 0) recent_losses
           FROM spread_positions
           WHERE user_id = :u AND status = 'CLOSED'
             AND exit_time >= NOW() - INTERVAL 30 DAY""",
        {"u": user_id})
    wins = int(row["wins"]) if row else 0
    if row and int(row["recent_losses"]) > 0:
        return 1
    return max(1, min(cap, 1 + wins // max(1, step)))


async def tick(uid: str, eod: bool = False) -> dict[str, Any]:
    """One sleeve cycle: mark open spreads, auto-exit, opt-in auto-open."""
    exited: list[dict[str, Any]] = []
    marked = await spread_broker.mark_open_spreads(uid)
    now_ist = datetime.now(IST)
    try:
        sq_h, sq_m = map(int, EXPIRY_SQUAREOFF_HHMM.split(":"))
    except ValueError:
        sq_h, sq_m = 14, 45
    past_expiry_cutoff = (now_ist.hour, now_ist.minute) >= (sq_h, sq_m)
    for s in marked:
        unreal = float(s.get("unrealised") or 0)
        max_profit = float(s["max_profit"])
        key = s["spread_key"]
        reason = None
        if eod:
            reason = "EOD_SQUAREOFF"
        elif past_expiry_cutoff and _expiry_of(s) == now_ist.date():
            reason = "EXPIRY_SQUAREOFF"       # never hold gamma into settlement
        elif unreal >= max_profit * PROFIT_TAKE_FRAC:
            reason = "PROFIT_TAKE"            # captured enough of the credit — bank it
        elif unreal <= -max_profit * STOP_MULT:
            reason = "SPREAD_STOP"            # lost STOP_MULT× the credit — cut it
        if reason:
            res = await spread_broker.close_spread(uid, key, reason)
            if res.get("ok"):
                exited.append({"key": key, "pnl": res.get("pnl"), "reason": reason})

    opened = None
    if SPREAD_SLEEVE_ENABLED and not eod and _in_entry_window(now_ist):
        from . import entitlements
        if not await entitlements.can_trade(uid):
            return {"marked": len(marked), "exited": exited, "opened": None}
        from . import day_loss_lock, day_profit_lock
        if await day_profit_lock.is_locked(uid) or await day_loss_lock.is_locked(uid):
            return {"marked": len(marked), "exited": exited, "opened": None}
        event = await high_impact_event_today()
        if event:
            log.info("spread_open_skipped_event_day", event=event)
            return {"marked": len(marked), "exited": exited, "opened": None}
        # User segment switch — the regime sleeve sells INDEX premium;
        # respect the user's index-options toggle (2026-07-03). Exits above
        # always run regardless: disabling a segment never orphans risk.
        profile = await users_data.get_profile(uid) or {}
        if profile.get("enableIndexOptions", True) is False:
            return {"marked": len(marked), "exited": exited, "opened": None}
        open_spreads = await spread_broker.list_open_spreads(uid)
        if len(open_spreads) < await max_open_spreads():
            sigs = await spread_signals.scan_credit_spreads(uid)
            if sigs:
                # Per-underlying concentration cap (2026-07-15): FINNIFTY was
                # stacked 12-16 deep in one session (bull_put SPREAD_STOP −₹23k +
                # EOD −₹12k) — a one-way directional pile-on on a single index.
                # Pick the best-ranked signal whose underlying isn't already at the
                # cap, instead of blindly taking sigs[0] (which kept being FINNIFTY).
                from collections import Counter
                by_und = Counter((sp.get("underlying") or "").upper() for sp in open_spreads)
                cap = int(os.getenv("ITB_MAX_SPREADS_PER_UNDERLYING", "2"))
                pick = next((sp for sp in sigs
                             if by_und[(sp.get("underlying") or "").upper()] < cap), None)
                if pick is None:
                    log.info("spread_open_skipped_concentration", uid=uid,
                             cap=cap, open_by_underlying=dict(by_und))
                else:
                    lots = await sleeve_lots(uid)
                    res = await spread_broker.open_spread(uid, pick, lots=lots)
                    if res.get("ok"):
                        opened = {"underlying": pick["underlying"],
                                  "type": pick["type"], "credit": pick["credit"],
                                  "lots": lots}
    if exited or opened:
        log.info("spread_sleeve_tick", exited=len(exited), opened=bool(opened),
                 enabled=SPREAD_SLEEVE_ENABLED)
    return {"marked": len(marked), "exited": exited, "opened": opened}
