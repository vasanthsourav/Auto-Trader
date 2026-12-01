"""Fund-allocation service — BRD section 4.2.3.

Owns:
  * Resolving the effective ₹ envelope for each strategy from its
    allocation_mode + value.
  * Enforcing the invariant: ``Σ allocations + reserve ≤ 100% of total
    capital``.
  * Pre-trade envelope check (called from entry.py) — does this trade
    fit inside the strategy's remaining envelope?
  * Re-distribution math when strategies are added / paused / removed.

Allocation modes (per BRD):
  * ``fixed_rupee`` — explicit ₹ amount.
  * ``percent`` — % of investable capital (total − reserve).
  * ``equal_weight`` — split (total − reserve − fixed/percent commitments)
                       equally among equal_weight strategies.
"""

from __future__ import annotations

from typing import Any

import structlog

from app.repositories import audit as audit_repo
from app.repositories import corpus as corpus_data
from app.repositories import strategies as strategies_repo
from app.repositories import users as users_data

log = structlog.get_logger("allocation")


# ── Snapshot ───────────────────────────────────────────────────────────


async def _used_by_strategy(user_id: int) -> dict[int, float]:
    """Per-strategy currently-deployed ₹: open paper positions
    (qty × entry_price) + open delivery holdings (invested_value).
    Returns ``{strategy_id: used_rupee}``. Strategies absent from this
    map have ₹0 deployed."""
    from app.database import client as db
    out: dict[int, float] = {}
    pos_rows = await db.query(
        """SELECT strategy_id, COALESCE(SUM(qty * entry_price), 0) AS v
             FROM paper_positions
            WHERE user_id = :u AND status = 'OPEN'
              AND strategy_id IS NOT NULL
            GROUP BY strategy_id""",
        {"u": user_id},
    )
    for r in pos_rows:
        out[int(r["strategy_id"])] = out.get(int(r["strategy_id"]), 0.0) \
            + float(r["v"] or 0)
    hold_rows = await db.query(
        """SELECT strategy_id, COALESCE(SUM(invested_value), 0) AS v
             FROM holdings
            WHERE user_id = :u AND status = 'OPEN'
              AND strategy_id IS NOT NULL
            GROUP BY strategy_id""",
        {"u": user_id},
    )
    for r in hold_rows:
        out[int(r["strategy_id"])] = out.get(int(r["strategy_id"]), 0.0) \
            + float(r["v"] or 0)
    return out


async def snapshot(uid: str) -> dict[str, Any]:
    """Return a portfolio-wide allocation view: total capital, reserve
    buffer, per-strategy envelope (₹ + %), unallocated free cash, and
    per-strategy used / remaining headroom."""
    user_id = await users_data.ensure_user(uid)
    corpus = await corpus_data.get_corpus(uid) or {}
    total = float(corpus.get("currentCorpus") or corpus.get("current_corpus") or 0)
    reserve_pct = float(corpus.get("reserve_buffer_pct") or 10.0)
    reserve_rupee = round(total * reserve_pct / 100.0, 2)
    investable = max(0.0, total - reserve_rupee)

    strategies = [
        s for s in await strategies_repo.list_for_user(user_id)
        if s["status"] in ("active", "paused")
    ]
    used = await _used_by_strategy(user_id)
    return _compute_envelopes(total, investable, reserve_rupee,
                              reserve_pct, strategies, used)


