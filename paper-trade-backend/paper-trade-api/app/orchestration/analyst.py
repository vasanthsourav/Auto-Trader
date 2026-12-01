"""Analyst role — turns the signal pipeline into typed Proposals.

The heavy lifting (conviction scoring, drivers, IV/PCR) already happens upstream
in services/signals.py; the Analyst surfaces the freshest candidates as
Proposal objects the rest of the pipeline can reason over, best conviction
first. An optional LLM pass annotates a sharper thesis (kept cheap — one call,
only on the top pick).
"""
from __future__ import annotations

import structlog

from app.services import signals as signals_mod
from .types import Proposal, Ctx

log = structlog.get_logger("orch_analyst")


def _to_proposal(sig: dict) -> Proposal:
    return Proposal(
        symbol=sig.get("symbol") or "",
        side=sig.get("side") or "",
        segment=sig.get("segment") or "",
        kind="option",
        option_symbol=sig.get("optionSymbol"),
        strike=sig.get("strike"),
        expiry_iso=sig.get("expiryISO"),
        premium=sig.get("entry") or sig.get("estPremium"),
        lot_size=sig.get("lotSize"),
        sl=sig.get("sl"),
        target=sig.get("target"),
        trail_pct=sig.get("trail"),
        conviction=sig.get("convictionPct"),
        thesis=sig.get("drivers") or "",
        raw=sig,
    )


async def propose(ctx: Ctx, *, limit: int = 5) -> list[Proposal]:
    """Freshest tradeable ideas as Proposals, highest conviction first. Stale /
    halted signals are dropped here so no downstream role has to know about them."""
    payload = await signals_mod.get_signals(ctx.uid)
    sigs = [s for s in (payload.get("signals") or [])
            if not s.get("stale") and not s.get("halts")]
    props = [_to_proposal(s) for s in sigs if s.get("symbol") and s.get("side")]
    props.sort(key=lambda p: (p.conviction or 0), reverse=True)
    log.info("orch_analyst_proposed", uid=ctx.uid, n=len(props),
             top=props[0].symbol if props else None)
    return props[:limit]
