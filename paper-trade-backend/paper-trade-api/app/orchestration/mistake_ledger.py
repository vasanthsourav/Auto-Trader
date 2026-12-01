"""Mistake Ledger — the system's structured, queryable memory of how it has
lost before, so the same setup gets vetoed or downsized *before* it recurs.

Why this exists: a free-text lesson in a playbook can be silently ignored by an
LLM. A ledger entry cannot — the Guardian consults it deterministically on every
proposal. Recurrence has teeth: each time a pattern actually repeats, its `hits`
counter bumps and a repeated `downsize` auto-escalates to a hard `avoid`. That is
the mechanism that closes the loop the user asked for.

Entries are PER-USER (like edge_profile / system_tuning). The Learner writes
them (diagnose), the Adapter can escalate/retire them (apply + approval), the
Guardian reads them (enforce).
"""
from __future__ import annotations

import json
import os
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from .types import Proposal, Ctx, Verdict, Lesson

log = structlog.get_logger("mistake_ledger")

# Recurrence at/above this many hits turns a soft downsize into a hard veto.
_ESCALATE_HITS = int(os.getenv("ITB_LEDGER_ESCALATE_HITS", "3"))
# A lesson not re-seen in this many days stops being ENFORCED (the row stays as
# history). `hits` only ever grows, so without this a pattern last seen in July
# vetoes today with the force it had the day it was learned — AB10003 carried
# exactly that: 293 hits, last seen 30 July, still blocking trades on 6 August.
_STALE_DAYS = int(os.getenv("ITB_LEDGER_STALE_DAYS", "14"))
# ...and a repeated downsize only HARDENS into a veto if it recurred recently.
# Without this the soft tier is unreachable: this ledger has issued 28 vetoes
# and zero downsizes, because every third recurrence became a permanent block.
_ESCALATE_FRESH_DAYS = int(os.getenv("ITB_LEDGER_ESCALATE_FRESH_DAYS", "5"))

