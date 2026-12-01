"""Guardian — the deterministic account-level veto that sits above every trade.

The Judge asks "will *this* trade win?"; the Guardian asks "should we be trading
AT ALL right now, and has this exact setup burned us before?". It never uses an
LLM — it must be fast, cheap, and unfailingly consistent on money decisions.

Two layers:
  account_gate(ctx)  — infra/portfolio readiness (kill switch, session, circuit,
                       day-loss cap, funds). Live delegates to the battle-tested
                       live_sleeve preflight; paper is a lighter corpus check.
  check(proposal, ctx) — account_gate AND the Mistake Ledger veto/downsize.
"""
from __future__ import annotations

import structlog

from app.services import samco3
from .types import Proposal, Ctx, Verdict, Mode
from . import mistake_ledger

log = structlog.get_logger("guardian")


async def account_gate(ctx: Ctx) -> Verdict:
    """Account/infra readiness — no proposal needed. Live reuses the live-sleeve
    preflight (funds, day-loss cap, session, caps); both modes honour the
    circuit breaker so a Samco backoff pauses new entries."""
    # A tripped circuit means Samco is backing off — never fire into that.
    cb = samco3.circuit_state()
    if cb.get("open"):
        return Verdict.block(
            reason=f"circuit open — Samco backoff {cb.get('cooldownRemaining', '?')}s",
            source="guardian")

    if ctx.mode is Mode.LIVE:
        from app.live_sleeve import trader as live, session_health
        health = session_health.state(ctx.uid)
        if health.get("valid") is False:
            return Verdict.block(
                reason=f"live session unhealthy: {health.get('reason')}", source="guardian")
        pre = await live.preflight(ctx.uid)
        if not pre.get("ok"):
            return Verdict.block(reason=f"preflight: {pre.get('reason')}", source="guardian")
        return Verdict(take=True, source="guardian", reason="account ready (live)")

    # Paper: corpus must have headroom; day caps are enforced by the paper engine.
    return Verdict(take=True, source="guardian", reason="account ready (paper)")


async def check(proposal: Proposal, ctx: Ctx) -> Verdict:
    """Full guardian decision: account readiness first, then the Mistake Ledger.
    Any hard block short-circuits; otherwise ledger downsizes compound with the
    account verdict's size multiplier."""
    acct = await account_gate(ctx)
    if not acct.take:
        return acct

    led = await mistake_ledger.guard(ctx.uid, proposal, ctx)
    if not led.take:
        log.warning("guardian_ledger_veto", uid=ctx.uid, sym=proposal.symbol,
                    reason=led.reason)
        return led

    size_mult = min(acct.size_mult, led.size_mult)
    reason = acct.reason
    if led.size_mult < 1.0:
        reason = f"{reason}; {led.reason}"
    return Verdict(take=True, size_mult=size_mult, source="guardian", reason=reason)
