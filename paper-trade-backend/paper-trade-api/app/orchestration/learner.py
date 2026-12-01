"""Learner role — LLM diagnosis of a CLOSED trade into a structured Lesson.

This is where judgement pays off: given the trade, its outcome, and the mistakes
we already know about, the LLM extracts a stable, matchable takeaway — what setup
under what conditions led to this result, and what to DO about it. The Lesson is
the hand-off to the Adapter, which applies it (ledger + tuned params). Diagnosing
a WIN matters too: it can retire an over-cautious rule.
"""
from __future__ import annotations

import json
import re as _re
from dataclasses import replace

import structlog

from app.services import llm
from app.services.user_context import using_uid
from .types import Ctx, Lesson
from . import mistake_ledger

log = structlog.get_logger("orch_learner")

_PROMPT = """You are the risk-learning analyst for an options auto-trader.
A trade just CLOSED. Diagnose it into ONE structured lesson.

CLOSED TRADE:
{trade}

MISTAKES WE ALREADY TRACK (match/escalate these; do not invent near-duplicates):
{ledger}

Return STRICT JSON, no prose:
{{
  "kind": "loss" | "win" | "scratch",
  "pattern": "short_stable_snake_case_key",   // reuse an existing pattern if this is the same mistake
  "conditions": {{                              // the matchable setup; OMIT a key to make it a wildcard
     "segment": "MCX|INDEX|EQUITY" | null,
     "underlying": "NATURALGAS|NIFTY|..." | null,
     "side": "CE|PE" | null,
     "regime": "trending|choppy|hostile" | null,
     "window": "open|lunch|power-hour|pre-close" | null
  }},
  "action": "avoid" | "downsize" | "widen_sl" | "widen_target" | "none",
  "severity": 1 | 2 | 3,
  "lesson": "one sentence, concrete",
  "param_hint": null | {{"param": "trailBufferPct|slPct|targetPct|trailActivatePct", "delta_pct": <signed number>}}
}}
Rules: a WINNING trade is almost always action "none" (unless a rule was needlessly
strict → suggest widen/none). Only a repeated, clearly-causal loss earns "avoid".
Keep conditions as GENERAL as the evidence supports (wildcards over false specificity)."""


_OPT_RE = _re.compile(r"^([A-Z][A-Z&\-]*?)\d{0,2}[A-Z]{3}\d{2}\d+(?:CE|PE)$")


def _underlying_of(symbol: str) -> str | None:
    """Underlying from an option symbol: NIFTY11AUG2624500PE -> NIFTY.

    Deterministic, so a lesson can always be scoped to the instrument it came
    from even when the model does not name one.
    """
    sym = (symbol or "").upper().strip()
    if not sym:
        return None
    m = _OPT_RE.match(sym)
    if m:
        return m.group(1)
    # Futures/commodity tokens (e.g. 573900_MFO) carry no readable underlying.
    return None if ("_" in sym or sym.isdigit()) else sym.split()[0] or None


async def diagnose(ctx: Ctx, trade: dict) -> Lesson | None:
    """LLM-diagnose one closed trade. Returns a Lesson (or None on parse/After
    failure — we never fabricate a lesson we couldn't derive)."""
    ledger = await mistake_ledger.recent(ctx.uid, limit=15)
    prompt = _PROMPT.format(
        trade=json.dumps(trade, default=str, indent=2),
        ledger=json.dumps(ledger, default=str, indent=2) if ledger else "(none yet)")
    try:
        with using_uid(ctx.uid):
            data = await llm.llm_json(prompt)
    except Exception as e:  # noqa: BLE001
        log.warning("orch_learner_error", uid=ctx.uid, err=str(e)[:140])
        return None
    if not isinstance(data, dict) or not data.get("pattern"):
        return None
    # A model that cannot name the pattern must not be recorded AS a pattern.
    # Until 2026-08-06 the literal string "none" passed this truthiness check and
    # was stored as though it were a real finding: AB10001 accumulated 116 hits
    # on a lesson called `none`. Because the ledger escalates any repeated
    # downsize into a hard veto at 3 hits, a bucket that means "no cause found"
    # was on course to block trades — and it can never be reasoned about, because
    # it names nothing. Treat these as no-diagnosis and leave the trade unlearned
    # rather than pollute the ledger with a placeholder.
    _pat = str(data.get("pattern") or "").strip().lower()
    if _pat in ("none", "null", "n/a", "na", "unknown", "no_pattern", "-"):
        log.info("orch_learner_no_pattern", uid=ctx.uid,
                 kind=str(data.get("kind") or "?"),
                 detail="model found no nameable pattern — not recorded")
        return None
    try:
        lesson = Lesson(
            kind=str(data.get("kind") or "loss"),
            pattern=str(data["pattern"]).strip().lower().replace(" ", "_")[:96],
            conditions={k: v for k, v in (data.get("conditions") or {}).items() if v},
            action=str(data.get("action") or "none"),
            lesson=str(data.get("lesson") or "")[:500],
            severity=int(data.get("severity") or 1),
            param_hint=data.get("param_hint") if isinstance(data.get("param_hint"), dict) else None,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("orch_learner_bad_shape", uid=ctx.uid, err=str(e)[:120])
        return None
    # SCOPE THE LESSON FROM THE TRADE, not from the model (2026-08-06).
    #
    # The prompt asks the model to fill `conditions`, and it reliably names a
    # segment for MCX and index trades but often omits it for stock options. A
    # lesson with no segment and no underlying is a WILDCARD in guard_candidate,
    # which is how AB10003 ended up with one rule vetoing every PE trade in every
    # segment. The ledger now refuses those outright — correct, but it would mean
    # stock losses teach nothing at all, and stock is the bulk of the book. That
    # is exactly the gap behind "zero FNO patterns in the ledger".
    #
    # We already KNOW the segment and underlying deterministically: they are
    # properties of the trade being diagnosed. Fill them in rather than asking
    # the model to restate facts it was given, and only where it left a blank —
    # a model-supplied scope still wins.
    try:
        _cond = dict(lesson.conditions or {})
        if not _cond.get("segment"):
            _exch = str(trade.get("exchange") or "").upper()
            _seg = {"NFO": "NFO", "BFO": "BFO", "MCX": "MCX", "MFO": "MCX",
                    "NSE": "NSE", "BSE": "BSE"}.get(_exch)
            if _seg:
                _cond["segment"] = _seg
        if not _cond.get("underlying"):
            _u = _underlying_of(str(trade.get("symbol") or ""))
            if _u:
                _cond["underlying"] = _u
        if _cond != (lesson.conditions or {}):
            lesson = replace(lesson, conditions=_cond)
            log.info("orch_lesson_scoped", uid=ctx.uid, pattern=lesson.pattern,
                     segment=_cond.get("segment"), underlying=_cond.get("underlying"))
    except Exception as e:  # noqa: BLE001 — scoping is best-effort
        log.debug("orch_lesson_scope_failed", err=str(e)[:100])

    log.info("orch_learned", uid=ctx.uid, pattern=lesson.pattern, action=lesson.action,
             kind=lesson.kind)
    return lesson
