"""Judge role — the LLM go/no-go on a single Proposal.

Two desks, because one prompt cannot vet both:
  • EQUITY / INDEX → the existing services/judge.judge_trade (NIFTY regime, options
    edge map, learned playbook). We keep that intelligence intact.
  • MCX COMMODITY → its OWN judge here. The equity desk deliberately punts on MCX
    ("commodity — equity desk judge N/A"), so commodities were flowing through
    UNVETTED. This desk reasons in commodity terms (own momentum, IV, data-window
    reversals) and consults the Mistake Ledger for setups that have burned us.

Fail-open (take) on any LLM error — shadow/paper must never stall on a hiccup;
the live path is separately gated.
"""
from __future__ import annotations

import structlog

from app.services import judge as _svc_judge
from app.services import llm
from app.services.user_context import using_uid
from .types import Proposal, Ctx, Verdict
from . import mistake_ledger

log = structlog.get_logger("orch_judge")

_COMMODITY_PROMPT = """You are a disciplined MCX COMMODITY options-desk risk judge
(crude, natural gas, gold, silver, copper). A candidate is ABOUT TO FIRE.
Commodities trade on their OWN momentum and volatility — NOT equity/NIFTY regime.
Return STRICT JSON: {{"verdict":"take"|"skip","size_mult":0.0-1.5,"reason":"<=18 words"}}.

SKIP if: chasing an over-extended move, buying rich IV right into a known reversal
/ data window (inventory, EIA, expiry), thin conviction, or it matches a known
losing pattern below. size_mult: 1.0 normal, >1 only for textbook A+ momentum
entries, <1 to trim marginal ones. Bias toward selectivity — high win rate, not count.

CANDIDATE: {sym} {side}  conviction={conv}%  premium={prem}  thesis="{thesis}"
KNOWN MISTAKES ON THIS DESK (avoid repeating):
{mistakes}

JSON:"""


async def _judge_commodity(proposal: Proposal, ctx: Ctx) -> Verdict:
    mistakes = await mistake_ledger.recent(ctx.uid, limit=10)
    mtxt = "\n".join(
        f"- [{m['pattern']}×{m['hits']}] {m.get('lesson') or m['action']}"
        for m in mistakes if (m.get("segment") in (None, "MCX"))) or "(none yet)"
    prompt = _COMMODITY_PROMPT.format(
        sym=proposal.symbol, side=proposal.side, conv=proposal.conviction,
        prem=proposal.premium, thesis=(proposal.thesis or "")[:200], mistakes=mtxt)
    try:
        with using_uid(ctx.uid):
            out = await llm.llm_json(prompt, timeout_s=12)
        if not isinstance(out, dict):
            raise ValueError("non-dict")
        verdict = str(out.get("verdict", "take")).lower()
        reason = str(out.get("reason", ""))[:140]
        if verdict == "skip":
            return Verdict.block(reason=reason or "commodity judge: skip", source="judge:mcx")
        mult = max(0.0, min(1.5, float(out.get("size_mult", 1.0) or 1.0)))
        log.info("orch_judge_mcx", uid=ctx.uid, sym=proposal.symbol, verdict=verdict,
                 size_mult=mult, reason=reason)
        return Verdict(take=True, size_mult=min(1.0, mult),
                       reason=reason or "commodity judge: take", source="judge:mcx")
    except Exception as e:  # noqa: BLE001 — FAIL CLOSED + alarm (2026-07-13). Was
        # silently fail-OPEN (full-size take), which is how low-probability MCX buys
        # got rubber-stamped when the LLM was down. Now consistent with the general
        # judge below: an unavailable judge blocks, and it's LOUD (warning), never silent.
        log.warning("JUDGE_UNAVAILABLE", desk="mcx", uid=ctx.uid, sym=proposal.symbol,
                    err=str(e)[:80], msg="commodity judge down — failing CLOSED (skip)")
        return Verdict.block(reason="commodity judge unavailable — skip (fail safe)",
                             source="judge:mcx")


async def judge(proposal: Proposal, ctx: Ctx) -> Verdict:
    """LLM verdict on the proposal. MCX → commodity desk; else → equity desk.
    'skip' → block; 'take' → carry the size multiplier. Never raises."""
    if (proposal.segment or "").upper() == "MCX":
        return await _judge_commodity(proposal, ctx)
    try:
        res = await _svc_judge.judge_trade(proposal.to_candidate(), ctx.uid)
    except Exception as e:  # noqa: BLE001
        log.warning("orch_judge_error", uid=ctx.uid, sym=proposal.symbol, err=str(e)[:120])
        return Verdict.block(reason="judge unavailable — skip (fail safe)", source="judge")

    verdict = (res.get("verdict") or "skip").lower()
    reason = res.get("reason") or ""
    if verdict != "take":
        return Verdict.block(reason=reason or "judge: skip", source="judge")
    mult = float(res.get("size_mult") or 1.0)
    return Verdict(take=True, size_mult=max(0.0, min(1.0, mult)),
                   reason=reason or "judge: take", source="judge")
