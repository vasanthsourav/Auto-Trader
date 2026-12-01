"""Strategy lifecycle service — BRD section 4.2.

Owns:
  * Creation + validation (allocation sums to ≤ 100% of investable cap).
  * Lifecycle transitions: active ↔ paused, → stopped, → killed.
    Every transition is audited.
  * Realised / unrealised / drawdown roll-up (called by monitor +
    paper_broker hooks).
  * Resolution of the "active strategy" for a given uid (used by the
    auto-trader until per-strategy routing lands).

Doesn't talk SQL directly — that's ``repositories.strategies``. Doesn't
own allocation math either — that's ``services.allocation``. This is
just the lifecycle co-ordinator.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog

from app.repositories import audit as audit_repo
from app.repositories import strategies as strategies_repo
from app.repositories import users as users_data

log = structlog.get_logger("strategies")


# Canonical names for the seeded agentic strategies. New agentic
# strategies (e.g. Commodity Momentum 2026-05-21) get their own entry
# here so auto_trader can route signals to the right strategy_id.
AGENTIC_STRATEGY_NAME = "Agentic Bounce + News"
COMMODITY_STRATEGY_NAME = "Commodity Momentum"


# ── Lookups ────────────────────────────────────────────────────────────


async def list_for(uid: str,
                   status: str | None = None) -> list[dict[str, Any]]:
    user_id = await users_data.ensure_user(uid)
    return await strategies_repo.list_for_user(user_id, status=status)


async def get(strategy_id: int) -> dict[str, Any] | None:
    return await strategies_repo.get_by_id(strategy_id)


async def get_by_name(uid: str, name: str) -> dict[str, Any] | None:
    user_id = await users_data.ensure_user(uid)
    return await strategies_repo.get_by_name(user_id, name)


async def active_strategy_for(uid: str) -> dict[str, Any] | None:
    """Return the first active **agentic** strategy for this uid. Kept
    for backwards-compat callers; new code should use
    ``active_agentic_strategies_for`` which returns ALL active agentic
    strategies (multi-asset routing — equity FNO + commodity MCX).

    Critical: must ONLY return strategies of type ``agentic`` —
    templates and chat strategies have their own executors
    (``template_executor``, ``chat_executor``) that fire directly on
    rule pass without going through the conviction-threshold or
    fights_index gates."""
    actives = await active_agentic_strategies_for(uid)
    return actives[0] if actives else None


async def active_agentic_strategies_for(uid: str) -> list[dict[str, Any]]:
    """All active agentic strategies for this uid, in seed-order. Each
    one routes signals matching its ``segment`` (FNO equity options,
    MCX commodity futures, etc.). Auto-trader iterates this list per
    tick so multiple asset classes fire independently."""
    actives = await list_for(uid, status="active")
    return [s for s in actives if (s.get("type") or "") == "agentic"]


# ── Creation ──────────────────────────────────────────────────────────


async def create(uid: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a new strategy. Idempotent on (user_id, name) — if a row
    with the same name exists for the user, returns the existing one
    rather than inserting a duplicate."""
    user_id = await users_data.ensure_user(uid)
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("strategy.name required")
    existing = await strategies_repo.get_by_name(user_id, name)
    if existing:
        return existing
    # Shadow-first is enforced HERE, not per-endpoint (2026-07-03): every
    # user-authored strategy (template/chat/manual) starts in 'shadow' —
    # evaluated live, outcomes recorded, zero capital — unless the caller
    # is the internal seeder ('agentic') or explicitly overrides.
    if "status" not in payload and (payload.get("type") or "") != "agentic":
        payload = {**payload, "status": "shadow"}
    sid = await strategies_repo.create(user_id, payload)
    created = await strategies_repo.get_by_id(sid)
    await audit_repo.write(
        action="strategy.created", user_id=user_id,
        target_type="strategy", target_id=sid,
        details={"name": name, "type": payload.get("type"),
                 "segment": payload.get("segment"),
                 "allocation_mode": payload.get("allocation_mode"),
                 "allocation_value": payload.get("allocation_value")},
    )
    return created or {}