_DDL = """
CREATE TABLE IF NOT EXISTS mistake_ledger (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  pattern VARCHAR(96) NOT NULL,            -- stable key, e.g. mcx_gap_down_tight_sl
  segment VARCHAR(16) NULL,                -- condition columns: NULL = wildcard
  underlying VARCHAR(48) NULL,
  side VARCHAR(8) NULL,
  regime VARCHAR(24) NULL,
  time_window VARCHAR(24) NULL,           -- `window` is a reserved word in MySQL
  action VARCHAR(16) NOT NULL DEFAULT 'downsize',  -- avoid|downsize|widen_sl|widen_target|none
  severity TINYINT NOT NULL DEFAULT 1,     -- 1..3
  hits INT NOT NULL DEFAULT 1,             -- times this pattern has recurred
  lesson VARCHAR(500) NULL,
  param_hint TEXT NULL,                    -- json nudge for the Adapter
  active TINYINT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_user_pattern (user_id, pattern),
  INDEX idx_user_active (user_id, active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _conditions(proposal: Proposal, ctx: Ctx) -> dict[str, Any]:
    """The condition tuple a proposal presents for matching."""
    return {
        "segment": (proposal.segment or "").upper() or None,
        "underlying": (proposal.symbol or "").upper() or None,
        "side": (proposal.side or "").upper() or None,
        "regime": (ctx.regime or "").lower() or None,
        "window": (ctx.window or "").lower() or None,
    }


async def record(uid: str, lesson: Lesson) -> None:
    """Write (or bump) a mistake from a diagnosed loss. Upsert by (user, pattern):
    a repeat bumps `hits` and takes the STRONGER action/severity, which is what
    escalates a recurring downsize into a veto over time."""
    if lesson.action == "none":
        return
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    c = {k: (str(v).upper() if k in ("segment", "underlying", "side") else str(v).lower())
         if v not in (None, "") else None
         for k, v in (lesson.conditions or {}).items()}

    # A lesson must be SPECIFIC enough to be safe as a veto (2026-08-06).
    #
    # guard_candidate treats a NULL column as a wildcard, and escalates any
    # downsize to a hard block at _ESCALATE_HITS (3). So a lesson carrying
    # neither a segment nor an underlying becomes, after three recurrences, a
    # standing veto on an entire side of the book across every segment.
    # AB10003 already holds one: `choppy_market_loss`, 293 hits, segment NULL,
    # underlying NULL, side PE — one lesson from July that blocks every PE trade
    # in choppy conditions, on the busiest account in the book.
    #
    # Refuse to store one. A finding that cannot say WHERE it applies is an
    # observation, not a rule, and the cost of a false veto (a whole side of the
    # book goes dark, silently) is far higher than the cost of missing a lesson.
    if not c.get("segment") and not c.get("underlying"):
        log.info("ledger_too_broad", uid=uid, pattern=lesson.pattern,
                 side=c.get("side"), regime=c.get("regime"),
                 detail="no segment and no underlying — refused as unscopeable")
        return
    await db.execute(
        """INSERT INTO mistake_ledger
             (user_id, pattern, segment, underlying, side, regime, time_window,
              action, severity, hits, lesson, param_hint)
           VALUES (:u,:p,:seg,:und,:sd,:rg,:wn,:act,:sev,1,:les,:ph)
           ON DUPLICATE KEY UPDATE
             hits = hits + 1,
             last_seen_at = NOW(),
             severity = GREATEST(severity, VALUES(severity)),
             action = IF(VALUES(action)='avoid','avoid',action),
             lesson = VALUES(lesson),
             param_hint = VALUES(param_hint),
             active = 1""",
        {"u": user_id, "p": lesson.pattern[:96],
         "seg": c.get("segment"), "und": c.get("underlying"), "sd": c.get("side"),
         "rg": c.get("regime"), "wn": c.get("window"),
         "act": lesson.action, "sev": max(1, min(3, lesson.severity)),
         "les": (lesson.lesson or "")[:500],
         "ph": json.dumps(lesson.param_hint) if lesson.param_hint else None})
    log.warning("mistake_recorded", uid=uid, pattern=lesson.pattern,
                action=lesson.action, sev=lesson.severity)


async def match(uid: str, proposal: Proposal, ctx: Ctx) -> list[dict[str, Any]]:
    """All active ledger entries whose (non-wildcard) conditions the proposal
    satisfies. A NULL condition column is a wildcard — matches anything."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    cond = _conditions(proposal, ctx)
    rows = await db.query(
        """SELECT * FROM mistake_ledger
           WHERE user_id=:u AND active=1
             AND (segment    IS NULL OR segment=:seg)
             AND (underlying IS NULL OR underlying=:und)
             AND (side       IS NULL OR side=:sd)
             AND (regime      IS NULL OR regime=:rg)
             AND (time_window IS NULL OR time_window=:wn)""",
        {"u": user_id, "seg": cond["segment"], "und": cond["underlying"],
         "sd": cond["side"], "rg": cond["regime"], "wn": cond["window"]})
    out = [dict(r) for r in rows]
    # Attach staleness so guard() can apply the same recency rule as
    # guard_candidate() — without it `stale_days` is absent, `_fresh` defaults
    # to True, and the shadow path would keep hardening lessons the real path
    # has already retired.
    for _r in out:
        _ls = _r.get("last_seen_at")
        try:
            from datetime import datetime as _dt
            _r["stale_days"] = (_dt.now() - _ls).days if _ls else 0
        except Exception:  # noqa: BLE001
            _r["stale_days"] = 0
    return out


