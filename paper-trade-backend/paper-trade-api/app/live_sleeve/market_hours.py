"""Trading-hours guard for the live sleeve.

Hard rule (user directive 2026-07-10): NEVER hit the Samco production API with an
order — entry OR exit — when the instrument's market is closed. It only bounces
("Adapter is Not Ready") and spams the API. Every order path checks `is_open()`
for the instrument's exchange first.

IST sessions (Mon–Fri):
  • NFO / BFO / NSE / BSE  (index + stock options) : 09:15 – 15:30
  • MCX / MFO              (commodities)           : 09:00 – 23:30
"""
from __future__ import annotations

import os as _os
from datetime import datetime, time
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")

_MCX = {"MCX", "MFO"}
_EQ_OPEN, _EQ_CLOSE = time(9, 15), time(15, 30)
_MCX_OPEN, _MCX_CLOSE = time(9, 0), time(23, 30)
# New ENTRIES wait until 09:30 (user rule 2026-08-05, moved in from 09:35) —
# skip the first ~15 min
# of open, which is choppy opening-auction volatility / wide
# spreads (user directive 2026-07-10). EXITS are allowed from the session open.
# 09:25 from 2026-08-19 (operator directive: same start for paper and
# live, every segment). Was 09:30, itself moved in from 09:35 to skip
# opening-auction spreads. EXITS remain allowed from the session open.
#
# 09:20 from 2026-09-10 (operator directive). NOTE this walks BACK into the
# opening-auction volatility the 09:35 -> 09:30 -> 09:25 sequence was moving
# away from, so the reason for each earlier step still applies to this one:
# wider spreads and choppier prints in the first minutes. Kept in lockstep with
# the paper floor in services/entry.py (MIN_ENTRY_MINUTES) — the 2026-08-19
# directive is that paper and live share one start, and a divergence here is
# what produces "eligible to fire" cards the engine then rejects.
_ENTRY_START = time(9, 20)


def _parse_hhmm(raw: str | None, dh: int, dm: int) -> time:
    try:
        hh, mm = str(raw).split(":")
        return time(int(hh), int(mm))
    except Exception:  # noqa: BLE001
        return time(dh, dm)


# HARD ENTRY CUTOFF (user rule 2026-07-23 — STRICT, PERMANENT). A real POWERGRID
# entry fired at 15:00 and would have been EOD-squared-off at 15:28: entering that
# close to square-off just books a near-instant flatten. So NO new entry after a
# fixed buffer before each segment's square-off:
#   • equity / index / stock  → 14:10 IST (square-off 15:28)
#   • MCX / commodities        → 22:10 IST (square-off 23:25)
# Env-overridable (ITB_EQ_ENTRY_CUTOFF / ITB_MCX_ENTRY_CUTOFF as "HH:MM") but
# strict by default. EXITS are never affected — they run right up to close.
_EQ_ENTRY_CUTOFF = _parse_hhmm(_os.getenv("ITB_EQ_ENTRY_CUTOFF"), 14, 10)
# 13:00, matching the paper path (2026-07-31): MCX won 74.2% before 13:00 and
# 40.6% after, so real money gets the same morning-only window.
# MCX MIDDAY BLACKOUT, not a hard cutoff (2026-08-03, user rule). Previously
# 13:00 ended MCX entries for the DAY. It is now a PAUSE: entries stop at 13:00
# and RESUME at 14:00, running to the normal 22:10 pre-squareoff cutoff.
#
# The 13:00 boundary came from a measurement (MCX won 74.2% before 13:00 over 62
# trades vs 40.6% after over 101) — that evidence covered the whole afternoon,
# NOT the 13:00-14:00 hour specifically, so re-opening at 14:00 trades a window
# the data says was weak. Recorded here so the trade-off is explicit, and so the
# per-generator/segment numbers get re-checked once there is post-change data.
#
# Env-overridable: ITB_MCX_BLACKOUT="13:00-14:00" ("" disables the blackout).
# MCX: last new entry 22:00, everything flat by 23:20 (user rule 2026-08-03).
# That restores a real buffer — 80 minutes between the final entry and the
# square-off — instead of the 5 minutes an earlier 23:20 cutoff would have left,
# which is the "entered right before square-off, flattened immediately" failure
# the original 22:10 rule existed to prevent.
_MCX_ENTRY_CUTOFF = _parse_hhmm(_os.getenv("ITB_MCX_ENTRY_CUTOFF"), 22, 0)
_MCX_BLACKOUT_RAW = _os.getenv("ITB_MCX_BLACKOUT", "13:00-14:00")


def _mcx_blackout() -> tuple[time, time] | None:
    """(start, end) of the MCX midday pause, or None when disabled."""
    raw = (_MCX_BLACKOUT_RAW or "").strip()
    if not raw:
        return None
    try:
        a, b = raw.split("-")
        ah, am = a.split(":")
        bh, bm = b.split(":")
        return time(int(ah), int(am)), time(int(bh), int(bm))
    except Exception:  # noqa: BLE001 — a bad value must not close the window
        return time(13, 0), time(14, 0)


def in_mcx_blackout(now: datetime | None = None) -> bool:
    win = _mcx_blackout()
    if not win:
        return False
    t = (now or datetime.now(_IST)).time()
    return win[0] <= t < win[1]