async def update(uid: str, strategy_id: int,
                 payload: dict[str, Any]) -> dict[str, Any]:
    """Strategy Studio edit (2026-07-03). Owners may change name,
    description, rules, rms_overrides, allocation and segment.

    Safety rule of the product: EDITED LOGIC IS UNPROVEN LOGIC. Changing
    ``rules`` or ``rms_overrides`` on an ACTIVE strategy demotes it to
    'shadow' — it trades on paper-shadow only until it re-proves itself
    (see promote()). Cosmetic edits (name/description) don't demote."""
    user_id = await users_data.ensure_user(uid)
    s = await strategies_repo.get_by_id(strategy_id)
    if not s or int(s["user_id"]) != int(user_id):
        raise ValueError("strategy not found")
    editable = {k: payload[k] for k in
                ("name", "description", "rules", "rms_overrides",
                 "allocation_mode", "allocation_value", "segment")
                if k in payload}
    if not editable:
        return s
    logic_changed = "rules" in editable or "rms_overrides" in editable
    if logic_changed and s["status"] == "active":
        editable["status"] = "shadow"
    await strategies_repo.patch(strategy_id, editable)
    await audit_repo.write(
        action="strategy.updated", user_id=user_id,
        target_type="strategy", target_id=strategy_id,
        details={"fields": sorted(editable.keys()),
                 "demoted_to_shadow": bool(logic_changed and s["status"] == "active")})
    return await strategies_repo.get_by_id(strategy_id) or {}


async def _backtest_gate(strategy_id: int, wr_floor: float,
                         *, min_trades: int = 20, max_dd: float = 30.0) -> dict[str, Any]:
    """Rule-based strategies must clear a BACKTEST before promotion — a lucky
    shadow streak isn't proof; a replay on history is harder to fake. Requires
    the latest completed backtest to be profitable, ≥min_trades, win rate ≥ the
    same floor as the shadow bar, drawdown within cap, AND to pass a walk-forward
    PROXY: the second half of the equity curve must still make money (curve-fit
    strategies look great early then bleed). True OOS walk-forward is Phase 2.5;
    this catches the most common overfit failure today. (2026-07-13)"""
    from app.database import client as db
    import json as _json
    row = await db.query_one(
        """SELECT win_rate_pct, total_pnl, trade_count, max_drawdown_pct,
                  equity_curve_json FROM backtests
           WHERE strategy_id = :s AND status = 'completed'
           ORDER BY finished_at DESC LIMIT 1""", {"s": strategy_id})
    if not row:
        return {"ok": False, "reason": "no completed backtest — run one before promoting a rule-based strategy"}
    wr = float(row["win_rate_pct"] or 0); pnl = float(row["total_pnl"] or 0)
    n = int(row["trade_count"] or 0); dd = float(row["max_drawdown_pct"] or 0)
    if n < min_trades:
        return {"ok": False, "reason": f"backtest too thin — {n} trades (need ≥{min_trades})"}
    if pnl <= 0:
        return {"ok": False, "reason": f"backtest not profitable (₹{pnl:,.0f})"}
    if wr < wr_floor:
        return {"ok": False, "reason": f"backtest win rate {wr:.0f}% < {wr_floor:.0f}% floor"}
    if dd > max_dd:
        return {"ok": False, "reason": f"backtest max drawdown {dd:.0f}% > {max_dd:.0f}% cap"}
    try:
        curve = _json.loads(row["equity_curve_json"] or "[]")
        vals = [float(p.get("equity", p.get("corpus", 0)) if isinstance(p, dict) else p)
                for p in curve]
        if len(vals) >= 8:
            mid = len(vals) // 2
            if (vals[-1] - vals[mid]) <= 0:
                return {"ok": False,
                        "reason": "fails walk-forward proxy — the 2nd half of the backtest lost money (curve-fit risk)"}
    except Exception:  # noqa: BLE001 — curve parse is best-effort
        pass
    return {"ok": True, "backtest": {"winRate": round(wr, 1), "pnl": round(pnl),
                                     "trades": n, "maxDD": round(dd, 1)}}


