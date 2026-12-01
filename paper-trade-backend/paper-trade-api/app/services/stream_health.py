"""Is the price feed actually streaming, right now, and was it all session?

WHY THIS EXISTS. On 2026-08-14 the operator reported the positions table "not
streaming". Answering that took most of an hour, and the reason it was hard is
worth stating, because it is the same reason the problem could persist unnoticed
in the first place:

  * `stream.stats()` is IN-PROCESS state. Reading it from a throwaway script
    reports the SCRIPT's stream (never started, running=False, updates=0) and
    says nothing about the running server. Two separate investigations were
    misled by exactly this before the mistake was caught.
  * The admin endpoints that expose it need a browser session, so they cannot
    be curled from a terminal.
  * The frontend's 1s tick loop swallows every error by design ("a dropped tick
    must never break the board"), so a feed that has stopped looks identical to
    a market that is not moving.

The result was a fast path whose health could only be judged by staring at the
screen. This module makes it a recorded fact instead: a probe runs INSIDE the
server on a timer through the whole session, writes what it saw, and shouts when
the feed is not delivering.

WHAT IT CHECKS, and why freshness alone is not enough: a stream can be connected
and "fresh" while every price it carries is identical tick after tick — which is
indistinguishable from a dead feed to the person watching the screen, and is the
actual complaint. So the probe records BOTH:

    connected/age  — is the transport up, from the authoritative in-process view
    moved          — did any subscribed price CHANGE since the last probe

`moved` is the one that matters during market hours. A quiet minute is normal;
twenty of them, across dozens of tokens, is a dead feed.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.database import client as db

log = structlog.get_logger("stream-health")

IST = ZoneInfo("Asia/Kolkata")

# Consecutive probes with no price movement before we call the feed dead. At the
# 60s cadence this is 5 minutes — long enough that a genuinely still market does
# not cry wolf, short enough to catch a stall inside one trading range.
DEAD_AFTER_STILL_PROBES = int(os.getenv("ITB_STREAM_DEAD_AFTER", "5"))

_prev: dict[str, float] = {}
_still_streak = 0


def _market_open_now(now: datetime | None = None) -> bool:
    """NSE/BSE 09:15-15:30 and MCX to 23:30, Mon-Fri. Deliberately generous:
    the cost of probing outside hours is one log line; the cost of NOT probing
    inside them is the failure this module exists to catch."""
    n = now or datetime.now(IST)
    if n.weekday() > 4:
        return False
    mins = n.hour * 60 + n.minute
    return (9 * 60 + 15) <= mins <= (23 * 60 + 30)


async def probe() -> dict[str, Any]:
    """One health sample. Safe to call any time; never raises."""
    global _prev, _still_streak
    now = datetime.now(IST)
    out: dict[str, Any] = {"ts": now.isoformat(timespec="seconds"),
                           "marketOpen": _market_open_now(now)}
    try:
        from app.services.grpc import stream as _s
        st = _s.stats()
        out.update({
            "running": bool(st.get("running")),
            "tokens": int(st.get("tokens") or 0),
            "updates": int(st.get("updates") or 0),
            "errors": int(st.get("errors") or 0),
            "connects": int(st.get("connects") or 0),
            "ageS": st.get("lastUpdateAgeS"),
        })
        # Did any price actually MOVE? Sample every subscribed token we can read.
        cur: dict[str, float] = {}
        for tok in list(getattr(_s, "_latest", {}).keys()):
            v = _s.latest(tok)
            if v is not None:
                cur[str(tok)] = float(v)
        moved = sum(1 for k, v in cur.items() if k in _prev and _prev[k] != v)
        out["sampled"] = len(cur)
        out["moved"] = moved
        if _prev:
            _still_streak = 0 if moved else _still_streak + 1
        _prev = cur or _prev
        out["stillStreak"] = _still_streak
        # Record the tick-observer's state FROM INSIDE THE SERVER. Its
        # `installed` flag is module state, so reading it from a script reports
        # the script's copy — the exact mistake that misled this session twice.
        # tracked=-1 means the module could not be read at all.
        try:
            from app.services import fast_peak as _fp
            _fps = _fp.stats()
            out["fastPeakTracked"] = int(_fps.get("tracked") or 0) if _fps.get("installed") else -1
            out["fastPeakTicks"] = int(_fps.get("ticksSeen") or 0)
        except Exception:  # noqa: BLE001
            out["fastPeakTracked"] = -1
            out["fastPeakTicks"] = -1
    except Exception as e:  # noqa: BLE001 — a health probe must never take the app down
        out["error"] = str(e)[:180]
        log.warning("stream_health_probe_failed", err=str(e)[:180])
        return out

    # The verdict, and the alert.
    #
    # "No price moved" only means something when there was a price to move. At
    # 21:15 the 41 subscribed tokens are NFO contracts and NFO closed at 15:30,
    # so sampled=0 is the correct state, not a stall — and the window here runs
    # to 23:30 because MCX does. Alerting on that would train the operator to
    # ignore this alert, which costs more than the alert is worth.
    #
    # So an empty sample is UNJUDGEABLE, not dead: it breaks the still-streak
    # rather than extending it. A genuinely dead feed still fails the
    # `running` check, and a feed carrying frozen prices still accumulates the
    # streak, because both of those sample something.
    if not out["sampled"]:
        # UNJUDGEABLE MUST NOT MEAN "ALL CLEAR" (2026-08-20).
        #
        # This reset the streak to 0. Clearing it asserts something the probe
        # did not observe — that a price moved. A feed frozen for hours rarely
        # has every probe land on a sampled token, so a single empty sample
        # wiped the evidence and DEAD (5 consecutive still probes) could never
        # be reached. Today: 210 idle, 52 ok, DEAD fired exactly ONCE, while
        # arya's staleness climbed from 610s to 11,080s.
        #
        # An empty sample is now genuinely neutral — it neither extends the
        # streak nor clears it, so the evidence survives the gap.
        out["stillStreak"] = _still_streak
        out["verdict"] = "idle" if out["running"] else "down"
        out["note"] = ("nothing subscribed is trading right now — no judgement "
                       "possible, not a stall")
    dead = (out["marketOpen"] and out["sampled"] > 0
            and (not out["running"] or _still_streak >= DEAD_AFTER_STILL_PROBES))
    if out.get("verdict") is None or out["sampled"]:
        out["verdict"] = "DEAD" if dead else ("ok" if out["running"] else "down")
    if dead:
        log.error("PRICE_FEED_NOT_STREAMING",
                  running=out["running"], tokens=out["tokens"],
                  sampled=out["sampled"], still_probes=_still_streak,
                  age_s=out.get("ageS"),
                  detail="no subscribed price has changed across "
                         f"{_still_streak} consecutive probes during market "
                         "hours — the board is showing frozen numbers")
        try:
            from app.services import push
            await push.notify({
                "event": "price_feed_stalled",
                "title": "⚠️ Price feed not streaming",
                "message": (f"No price movement across {_still_streak} probes "
                            f"({out['sampled']} tokens). Positions and P&L on "
                            f"screen are frozen."),
                "priority": 1,
            })
        except Exception as e:  # noqa: BLE001
            log.warning("stream_health_push_failed", err=str(e)[:120])

    try:
        await db.execute(
            """INSERT INTO stream_health
                   (ts, market_open, running, tokens, updates, errors,
                    age_s, sampled, moved, still_streak, verdict,
                    fast_peak_tracked, fast_peak_ticks)
               VALUES (:ts, :mo, :r, :tk, :up, :er, :ag, :sm, :mv, :ss, :vd,
                       :fpt, :fpk)""",
            {"ts": now.replace(tzinfo=None), "mo": int(out["marketOpen"]),
             "r": int(out["running"]), "tk": out["tokens"],
             "up": out["updates"], "er": out["errors"],
             "ag": out.get("ageS"), "sm": out["sampled"], "mv": out["moved"],
             "ss": _still_streak, "vd": out["verdict"],
             "fpt": out.get("fastPeakTracked", -1),
             "fpk": out.get("fastPeakTicks", -1)})
    except Exception as e:  # noqa: BLE001
        log.warning("stream_health_write_failed", err=str(e)[:140])
    return out


async def recent(limit: int = 120) -> list[dict[str, Any]]:
    """Latest probes, newest first — the session's streaming record."""
    try:
        rows = await db.query(
            "SELECT * FROM stream_health ORDER BY id DESC LIMIT :n",
            {"n": int(limit)})
        return [dict(r) for r in rows]
    except Exception as e:  # noqa: BLE001
        log.warning("stream_health_read_failed", err=str(e)[:140])
        return []


async def session_summary() -> dict[str, Any]:
    """Today's coverage: of the probes taken during market hours, how many saw
    a live feed. This is the number that answers "were we streaming ALL DAY",
    which a point-in-time green dot cannot."""
    row = await db.query_one(
        """SELECT COUNT(*) n,
                  SUM(verdict='ok') ok,
                  SUM(verdict='DEAD') dead,
                  MAX(still_streak) worst_still
           FROM stream_health
           WHERE DATE(ts) = CURDATE() AND market_open = 1""", {})
    n = int((row or {}).get("n") or 0)
    ok = int((row or {}).get("ok") or 0)
    return {"probes": n, "ok": ok, "dead": int((row or {}).get("dead") or 0),
            "worstStillStreak": int((row or {}).get("worst_still") or 0),
            "coveragePct": round(ok / n * 100, 1) if n else None}
