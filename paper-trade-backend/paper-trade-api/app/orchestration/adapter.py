"""Adapter role — APPLIES a Lesson so the same mistake cannot recur.

This is the piece the user asked for: learning that isn't merely logged, but
installed into the system. Tiered autonomy (the user's choice):

  • AUTO (soft, reversible, logged): write the Lesson into the Mistake Ledger.
    That is the real enforcement — the Guardian consults the ledger before every
    trade, and recurrence auto-escalates a downsize into a veto. No human needed.

  • APPROVAL (structural): a first-ever "avoid" (a hard veto on a whole setup on
    first sight) is SOFTENED to a strong downsize and flagged for the operator to
    promote — one LLM call must not hard-block a class of trades. A param nudge to
    the risk envelope (slPct/target/trail…) is surfaced as a RECOMMENDATION, not
    auto-written, because those knobs are shared with paper and a bad write resets
    the whole profile.

The ledger's own recurrence counter means an "avoid" that is truly right will
earn its veto automatically the 2nd/3rd time it happens — no approval required.
"""
from __future__ import annotations

from dataclasses import replace

import structlog

from app.services import push
from app.services.user_context import using_uid
from .types import Ctx, Lesson
from . import mistake_ledger

log = structlog.get_logger("orch_adapter")


async def _alert(uid: str, title: str, message: str) -> None:
    try:
        with using_uid(uid):
            await push.notify({"event": "orch_adapter", "priority": 1,
                               "title": title, "message": message})
    except Exception as e:  # noqa: BLE001
        log.warning("orch_adapter_alert_failed", uid=uid, err=str(e)[:120])


async def apply(ctx: Ctx, lesson: Lesson | None) -> dict:
    """Install the lesson. Returns what was applied vs recommended."""
    out = {"ledger": False, "softened": False, "recommendation": None}
    if lesson is None or lesson.action == "none":
        return out

    eff = lesson
    # Tier: a brand-new hard 'avoid' is softened; recurrence escalates it later.
    if lesson.action == "avoid":
        known = await mistake_ledger.recent(ctx.uid, limit=100)
        if not any(r["pattern"] == lesson.pattern for r in known):
            eff = replace(lesson, action="downsize", severity=max(2, lesson.severity))
            out["softened"] = True

    await mistake_ledger.record(ctx.uid, eff)
    out["ledger"] = True

    # Param nudges to the risk envelope are RECOMMENDED, not auto-written.
    if lesson.param_hint:
        rec = (f"Consider {lesson.param_hint.get('param')} "
               f"{lesson.param_hint.get('delta_pct')}%: {lesson.lesson}")
        out["recommendation"] = rec

    if out["softened"] or out["recommendation"]:
        bits = []
        if out["softened"]:
            bits.append(f"softened new 'avoid' on [{lesson.pattern}] to a downsize — "
                        f"promote it if you agree")
        if out["recommendation"]:
            bits.append(out["recommendation"])
        await _alert(ctx.uid, "📎 Learning applied (review)", " · ".join(bits))

    log.info("orch_adapter_applied", uid=ctx.uid, pattern=eff.pattern,
             action=eff.action, softened=out["softened"])
    return out
