"""Manager role — deterministic trailing SL / target on OPEN positions.

Mode-aware exit management. Live delegates to the live sleeve's exit_monitor
(real square-off via the broker order API); paper delegates to the paper monitor's per-uid
tick. Both already ratchet a trailing stop and honour per-position SL/target
overrides. No LLM: exits must fire fast and never hallucinate. Critically, exit
management is NEVER gated on the entry kill switch — an open position is always
managed (see the 2026-07-08 fix).
"""
from __future__ import annotations

import structlog

from app.live_sleeve import trader as live
from app.services import monitor as paper_monitor
from .types import Ctx, Mode

log = structlog.get_logger("orch_manager")


async def manage(ctx: Ctx) -> dict:
    """Run one exit-management pass over the user's open positions in this mode.
    Returns a small summary; never raises into the orchestrator."""
    try:
        if ctx.mode is Mode.LIVE:
            return await live.exit_monitor(ctx.uid)
        await paper_monitor._tick_for_uid(ctx.uid)   # per-uid paper trailing tick
        return {"checked": "paper-tick", "mode": "paper"}
    except Exception as e:  # noqa: BLE001
        log.error("orch_manage_error", uid=ctx.uid, mode=ctx.mode.value, err=str(e)[:150])
        return {"checked": 0, "error": str(e)[:150]}