# REAL-MONEY MORNING WINDOW — no new live entry after 10:15 IST, ANY segment
# (operator directive 2026-09-11, REAL MONEY ONLY).
#
# Measured on AB10001's closed real trades, 60 days, by entry time (IST):
#
#     window          NFO/BFO                    MCX              total
#     09:15-10:15     112 tr  +63,489  54.5%     4 tr  +1,130     +64,619
#     after 10:15     203 tr  -71,873           63 tr -48,136    -120,009
#
# Every window after 10:15 lost, in BOTH segments. MCX evening is included on
# purpose: it lost -29,040 at 31.7% win on real money, the reverse of the paper
# book, where 17:30+ was the only profitable window. Paper evidence does not
# transfer here, which is why this is live-only.
#
# DELIBERATELY A SEPARATE KNOB. ITB_EQ_ENTRY_CUTOFF / ITB_MCX_ENTRY_CUTOFF are
# also read by the paper path (see entry.py), so setting either would silently
# cut the paper book too — the split-gate hazard this codebase keeps rediscovering.
# ITB_LIVE_ENTRY_END is read here and nowhere else. Paper keeps its own window in
# entry._check_entry_window, untouched.
#
# Applied as min() with the older cutoffs, so the 14:10 equity / 22:00 MCX
# pre-square-off limits still bound it if this is ever widened. Gates ENTRIES
# only: exits and the square-off go through is_open()/in_squareoff_window(), so
# an open position is still managed all day. execute.py's chokepoint covers
# mirror, independent AND operator-approved orders, so a manual admin buy after
# 10:15 is refused as well.
_LIVE_ENTRY_END = _parse_hhmm(_os.getenv("ITB_LIVE_ENTRY_END"), 10, 15)


def entry_cutoff(exchange: str | None) -> time:
    base = _MCX_ENTRY_CUTOFF if (exchange or "").upper() in _MCX else _EQ_ENTRY_CUTOFF
    return min(base, _LIVE_ENTRY_END)


def is_open(exchange: str | None, now: datetime | None = None) -> bool:
    """True only when the market for `exchange` is currently in session (used for
    EXITS / quotes — allowed from the session open)."""
    now = now or datetime.now(_IST)
    if now.weekday() >= 5:            # Sat / Sun
        return False
    t = now.time()
    if (exchange or "").upper() in _MCX:
        return _MCX_OPEN <= t <= _MCX_CLOSE
    return _EQ_OPEN <= t <= _EQ_CLOSE   # NFO / BFO / equity + index options


def entry_allowed(exchange: str | None, now: datetime | None = None) -> bool:
    """True only when a NEW ENTRY may fire — market open, past 09:35, AND before
    the segment's hard entry cutoff (14:10 equity / 22:10 MCX) so nothing is
    entered right before EOD square-off (user rule 2026-07-23). EXITS are NOT
    gated by this — they use is_open()."""
    now = now or datetime.now(_IST)
    if not (is_open(exchange, now) and now.time() >= _ENTRY_START):
        return False
    # MCX pauses 13:00-14:00 and resumes — see _MCX_ENTRY_CUTOFF above.
    if (exchange or "").upper() in _MCX and in_mcx_blackout(now):
        return False
    # STRICT '<' so the cutoff minute itself is closed, matching the paper gate
    # (entry.py uses `mins >= hi`). With '<=' live accepted entries during
    # 22:00:00-22:00:59 that paper refused — a one-minute divergence, but
    # paper/live drift on these gates is precisely what produced the
    # "eligible to fire" cards the engine then rejected.
    return now.time() < entry_cutoff(exchange)


# EOD square-off window — the last 10 min before each session's close. The
# exit_monitor force-closes ANY open live position here so nothing survives
# overnight (2026-07-14 fix: exits only fired on SL/target/trailing, so a
# position that hit none of them stayed open past 15:30 and CARRIED OVERNIGHT —
# a real bug; the eod cron only squared paper spreads + shadow, not live legs).
# Square-off times (user rule 2026-07-17): equity/index/stock at 15:28, MCX at
# 23:25 — carry the position as long as possible, then flatten just before close.
_EQ_SQOFF = time(15, 10)   # equity/index flat by 15:10 (user rule 2026-08-05)
# ITB_MCX_SQUAREOFF (22:35 since 2026-11-17, operator; was 23:20) — the same
# setting the paper square-off reads, so the two books flatten together.
_MCX_SQOFF = _parse_hhmm(_os.getenv("ITB_MCX_SQUAREOFF"), 22, 35)


def in_squareoff_window(exchange: str | None, now: datetime | None = None) -> bool:
    """True in the last ~10 min before this exchange's close (and only while still
    open, so the exit order can actually fill). The live exit_monitor force-closes
    every open position in this window → no F&O position survives overnight."""
    now = now or datetime.now(_IST)
    if not is_open(exchange, now):
        return False
    t = now.time()
    if (exchange or "").upper() in _MCX:
        return _MCX_SQOFF <= t <= _MCX_CLOSE
    return _EQ_SQOFF <= t <= _EQ_CLOSE


def session_label(exchange: str | None) -> str:
    return ("MCX 09:00–23:30" if (exchange or "").upper() in _MCX
            else "NFO/BFO 09:15–15:30")