async def guard(uid: str, proposal: Proposal, ctx: Ctx) -> Verdict:
    """Deterministic ledger verdict for a proposal. `avoid` (or a downsize that
    has recurred ≥_ESCALATE_HITS times) blocks; other downsizes cut size; widen_*
    entries are informational (they steer the Adapter, not the trade)."""
    hits_rows = await match(uid, proposal, ctx)
    if not hits_rows:
        return Verdict(take=True, source="ledger", reason="no prior mistake matches")

    size_mult = 1.0
    reasons: list[str] = []
    for r in hits_rows:
        act, sev, n = r["action"], int(r["severity"]), int(r["hits"])
        tag = f'{r["pattern"]}×{n}'
        _fresh = int(r.get("stale_days") or 0) <= _ESCALATE_FRESH_DAYS
        if act == "avoid" or (act == "downsize" and n >= _ESCALATE_HITS and _fresh):
            return Verdict.block(
                reason=f"ledger veto [{tag}]: {r.get('lesson') or act}", source="ledger")
        if act == "downsize":
            size_mult = min(size_mult, max(0.25, 1.0 - 0.25 * sev))
            reasons.append(f"downsize [{tag}]")
        elif act in ("widen_sl", "widen_target"):
            reasons.append(f"{act} hint [{tag}]")   # steers Adapter, not this trade

    return Verdict(take=True, size_mult=size_mult, source="ledger",
                   reason="; ".join(reasons) or "matched (informational)")


async def guard_candidate(uid: str, *, segment: str | None, underlying: str | None,
                          side: str | None, regime: str | None) -> dict[str, Any]:
    """Entry-path enforcement (2026-07-13, "let the ledger bite"). The real
    trade path (entry.py) — not just the orchestration shadow — consults active
    lessons here. Matches by segment/underlying/side/regime; ``time_window`` is
    treated as a wildcard because it is an LLM-assigned label that can't be
    reproduced deterministically across NFO (till 15:30) and MCX (till 23:30)
    hours — regime is the reliable axis. Verdict mirrors guard(): an ``avoid`` or
    an escalated ``downsize`` (≥_ESCALATE_HITS hits) BLOCKS; a soft downsize cuts
    size. Returns {block, size_mult, reason}."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT pattern, action, severity, hits, lesson,
                  DATEDIFF(CURDATE(), DATE(last_seen_at)) AS stale_days
           FROM mistake_ledger
           WHERE user_id=:u AND active=1
             AND (last_seen_at IS NULL
                  OR last_seen_at >= DATE_SUB(NOW(), INTERVAL :stale DAY))
             AND (segment    IS NULL OR segment=:seg)
             AND (underlying IS NULL OR underlying=:und)
             AND (side       IS NULL OR side=:sd)
             AND (regime      IS NULL OR regime=:rg)""",
        {"u": user_id,
         "seg": (segment or "").upper() or None,
         "und": (underlying or "").upper() or None,
         "sd": (side or "").upper() or None,
         "rg": (regime or "").lower() or None,
         "stale": _STALE_DAYS})
    size_mult = 1.0
    reasons: list[str] = []
    for r in rows:
        act, sev, n = r["action"], int(r["severity"]), int(r["hits"])
        tag = f'{r["pattern"]}×{n}'
        _fresh = int(r.get("stale_days") or 0) <= _ESCALATE_FRESH_DAYS
        if act == "avoid" or (act == "downsize" and n >= _ESCALATE_HITS and _fresh):
            return {"block": True, "size_mult": 0.0,
                    "reason": f"ledger veto [{tag}]: {r.get('lesson') or act}"}
        if act == "downsize":
            size_mult = min(size_mult, max(0.25, 1.0 - 0.25 * sev))
            reasons.append(f"downsize [{tag}]")
    return {"block": False, "size_mult": size_mult, "reason": "; ".join(reasons)}


async def recent(uid: str, limit: int = 20) -> list[dict[str, Any]]:
    """Active ledger for the learner's context + the UI."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT pattern, segment, underlying, side, regime, time_window, action,
                  severity, hits, lesson, last_seen_at
           FROM mistake_ledger WHERE user_id=:u AND active=1
           ORDER BY hits DESC, last_seen_at DESC LIMIT :n""",
        {"u": user_id, "n": limit})
    return [dict(r) for r in rows]


async def deactivate(uid: str, pattern: str) -> None:
    """Retire a rule that no longer holds (Adapter/approval action)."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    await db.execute(
        "UPDATE mistake_ledger SET active=0 WHERE user_id=:u AND pattern=:p",
        {"u": user_id, "p": pattern})
