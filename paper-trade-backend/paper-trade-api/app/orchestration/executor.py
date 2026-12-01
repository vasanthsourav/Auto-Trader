"""Executor role — deterministic sizing + placement, mode-aware.

This is the ONE engine: sizing goes through the same `size_for_risk` for paper
and live (so a paper fill and a live fill are sized identically), and only the
final placement forks on Ctx.mode — paper_broker for paper, the live sleeve's
real the broker order API path for live. The Verdict's size_mult scales the risk budget
before sizing. No LLM here: money placement must be fast and deterministic.
"""
from __future__ import annotations

import structlog

from app.services import execution
from app.services import paper_broker
from app.live_sleeve import execute as live_exec
from .types import Proposal, Ctx, Verdict, ExecResult, Mode

log = structlog.get_logger("orch_executor")


def _exchange_for(segment: str) -> str:
    seg = (segment or "").upper()
    if seg == "MCX":
        return "MCX"
    if seg in ("INDEX", "FNO", "EQUITY"):
        return "NFO"
    return "NFO"


async def execute(proposal: Proposal, ctx: Ctx, verdict: Verdict, *,
                  per_trade_risk_inr: float, avl_funds: float,
                  strategy: str | None = None) -> ExecResult:
    """Size under the (downsized) risk budget and place in the active mode."""
    risk = max(0.0, per_trade_risk_inr * (verdict.size_mult if verdict else 1.0))
    if risk <= 0:
        return ExecResult(ok=False, mode=ctx.mode, reason="risk budget is zero after downsize")
    cand = proposal.to_candidate()

    # ── LIVE ────────────────────────────────────────────────────────────
    if ctx.mode is Mode.LIVE:
        if proposal.kind == "spread":
            paper_lots = int(proposal.raw.get("lot") or 1) or 1
            res = await live_exec.place_spread_live(
                ctx.uid, proposal.raw, paper_lots,
                per_trade_risk_inr=risk, avl_funds=avl_funds, strategy=strategy)
        else:
            res = await live_exec.place_live(
                ctx.uid, cand, per_trade_risk_inr=risk, avl_funds=avl_funds,
                strategy=strategy)
        sizing = res.get("sizing") or {}
        return ExecResult(
            ok=bool(res.get("ok")), mode=Mode.LIVE, order_num=res.get("ordNum"),
            qty=sizing.get("qty") or res.get("qtyPerLeg"),
            reason=res.get("reason") or "", raw=res)

    # ── PAPER (same sizer, paper fill) ──────────────────────────────────
    sizing = live_exec.size_for_risk(cand, risk, avl_funds)
    qty = int(sizing.get("qty") or 0)
    if qty <= 0:
        return ExecResult(ok=False, mode=Mode.PAPER,
                          reason=sizing.get("reason") or "sizer returned zero qty")
    sym = cand.get("optionSymbol") or cand.get("symbol")
    # STRICT no-re-entry (2026-07-24): one open position per contract — never
    # re-enter a contract already open (paper or live). Reject before the fill.
    if await paper_broker.is_contract_open(sym):
        return ExecResult(ok=False, mode=Mode.PAPER,
                          reason=f"duplicate_open_contract: {sym} already open")
    exch = cand.get("exchange") or _exchange_for(proposal.segment)
    order = {"symbol": sym, "exchange": exch, "side": "BUY", "qty": qty,
             "order_type": "LIMIT", "product": "MIS", "opening": True}
    fill = await execution.place_order(ctx.uid, **order)
    if not fill.get("orderNumber"):
        return ExecResult(ok=False, mode=Mode.PAPER,
                          reason=fill.get("statusMessage") or "paper entry not filled")
    entry = float(fill.get("fillPrice") or fill.get("ltp") or 0)
    order_id = fill.get("orderNumber") or ""
    await paper_broker.open_position(
        symbol=sym, exchange=exch, product="MIS", entry_price=entry, qty=qty,
        order_id=order_id, side="BUY", thesis=proposal.thesis,
        sl=proposal.sl, target=proposal.target, lot_size=proposal.lot_size)
    log.info("orch_paper_filled", uid=ctx.uid, sym=sym, qty=qty, entry=entry)
    return ExecResult(ok=True, mode=Mode.PAPER, order_num=order_id,
                      fill_price=entry, qty=qty, raw=fill)