def _compute_envelopes(total: float, investable: float, reserve_rupee: float,
                       reserve_pct: float,
                       strategies: list[dict[str, Any]],
                       used_by_id: dict[int, float] | None = None
                       ) -> dict[str, Any]:
    """Pure function — given totals + the strategy list + per-strategy
    deployed-rupee map, returns the resolved envelopes including
    used/remaining headroom. Split out for unit-testability."""
    used_by_id = used_by_id or {}
    fixed_sum = 0.0
    percent_sum_pct = 0.0
    equal_weight_count = 0
    for s in strategies:
        mode = s["allocation_mode"]
        val = float(s["allocation_value"] or 0)
        if mode == "fixed_rupee":
            fixed_sum += val
        elif mode == "percent":
            percent_sum_pct += val
        elif mode == "equal_weight":
            equal_weight_count += 1

    percent_rupee = (investable - fixed_sum) * (percent_sum_pct / 100.0) \
                    if investable > fixed_sum else 0.0
    committed = fixed_sum + percent_rupee
    equal_pool = max(0.0, investable - committed)
    equal_each = (equal_pool / equal_weight_count) if equal_weight_count else 0.0

    out_strategies: list[dict[str, Any]] = []
    for s in strategies:
        mode = s["allocation_mode"]
        val = float(s["allocation_value"] or 0)
        if mode == "fixed_rupee":
            envelope = val
        elif mode == "percent":
            envelope = (investable - fixed_sum) * (val / 100.0) \
                        if investable > fixed_sum else 0.0
        else:  # equal_weight
            envelope = equal_each
        envelope = round(envelope, 2)
        used = round(float(used_by_id.get(int(s["id"]), 0.0)), 2)
        remaining = round(max(0.0, envelope - used), 2)
        out_strategies.append({
            "id": s["id"], "name": s["name"], "status": s["status"],
            "mode": mode, "value": val,
            "envelope_rupee": envelope,
            "envelope_pct": round(envelope / total * 100, 2) if total else 0,
            "envelope_used": used,
            "envelope_remaining": remaining,
            "envelope_used_pct": round(used / envelope * 100, 2)
                                  if envelope > 0 else 0,
            "current_capital": float(s.get("current_capital") or 0),
            "realised_pnl": float(s.get("realised_pnl") or 0),
            "unrealised_pnl": float(s.get("unrealised_pnl") or 0),
        })
    allocated_rupee = sum(s["envelope_rupee"] for s in out_strategies)
    free_cash = round(max(0.0, investable - allocated_rupee), 2)
    return {
        "total_capital": round(total, 2),
        "reserve_pct": reserve_pct,
        "reserve_rupee": reserve_rupee,
        "investable": round(investable, 2),
        "allocated_rupee": round(allocated_rupee, 2),
        "free_cash": free_cash,
        "strategies": out_strategies,
    }


# ── Pre-trade envelope check ───────────────────────────────────────────


async def check_envelope(uid: str, strategy_id: int,
                          trade_cost: float) -> dict[str, Any]:
    """Pre-trade check: is there enough headroom in the strategy's
    envelope for this trade?

    Compares ``trade_cost`` to ``envelope_remaining = envelope − already-
    deployed`` (open paper positions + open delivery holdings tagged
    with this strategy). Returns ``{ok, reason, envelope, used,
    remaining, trade_cost}``. Caller emits the rejection if ``ok=False``.
    """
    snap = await snapshot(uid)
    s_info = next((s for s in snap["strategies"] if s["id"] == strategy_id),
                   None)
    if not s_info:
        return {"ok": False, "reason": "unknown_strategy"}
    envelope = float(s_info["envelope_rupee"])
    used = float(s_info["envelope_used"])
    remaining = float(s_info["envelope_remaining"])
    if trade_cost > remaining:
        return {
            "ok": False, "reason": "envelope_exceeded",
            "envelope": envelope, "used": used, "remaining": remaining,
            "trade_cost": trade_cost,
        }
    return {"ok": True, "envelope": envelope, "used": used,
            "remaining": remaining, "trade_cost": trade_cost}


# ── Reallocation ──────────────────────────────────────────────────────