async def promote(uid: str, strategy_id: int) -> dict[str, Any]:
    """shadow → active, ONLY on a proven record: the strategy's resolved
    shadow counterfactuals must show >= EDGE_PROVEN_WINRATE wins over
    >= EDGE_PROVEN_MIN_N samples (the same bar the long-option demotion
    uses). This is the product's core safety promise: no strategy — ours
    or the user's — carries capital before it has earned it."""
    from app.database import client as db
    from app.services import analyst
    user_id = await users_data.ensure_user(uid)
    s = await strategies_repo.get_by_id(strategy_id)
    if not s or int(s["user_id"]) != int(user_id):
        raise ValueError("strategy not found")
    if s["status"] != "shadow":
        return {"ok": False, "reason": f"strategy is {s['status']}, not shadow"}
    min_n = int(await analyst.tuned("EDGE_PROVEN_MIN_N", 30))
    wr_floor = float(await analyst.tuned("EDGE_PROVEN_WINRATE", 55))
    # Rule-based strategies (a replayable rule tree) must ALSO clear a backtest —
    # both the live-forward shadow record AND the historical replay. Agentic
    # strategies (no rule tree) can't be replayed → shadow record alone.
    is_rule_based = bool((s.get("rules_json") or "").strip()) and (s.get("type") or "") != "agentic"
    if is_rule_based:
        bt = await _backtest_gate(strategy_id, wr_floor)
        if not bt.get("ok"):
            return {"ok": False, "proven": False, "needsBacktest": True,
                    "reason": bt.get("reason")}
    row = await db.query_one(
        """SELECT COUNT(*) n, COALESCE(SUM(win = 1), 0) w FROM shadow_trades
           WHERE user_id = :u AND strategy_id = :s AND status = 'closed'
             AND win IS NOT NULL""",
        {"u": user_id, "s": strategy_id})
    n = int(row["n"]) if row else 0
    wins = int(row["w"]) if row else 0
    rate = (wins / n * 100) if n else 0.0
    if n < min_n or rate < wr_floor:
        return {"ok": False, "proven": False, "samples": n, "winRate": round(rate, 1),
                "needSamples": min_n, "needWinRate": wr_floor,
                "reason": (f"not proven yet — {wins}/{n} wins ({rate:.0f}%); "
                           f"needs ≥{wr_floor:.0f}% over ≥{min_n} shadow trades")}
    out = await _transition(strategy_id, new_status="active",
                            action="strategy.promoted",
                            details={"samples": n, "win_rate": round(rate, 1)})
    return {"ok": True, "proven": True, "samples": n,
            "winRate": round(rate, 1), "strategy": out}


# ── Lifecycle transitions ─────────────────────────────────────────────


async def _transition(strategy_id: int, *, new_status: str,
                       action: str,
                       extra_fields: dict[str, Any] | None = None,
                       details: dict[str, Any] | None = None) -> dict[str, Any]:
    s = await strategies_repo.get_by_id(strategy_id)
    if not s:
        raise ValueError(f"strategy {strategy_id} not found")
    if s["status"] == new_status:
        return s
    fields: dict[str, Any] = {"status": new_status}
    if extra_fields:
        fields.update(extra_fields)
    await strategies_repo.patch(strategy_id, fields)
    await audit_repo.write(
        action=action, user_id=s["user_id"],
        target_type="strategy", target_id=strategy_id,
        details={"from": s["status"], "to": new_status, **(details or {})},
    )
    return await strategies_repo.get_by_id(strategy_id) or {}


async def pause(strategy_id: int,
                reason: str | None = None) -> dict[str, Any]:
    """Halt new entries on this strategy but keep monitoring open
    positions. BRD 4.2.4."""
    return await _transition(
        strategy_id, new_status="paused", action="strategy.paused",
        extra_fields={"paused_at": datetime.now(timezone.utc)},
        details={"reason": reason} if reason else None,
    )


async def resume(strategy_id: int) -> dict[str, Any]:
    # Stamp a fresh drawdown-circuit baseline so the next
    # drawdown_monitor sweep doesn't immediately re-pause this strategy
    # on the same historical equity curve that just got it paused.
    # BRD 4.5.3 explicitly calls the dd circuit a "soft" — user resumes
    # *because* they reviewed and decided to continue, so the dd window
    # starts fresh from this moment. See sql_files/006_dd_baseline_at.sql.
    return await _transition(
        strategy_id, new_status="active", action="strategy.resumed",
        extra_fields={"paused_at": None,
                      "dd_baseline_at": datetime.now(timezone.utc)},
    )


