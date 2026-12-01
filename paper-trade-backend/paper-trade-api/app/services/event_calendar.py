"""
Scheduled-event awareness — the blind spot that cost the MCX evening book.

WHY
---
On 2026-08-05 this system traded through an RBI monetary policy decision with no
idea it was happening, because nothing anywhere in the codebase knew what day it
was in macro terms. The same blindness is the most likely explanation for the
MCX evening book's record: 29 trades, **17.2% win rate, -Rs 27,602** — roughly
70% of the entire book's losses — taken between 16:00 and 22:00 IST, which is
precisely when US macro releases move crude and metals.

WHY THIS IS A FILE AND NOT AN API
---------------------------------
The two events that matter most to this book are on FIXED, PUBLISHED schedules:

* **RBI MPC** — the calendar is published about a year ahead, six meetings per
  financial year, released each March. It is a static schedule, not a live feed.
* **EIA Weekly Petroleum Status Report** — every Wednesday at 10:30 US Eastern.
  WTI routinely moves $1-3 within seconds of the print. In IST that is 20:00
  during US daylight time and 21:00 otherwise — i.e. the middle of our MCX
  evening session.

A paid economic-calendar API buys breadth we do not yet need and adds another
upstream that can fail silently, which this system has been bitten by twice in
one day (the broker chart API, and the LLM key). Start with the deterministic
90%; add a feed later only if the remaining events prove to matter.

HONESTY ABOUT COMPLETENESS
--------------------------
Dates below are only those that could be verified. Where a meeting is known to
exist but its exact date was not confirmed, it is listed in ``UNCONFIRMED`` and
is NOT enforced — an invented date would create false confidence, which is worse
than a known gap. Fill those in from the RBI press release and move them up.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import structlog

log = structlog.get_logger("event-calendar")

IST = ZoneInfo("Asia/Kolkata")
ET = ZoneInfo("America/New_York")

ENABLED = os.getenv("ITB_EVENT_CALENDAR", "1") == "1"

# Minutes either side of a high-impact event during which new entries are held.
# Before: the move is unpredictable and premium is being bid up. After: the
# initial spike is exactly the "already extended" entry the pivot gate exists to
# refuse.
BEFORE_MIN = int(os.getenv("ITB_EVENT_BLACKOUT_BEFORE_MIN", "30"))
AFTER_MIN = int(os.getenv("ITB_EVENT_BLACKOUT_AFTER_MIN", "20"))

# ── RBI Monetary Policy Committee, FY 2026-27 ────────────────────────────────
# Published by the RBI in March 2026. The decision is announced on the FINAL day
# of each meeting, which is the date that matters for trading.
RBI_MPC_DECISION_DAYS: list[date] = [
    date(2026, 4, 8),     # first bi-monthly review, meeting 6-8 April
    date(2026, 6, 5),     # meeting 3-5 June
    date(2026, 8, 5),     # August meeting — the one traded blind
    date(2026, 10, 7),    # meeting 5-7 October   (confirmed from rbi.org.in)
    date(2026, 12, 4),    # meeting 2-4 December  (confirmed from rbi.org.in)
    date(2027, 2, 5),     # final review of FY27, meeting 3-5 February
]

# All six FY27 decision days are now confirmed against the RBI's own monetary
# policy page (rbi.org.in/scripts/annualpolicy.aspx, read 2026-08-05), so nothing
# is left guessed. Refresh this list each March when the RBI publishes the next
# financial year's calendar — a stale list fails SILENTLY, which is the failure
# mode that let a policy day be traded blind in the first place.
UNCONFIRMED = ""

# RBI announces the decision at 10:00 IST.
RBI_DECISION_TIME = time(10, 0)

# ── Recurring US releases that move MCX ──────────────────────────────────────
# EIA Weekly Petroleum Status Report: Wednesdays, 10:30 America/New_York.
# Computed in ET and converted, so US daylight-saving is handled correctly
# rather than hardcoding an IST hour that silently drifts twice a year.
EIA_WEEKDAY = 2          # Monday=0 → Wednesday
EIA_TIME_ET = time(10, 30)

# Segments each event class can move.
_MCX = {"MCX", "MFO"}
_EQ = {"NFO", "BFO", "NSE", "BSE", "INDEX", "STOCK", "FNO"}


def _eia_datetime_ist(d: date) -> datetime | None:
    """The EIA release instant, in IST, for the week containing `d` — or None if
    `d` is not the release day."""
    if d.weekday() != EIA_WEEKDAY:
        return None
    return datetime.combine(d, EIA_TIME_ET, tzinfo=ET).astimezone(IST)


def events_for(d: date) -> list[dict[str, Any]]:
    """High-impact scheduled events on `d`, each with its IST instant."""
    out: list[dict[str, Any]] = []
    if d in RBI_MPC_DECISION_DAYS:
        out.append({
            "name": "RBI monetary policy decision",
            "at": datetime.combine(d, RBI_DECISION_TIME, tzinfo=IST),
            "impact": "high", "segments": _EQ | _MCX,
            "note": "Moves banks, rate-sensitives and the whole index complex.",
        })
    eia = _eia_datetime_ist(d)
    if eia:
        out.append({
            "name": "EIA weekly crude inventory",
            "at": eia, "impact": "high", "segments": _MCX,
            "note": "WTI commonly moves $1-3 within seconds of the print.",
        })
    return out


def blackout(segment: str | None, now: datetime | None = None) -> tuple[bool, str | None]:
    """(in_blackout, reason). True when a high-impact event for this segment is
    within BEFORE_MIN ahead or AFTER_MIN behind.

    Fails OPEN — an unknown calendar never blocks trading. A data gap silently
    becoming a halt is a failure mode this system has already paid for.
    """
    if not ENABLED:
        return False, None
    now = now or datetime.now(IST)
    seg = (segment or "").upper()
    for d in (now.date() - timedelta(days=1), now.date()):
        for ev in events_for(d):
            if seg and seg not in ev["segments"]:
                continue
            at: datetime = ev["at"]
            start = at - timedelta(minutes=BEFORE_MIN)
            end = at + timedelta(minutes=AFTER_MIN)
            if start <= now <= end:
                mins = (at - now).total_seconds() / 60.0
                when = (f"in {mins:.0f} min" if mins > 0
                        else f"{abs(mins):.0f} min ago")
                return True, (f"{ev['name']} {when} "
                              f"({at:%H:%M} IST) — entries held. {ev['note']}")
    return False, None


def upcoming(within_hours: int = 24, now: datetime | None = None) -> list[dict[str, Any]]:
    """Events in the next `within_hours`, for display."""
    now = now or datetime.now(IST)
    horizon = now + timedelta(hours=within_hours)
    out = []
    for i in range(0, (within_hours // 24) + 2):
        for ev in events_for((now + timedelta(days=i)).date()):
            if now <= ev["at"] <= horizon:
                out.append({"name": ev["name"], "atIso": ev["at"].isoformat(),
                            "impact": ev["impact"], "note": ev["note"],
                            "minutesAway": round((ev["at"] - now).total_seconds() / 60)})
    return sorted(out, key=lambda x: x["minutesAway"])