async def reallocate(uid: str, strategy_id: int, *,
                      mode: str, value: float,
                      reason: str | None = None) -> dict[str, Any]:
    """Update a strategy's allocation mode + value.

    Semantics by mode (2026-05-26):
      * ``fixed_rupee`` — PER-TRADE budget. Each fire under this
        strategy sizes to floor(value / per_lot_cost) lots. Doesn't
        claim a portfolio share, so no sum-against-investable check.
      * ``percent`` / ``equal_weight`` — portfolio share semantics
        (legacy). Sum check still applies for these modes.

    Per-trade fixed_rupee skips the portfolio invariant entirely
    because two strategies each saying "₹20k per trade" don't
    compete — they're independent per-fire caps governed downstream
    by the buying-power gate. Audited.
    """
    user_id = await users_data.ensure_user(uid)
    target = await strategies_repo.get_by_id(strategy_id)
    if not target or target["user_id"] != user_id:
        raise ValueError(f"strategy {strategy_id} not found for {uid}")

    # Fast-path: per-trade budget needs no portfolio math. Persist + audit.
    if mode == "fixed_rupee":
        if value <= 0:
            raise ValueError("per-trade budget must be > 0")
        await strategies_repo.patch(strategy_id, {
            "allocation_mode": mode, "allocation_value": value,
        })
        await audit_repo.write(
            action="allocation.updated", user_id=user_id,
            target_type="strategy", target_id=strategy_id,
            details={"mode": mode, "value": value,
                     "semantics": "per_trade_budget", "reason": reason},
        )
        return await snapshot(uid)

    all_strategies = [
        s for s in await strategies_repo.list_for_user(user_id)
        if s["status"] in ("active", "paused")
    ]
    corpus = await corpus_data.get_corpus(uid) or {}
    total = float(corpus.get("currentCorpus") or corpus.get("current_corpus") or 0)
    reserve_pct = float(corpus.get("reserve_buffer_pct") or 10.0)
    reserve_rupee = round(total * reserve_pct / 100.0, 2)
    investable = max(0.0, total - reserve_rupee)

    # Apply the proposed change in-memory.
    for s in all_strategies:
        if s["id"] == strategy_id:
            s["allocation_mode"] = mode
            s["allocation_value"] = value

    # Auto-rebalance: when the new arrangement still over-claims, scale
    # the OTHER percent allocations down proportionally so the total
    # fits. The user explicitly named a budget for `strategy_id`; the
    # remaining strategies were in "percent of what's left" mode, so
    # clamping their percents to make room is the least-surprise fix.
    # Without this, lowering a fixed_rupee can paradoxically grow the
    # percent pool the over-claimed strategies feed from, and the user
    # gets a confusing "your reduction made it worse" rejection.
    rebalanced: list[tuple[int, float]] = []  # (id, new_value) for audit
    fixed_sum = sum(float(s["allocation_value"] or 0)
                    for s in all_strategies
                    if s["allocation_mode"] == "fixed_rupee")
    percent_pool = max(0.0, investable - fixed_sum)
    other_percent = [s for s in all_strategies
                     if s["allocation_mode"] == "percent"
                     and s["id"] != strategy_id]
    other_percent_sum = sum(float(s["allocation_value"] or 0) for s in other_percent)
    if percent_pool >= 0 and other_percent_sum > 100.001:
        # Scale all OTHER percent claims down so they sum to 100% of the
        # remaining pool. Strategy being edited is untouched.
        scale = 100.0 / other_percent_sum
        for s in other_percent:
            new_val = round(float(s["allocation_value"] or 0) * scale, 4)
            s["allocation_value"] = new_val
            rebalanced.append((s["id"], new_val))

    post_sim = _compute_envelopes(total, investable, reserve_rupee,
                                    reserve_pct, all_strategies)
    post_sum = float(post_sim.get("allocated_rupee") or 0)
    if post_sum > investable + 0.01:
        # Should not happen after rebalance — defensive hard-fail.
        raise ValueError(
            f"allocation invalid — sum ₹{post_sum:,.0f} > investable "
            f"₹{investable:,.0f} even after auto-rebalance."
        )

    # Persist the rebalance to the other percent strategies first so a
    # crash mid-write doesn't leave the row under edit pointing at a
    # smaller pool than it expects.
    for sid, new_val in rebalanced:
        await strategies_repo.patch(sid, {"allocation_value": new_val})
        await audit_repo.write(
            action="allocation.auto_rebalanced", user_id=user_id,
            target_type="strategy", target_id=sid,
            details={"new_value": new_val,
                     "reason": f"auto-scaled to fit fixed_rupee edit on strategy {strategy_id}"},
        )

    await strategies_repo.patch(strategy_id, {
        "allocation_mode": mode, "allocation_value": value,
    })
    await audit_repo.write(
        action="allocation.updated", user_id=user_id,
        target_type="strategy", target_id=strategy_id,
        details={"mode": mode, "value": value, "reason": reason},
    )
    return await snapshot(uid)


async def set_total_budget(uid: str, strategy_id: int, *,
                            total_budget: float | None,
                            reason: str | None = None) -> dict[str, Any]:
    """Set or clear the per-strategy total deployment cap.

    ``total_budget=None`` clears the cap (only per-trade allocation +
    buying-power gate constrain the strategy). Independent of mode —
    works for fixed_rupee, percent, and equal_weight alike. Doesn't
    interact with the portfolio-sum invariant because the cap is a
    spend ceiling, not a portfolio share. Audited.
    """
    user_id = await users_data.ensure_user(uid)
    target = await strategies_repo.get_by_id(strategy_id)
    if not target or target["user_id"] != user_id:
        raise ValueError(f"strategy {strategy_id} not found for {uid}")
    await strategies_repo.patch(strategy_id, {
        "total_budget_inr": total_budget,
    })
    await audit_repo.write(
        action="allocation.total_budget_set", user_id=user_id,
        target_type="strategy", target_id=strategy_id,
        details={"total_budget": total_budget, "reason": reason},
    )
    return await snapshot(uid)


async def set_reserve_buffer(uid: str, pct: float,
                              reason: str | None = None) -> dict[str, Any]:
    """Adjust the reserve buffer %. Must be ∈ [0, 50] — anything higher
    suggests a misconfig. Audited."""
    if pct < 0 or pct > 50:
        raise ValueError("reserve_buffer_pct must be in [0, 50]")
    user_id = await users_data.ensure_user(uid)
    await corpus_data.set_reserve_buffer_pct(uid, pct)
    await audit_repo.write(
        action="reserve_buffer.updated", user_id=user_id,
        target_type="corpus", target_id=user_id,
        details={"pct": pct, "reason": reason},
    )
    return await snapshot(uid)