async def stop(strategy_id: int,
               reason: str | None = None) -> dict[str, Any]:
    """Soft stop — strategy won't fire new entries; positions remain
    until the user closes them. ``killed`` is the hard variant that
    also squares off positions (handled by paper_broker.square_off_all
    invoked alongside this call when the kill switch is hit)."""
    return await _transition(
        strategy_id, new_status="stopped", action="strategy.stopped",
        extra_fields={"stopped_at": datetime.now(timezone.utc)},
        details={"reason": reason} if reason else None,
    )


async def kill(strategy_id: int,
               reason: str | None = None) -> dict[str, Any]:
    """Hard stop — caller is expected to also square off open positions
    (see paper_broker.square_off_all). This just flips the status +
    audit. BRD 4.5.5 kill switch."""
    return await _transition(
        strategy_id, new_status="killed", action="strategy.killed",
        extra_fields={"stopped_at": datetime.now(timezone.utc)},
        details={"reason": reason} if reason else None,
    )


async def delete(strategy_id: int,
                  reason: str | None = None) -> dict[str, Any]:
    """Soft-delete — strategy is hidden from lists and skipped by the
    chat / template executors, but the row is preserved so historical
    backtests + audit trail still link to it. Use ``kill`` for an
    operational stop that keeps the strategy visible."""
    return await _transition(
        strategy_id, new_status="deleted", action="strategy.deleted",
        extra_fields={"stopped_at": datetime.now(timezone.utc)},
        details={"reason": reason} if reason else None,
    )


async def reset_stats(strategy_id: int,
                      reason: str | None = None) -> dict[str, Any]:
    """Forward-testing reset (BRD 4.2.4) — zero the strategy's P&L and
    drawdown counters so the user can restart the forward test cleanly.

    DOES NOT touch trade history or signals (the user can still inspect
    what happened on the prior run). DOES NOT close open positions —
    those continue under the new counter. Audited so the equity curve
    annotation can show the reset moment.
    """
    s = await strategies_repo.get_by_id(strategy_id)
    if not s:
        raise ValueError(f"strategy {strategy_id} not found")
    await strategies_repo.patch(strategy_id, {
        "realised_pnl": 0, "unrealised_pnl": 0,
        "current_capital": 0, "peak_capital": 0,
        "max_drawdown_pct": 0,
    })
    await audit_repo.write(
        action="strategy.stats_reset", user_id=s["user_id"],
        target_type="strategy", target_id=strategy_id,
        details={"reason": reason} if reason else None,
    )
    log.info("strategy_stats_reset", strategy_id=strategy_id, reason=reason)
    return await strategies_repo.get_by_id(strategy_id) or {}


async def update_metrics(strategy_id: int, *,
                          realised_delta: float = 0.0,
                          unrealised: float | None = None,
                          current_capital: float | None = None) -> None:
    """Roll up P&L into the strategy row. Called by paper_broker after a
    fill and by monitor every tick. Cheap UPDATE; no audit (too high-
    frequency for the audit log)."""
    s = await strategies_repo.get_by_id(strategy_id)
    if not s:
        return
    fields: dict[str, Any] = {}
    if realised_delta:
        fields["realised_pnl"] = float(s["realised_pnl"]) + realised_delta
    if unrealised is not None:
        fields["unrealised_pnl"] = float(unrealised)
    if current_capital is not None:
        fields["current_capital"] = float(current_capital)
        peak = float(s.get("peak_capital") or 0)
        if current_capital > peak:
            fields["peak_capital"] = float(current_capital)
        elif peak > 0:
            dd = (peak - current_capital) / peak * 100
            existing_dd = float(s.get("max_drawdown_pct") or 0)
            if dd > existing_dd:
                fields["max_drawdown_pct"] = round(dd, 4)
    if fields:
        await strategies_repo.patch(strategy_id, fields)
