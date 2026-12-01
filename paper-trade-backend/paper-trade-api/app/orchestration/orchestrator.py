"""Orchestrator — the coordinator that sequences the roles on ONE engine.

Three entry points, all mode-aware (paper | live via Ctx.mode):

  run_entry(ctx)   Guardian account gate → Analyst proposes → per proposal:
                   Guardian (ledger) + Judge (LLM) → Executor places. Stops at
                   the first successful placement (one entry per run, like the
                   existing engine). The per-day/per-underlier caps in the book
                   give exactly-once across runs.

  run_manage(ctx)  Manager runs one trailing SL/target pass over open positions.

  run_learn(ctx, closed)   per closed trade: Learner diagnoses → Adapter installs
                   the lesson (ledger + recommendations). Closes the loop.

This module is NOT wired into the scheduler yet — it is invoked explicitly (tests
/ shadow) until we validate it. The running system is untouched.
"""
from __future__ import annotations

import structlog

from app.live_sleeve import trader as live
from .types import Ctx, Verdict, Mode
from . import guardian, analyst, judge, executor, manager, learner, adapter

log = structlog.get_logger("orchestrator")


async def run_entry(ctx: Ctx, *, per_trade_risk_inr: float | None = None,
                    avl_funds: float | None = None, strategy: str | None = None,
                    shadow: bool = False) -> dict:
    """One disciplined entry attempt end-to-end. Returns a trace of what was
    evaluated and whether anything was placed.

    shadow=True runs the FULL decision pipeline (guardian → analyst → judge) but
    STOPS before execution — it logs what it WOULD have placed and returns. Used
    to validate the orchestrator against live signals with zero side effects
    before it is ever allowed to trade."""
    gate = await guardian.account_gate(ctx)
    if not gate.take:
        return {"placed": False, "stage": "account_gate", "reason": gate.reason}

    # Resolve the risk budget + spendable funds for this mode.
    if ctx.mode is Mode.LIVE:
        pre = await live.preflight(ctx.uid)
        if not pre.get("ok"):
            return {"placed": False, "stage": "preflight", "reason": pre.get("reason")}
        risk = per_trade_risk_inr or float((pre.get("settings") or {}).get("perTradeRiskInr") or 0)
        avl = avl_funds if avl_funds is not None else float(pre.get("cash") or pre.get("funds") or 0)
    else:
        risk = per_trade_risk_inr or 5000.0
        avl = avl_funds if avl_funds is not None else 1e7   # paper virtual funds

    proposals = await analyst.propose(ctx)
    if not proposals:
        return {"placed": False, "stage": "analyst", "reason": "no proposals"}

    evaluated: list[dict] = []
    for p in proposals:
        g = await guardian.check(p, ctx)            # account readiness + mistake ledger
        if not g.take:
            evaluated.append({"sym": p.symbol, "skip": g.reason, "by": "guardian"})
            continue
        j = await judge.judge(p, ctx)               # LLM go/no-go
        if not j.take:
            evaluated.append({"sym": p.symbol, "skip": j.reason, "by": "judge"})
            continue
        size_mult = min(g.size_mult, j.size_mult)   # ledger downsize ∧ judge downsize
        verdict = Verdict(take=True, size_mult=size_mult,
                          reason=f"guardian[{g.reason}] judge[{j.reason}]")
        if shadow:
            # Full decision made — log what we WOULD do, place nothing. Stop at
            # the first would-place (mirrors one-entry-per-run + caps LLM cost).
            evaluated.append({"sym": p.symbol, "wouldPlace": True,
                              "sizeMult": round(size_mult, 3), "reason": verdict.reason})
            log.warning("ORCH_SHADOW_WOULD_PLACE", uid=ctx.uid, mode=ctx.mode.value,
                        sym=p.symbol, sizeMult=round(size_mult, 3),
                        conviction=p.conviction, reason=verdict.reason)
            return {"placed": False, "shadow": True, "wouldPlace": True,
                    "symbol": p.symbol, "sizeMult": round(size_mult, 3),
                    "evaluated": evaluated}
        res = await executor.execute(p, ctx, verdict, per_trade_risk_inr=risk,
                                     avl_funds=avl, strategy=strategy)
        evaluated.append({"sym": p.symbol, "placed": res.ok, "sizeMult": round(size_mult, 3),
                          "reason": res.reason})
        if res.ok:
            log.warning("ORCH_ENTRY", uid=ctx.uid, mode=ctx.mode.value, sym=p.symbol,
                        order=res.order_num, sizeMult=size_mult)
            return {"placed": True, "symbol": p.symbol, "mode": ctx.mode.value,
                    "order": res.order_num, "fill": res.fill_price, "qty": res.qty,
                    "sizeMult": round(size_mult, 3), "evaluated": evaluated}
    return {"placed": False, "stage": "exhausted", "evaluated": evaluated}


async def run_manage(ctx: Ctx) -> dict:
    """One exit-management pass (trailing SL / target) over open positions."""
    return await manager.manage(ctx)


async def run_learn(ctx: Ctx, closed_trades: list[dict]) -> dict:
    """Diagnose each closed trade and install the lesson so it can't recur."""
    results = []
    diagnosed: list[str] = []      # trade keys that actually produced a lesson
    for t in closed_trades:
        lesson = await learner.diagnose(ctx, t)
        applied = await adapter.apply(ctx, lesson)
        if lesson is not None:
            diagnosed.append(str(t.get("tradeKey") or ""))
        results.append({"trade": t.get("symbol"), "kind": lesson.kind if lesson else None,
                        "pattern": lesson.pattern if lesson else None, "applied": applied})
    # `diagnosed` exists so the caller can mark ONLY the trades a lesson was
    # actually drawn from. Until 2026-08-06 the scheduler marked every trade in
    # the batch regardless, so whenever the LLM was unreachable — which happened
    # on this machine whenever DNS lagged a wake — `diagnose()` returned None,
    # the trade was still flagged learned, and `unlearned_closed` excluded it
    # forever. The trade was consumed without ever being read. That is how 1307
    # "learned" trades produced only 9 ledger entries: the failures were silent
    # and permanent, and the empty backlog made it look healthy.
    log.info("orch_learn_done", uid=ctx.uid, n=len(results),
             diagnosed=len(diagnosed), undiagnosed=len(results) - len(diagnosed))
    return {"learned": results, "diagnosedKeys": diagnosed}
