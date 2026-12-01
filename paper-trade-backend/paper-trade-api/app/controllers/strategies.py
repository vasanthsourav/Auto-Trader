"""/api/strategies + /api/allocation + /api/audit — BRD sections 4.2, 4.2.3, 5.

Read-only listings + targeted lifecycle mutations. Each mutation passes
through the corresponding service so business rules (validation,
audit-log emission, allocation invariants) stay centralised.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile, require_uid
from app.exceptions import ValidationError
from app.repositories import audit as audit_repo
from app.repositories import strategies as strategies_repo
from app.repositories import users as users_data
from app.services import allocation as alloc_svc
from app.services import strategies as strat_svc

router = APIRouter(prefix="/api", tags=["strategies"])


# ── Strategies ────────────────────────────────────────────────────────


@router.get("/strategies")
async def list_strategies(uid: str = Depends(require_profile),
                          status: str | None = None) -> dict[str, Any]:
    """List all strategies for the current user. Optional ?status= filter."""
    rows = await strat_svc.list_for(uid, status=status)
    return {"success": True, "strategies": rows, "count": len(rows)}


# IMPORTANT: declare /strategies/templates BEFORE /strategies/{id:int}
# otherwise FastAPI tries to coerce "templates" to int and 422s.
@router.get("/strategies/templates")
async def list_templates(_uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Catalogue of built-in strategy templates (BRD 4.2.1 Path A).
    The UI iterates this to render a "create from template" wizard."""
    from app.services import strategy_templates
    return {"success": True, "templates": strategy_templates.list_templates()}


@router.get("/strategies/scorecard")
async def strategies_scorecard(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Consolidated edge scorecard — every strategy ranked by proven status +
    win rate, with the shadow proven-bar shown. Declared BEFORE /{id:int} so
    'scorecard' isn't coerced to int (same trap as /templates)."""
    from app.services import strategy_stats
    return {"success": True, **(await strategy_stats.scorecard(uid))}


@router.get("/strategies/{strategy_id}")
async def get_strategy(strategy_id: int,
                       _uid: str = Depends(require_profile)) -> dict[str, Any]:
    s = await strat_svc.get(strategy_id)
    if not s:
        raise ValidationError(f"strategy {strategy_id} not found")
    return {"success": True, "strategy": s}


# ── Strategy detail page surfaces (BRD 4.2.2) ─────────────────────────


@router.get("/strategies/{strategy_id}/stats")
async def strategy_stats(strategy_id: int,
                          _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Stats row for the detail page — total P&L, win-rate, max DD, CAGR,
    trade count, decision counts."""
    from app.services import strategy_stats
    s = await strat_svc.get(strategy_id)
    if not s:
        raise ValidationError(f"strategy {strategy_id} not found")
    return {"success": True, "stats": await strategy_stats.compute(strategy_id)}


@router.get("/strategies/{strategy_id}/equity-curve")
async def strategy_equity_curve(strategy_id: int,
                                 _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Daily P&L + cumulative-equity series for the strategy detail
    chart (BRD 4.2.2). Empty ``points`` if no closed trades yet."""
    from app.services import strategy_stats
    s = await strat_svc.get(strategy_id)
    if not s:
        raise ValidationError(f"strategy {strategy_id} not found")
    return {"success": True, **(await strategy_stats.equity_curve(strategy_id))}


@router.get("/strategies/{strategy_id}/trades")
async def strategy_trade_log(strategy_id: int,
                              limit: int = 100,
                              _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Closed-trade table for the detail page."""
    from app.services import strategy_stats
    rows = await strategy_stats.trade_log(strategy_id, limit=limit)
    return {"success": True, "trades": rows, "count": len(rows)}


@router.get("/strategies/{strategy_id}/positions")
async def strategy_positions(strategy_id: int,
                              _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Open positions for the "Simulated order book" panel."""
    from app.services import strategy_stats
    rows = await strategy_stats.open_positions(strategy_id)
    return {"success": True, "positions": rows, "count": len(rows)}


# ── Comments thread ──────────────────────────────────────────────────


@router.get("/strategies/{strategy_id}/comments")
async def list_comments(strategy_id: int,
                         _uid: str = Depends(require_profile)) -> dict[str, Any]:
    from app.repositories import strategy_comments as comments_repo
    rows = await comments_repo.list_for_strategy(strategy_id)
    return {"success": True, "comments": rows, "count": len(rows)}


@router.post("/strategies/{strategy_id}/comments")
async def post_comment(strategy_id: int,
                        payload: dict = Body(...),
                        uid: str = Depends(require_profile)) -> dict[str, Any]:
    from app.repositories import strategy_comments as comments_repo
    body = (payload.get("body") or "").strip()
    if not body:
        raise ValidationError("comment.body required")
    user_id = await users_data.ensure_user(uid)
    cid = await comments_repo.create(
        strategy_id=strategy_id, user_id=user_id,
        body=body, tag=payload.get("tag") or "note",
    )
    await audit_repo.write(
        action="strategy.comment.added", user_id=user_id,
        target_type="strategy", target_id=strategy_id,
        details={"comment_id": cid, "tag": payload.get("tag") or "note"},
    )
    return {"success": True, "comment": await comments_repo.get(cid)}


@router.patch("/strategies/{strategy_id}/comments/{comment_id}")
async def update_comment(strategy_id: int, comment_id: int,
                          payload: dict = Body(...),
                          uid: str = Depends(require_profile)) -> dict[str, Any]:
    from app.repositories import strategy_comments as comments_repo
    body = payload.get("body")
    tag = payload.get("tag")
    if body is None and tag is None:
        raise ValidationError("body or tag required")
    await comments_repo.update_body(comment_id,
                                       body=(body or "").strip() if body is not None else None,
                                       tag=tag)
    user_id = await users_data.ensure_user(uid)
    await audit_repo.write(
        action="strategy.comment.edited", user_id=user_id,
        target_type="strategy", target_id=strategy_id,
        details={"comment_id": comment_id},
    )
    return {"success": True, "comment": await comments_repo.get(comment_id)}


@router.delete("/strategies/{strategy_id}/comments/{comment_id}")
async def delete_comment(strategy_id: int, comment_id: int,
                          uid: str = Depends(require_profile)) -> dict[str, Any]:
    from app.repositories import strategy_comments as comments_repo
    await comments_repo.soft_delete(comment_id)
    user_id = await users_data.ensure_user(uid)
    await audit_repo.write(
        action="strategy.comment.deleted", user_id=user_id,
        target_type="strategy", target_id=strategy_id,
        details={"comment_id": comment_id},
    )
    return {"success": True}


@router.get("/strategies/{strategy_id}/signals")
async def strategy_signal_log(strategy_id: int,
                              limit: int = 100,
                              decision: str | None = None,
                              _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Per-strategy decision log — every signal the strategy considered.
    Powers the BRD's "skip reasons grouped by RMS rule" view (4.2.2).

    ``decision`` optionally filters to a specific bucket (``executed`` /
    ``skipped`` / ``pending``). Without it, returns the most recent
    signals regardless of decision — used to find a needle-in-haystack
    executed signal when most are skipped.
    """
    rows = await strategies_repo.recent_signal_decisions(
        strategy_id, limit, decision=decision,
    )
    return {"success": True, "signals": rows, "count": len(rows)}


@router.post("/strategies")
async def create_strategy(payload: dict = Body(...),
                          uid: str = Depends(require_profile)) -> dict[str, Any]:
    if not (payload.get("name") or "").strip():
        raise ValidationError("strategy.name required")
    # Strategy Studio safety default (2026-07-03): user-authored strategies
    # start in SHADOW — evaluated live, outcomes recorded, zero capital —
    # until promote() verifies the record. startShadow:false is honoured
    # only for internal/seed callers.
    if payload.get("startShadow", True):
        payload = {**payload, "status": "shadow"}
    s = await strat_svc.create(uid, payload)
    return {"success": True, "strategy": s}


@router.patch("/strategies/{strategy_id}")
async def update_strategy(strategy_id: int, payload: dict = Body(...),
                          uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Edit a strategy. Logic edits (rules / risk overrides) demote an
    active strategy to shadow — edited logic must re-prove itself."""
    try:
        s = await strat_svc.update(uid, strategy_id, payload)
    except ValueError as e:
        raise ValidationError(str(e))
    return {"success": True, "strategy": s}


@router.post("/strategies/{strategy_id}/promote")
async def promote_strategy(strategy_id: int,
                           uid: str = Depends(require_profile)) -> dict[str, Any]:
    """shadow → active, only when the shadow record proves the edge."""
    try:
        r = await strat_svc.promote(uid, strategy_id)
    except ValueError as e:
        raise ValidationError(str(e))
    return {"success": True, **r}


@router.post("/strategies/from-template")
async def create_from_template(payload: dict = Body(...),
                                uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Instantiate a new strategy from a template.

    Body:
      {
        "template_id": "template:ma_crossover",
        "name": "NIFTY 9/21 EMA Cross",
        "params": { "fast_period": 9, "slow_period": 21, ... },
        "allocation_mode": "percent", "allocation_value": 25.0,
        "segment": "FNO"
      }
    """
    from app.services import strategy_templates
    template_id = payload.get("template_id")
    if not template_id:
        raise ValidationError("template_id required")
    tpl = strategy_templates.get_template(template_id)
    if not tpl:
        raise ValidationError(f"unknown template: {template_id}")
    name = (payload.get("name") or tpl["name"]).strip()
    try:
        rules = strategy_templates.materialise(template_id,
                                                  payload.get("params") or {})
    except ValueError as e:
        raise ValidationError(str(e))
    s = await strat_svc.create(uid, {
        "name": name,
        "description": payload.get("description") or tpl["description"],
        "type": template_id,
        "segment": payload.get("segment") or "FNO",
        "allocation_mode": payload.get("allocation_mode") or "percent",
        "allocation_value": float(payload.get("allocation_value") or 0),
        "rules": rules,
        "rms_overrides": payload.get("rms_overrides") or {},
    })
    return {"success": True, "strategy": s}


@router.post("/strategies/from-language")
async def create_from_language(payload: dict = Body(...),
                               uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Create a strategy from PLAIN ENGLISH, e.g. "Buy NIFTY CE when RSI drops
    below 30, 20% target, 10% stop". The LLM maps the request onto the closest
    template and fills its params; we materialise the executable rules and
    create the strategy (shadow-first, like any other). Body: {"prompt": "..."}"""
    import json as _json
    from app.services import strategy_templates, llm

    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        raise ValidationError("prompt required")

    catalog = [{"template_id": t["id"], "name": t["name"],
                "description": t.get("description", ""),
                "params": t.get("params_schema") or t.get("defaults") or {}}
               for t in strategy_templates.list_templates()]

    llm_prompt = (
        "You turn a trader's plain-English strategy into ONE of the available TEMPLATES, "
        "filling that template's params. Return STRICT JSON: "
        "{\"template_id\":\"...\",\"name\":\"<=6 words\",\"segment\":\"FNO\"|\"EQ\","
        "\"params\":{...}}. Pick the closest template. Map RSI/MA thresholds, SL % and "
        "target %, side (CE=bullish/PE=bearish), symbols (universe) and timeframe into the "
        "template's params. Use the template defaults for anything the trader didn't specify. "
        "Only use param keys the template defines.\n\n"
        f"TEMPLATES:\n{_json.dumps(catalog)}\n\nTRADER: \"{prompt}\"\n\nJSON:")

    try:
        out = await llm.llm_json(llm_prompt, timeout_s=15)
    except Exception:  # noqa: BLE001
        out = None
    if not isinstance(out, dict) or not out.get("template_id"):
        raise ValidationError(
            "Couldn't turn that into a strategy — try e.g. "
            "\"Buy NIFTY CE when RSI below 30, 20% target, 10% stop\".")

    tid = out["template_id"]
    tpl = strategy_templates.get_template(tid)
    if not tpl:
        raise ValidationError(f"unknown template: {tid}")
    try:
        rules = strategy_templates.materialise(tid, out.get("params") or {})
    except ValueError as e:
        raise ValidationError(str(e))

    s = await strat_svc.create(uid, {
        "name": (out.get("name") or tpl["name"]).strip()[:60],
        "description": f'From: "{prompt[:140]}"',
        "type": tid,
        "segment": out.get("segment") or "FNO",
        "allocation_mode": "percent",
        "allocation_value": 0.0,
        "rules": rules,
        "rms_overrides": {},
    })
    return {"success": True, "strategy": s,
            "interpreted": {"template": tpl["name"], "params": out.get("params") or {}}}


@router.post("/strategies/from-chat")
async def create_from_chat(payload: dict = Body(...),
                            uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Adopt a strategy authored in the samco-chat UI.

    The chat stores rules as a freeform DSL (entry/exit `when` expressions)
    rather than ITB's structured condition tree, so we don't try to
    re-execute them here — we persist the chat rule verbatim under
    `rules.chat` and tag the strategy `type='chat'`. The Paper-Trade UI
    then lists / backtests the row like any other strategy. Execution by
    the auto-trader is gated on a separate translator landing.

    Idempotent on (user_id, name) via ``strat_svc.create``; re-saving the
    same name returns the existing row instead of inserting a duplicate.

    Body::

        {
          "name": "Golden Cross 50/200",
          "description": "...",
          "chat_strategy_id": "golden-cross-50-200",  // optional
          "chat_version": 2,                           // optional
          "rule": { ...StrategyRule from chat... }
        }
    """
    name = (payload.get("name") or "").strip()
    rule = payload.get("rule") or {}
    if not name:
        raise ValidationError("name required")
    if not isinstance(rule, dict) or not rule:
        raise ValidationError("rule (StrategyRule) required")

    # Best-effort segment inference: chat strategies are equity-cash by
    # default; flagged FNO only when a symbol carries an option-series
    # suffix (digit-heavy, e.g. NIFTY14MAY26...PE). The chat side rarely
    # authors option-leg-level rules so this is just a UI badge — ITB's
    # executor can override later.
    segment = "EQ"
    import re as _re
    _opt_suffix = _re.compile(r"\d{1,2}[A-Z]{3}\d{2}.*(CE|PE|FUT)$")
    syms = ((rule.get("universe") or {}).get("symbols") or [])
    if any(_opt_suffix.search(s.get("symbol", ""))
            for s in syms if isinstance(s, dict)):
        segment = "FNO"

    sizing = (rule.get("sizing") or {})
    alloc_value = float(sizing.get("capital_pct") or sizing.get("risk_pct") or 0)

    description = (payload.get("description") or rule.get("description") or "").strip()

    # Two write paths:
    #   • caller supplies `itb_overlay` → the executable shape ITB's backtest
    #     engine needs (universe as flat string list, structured entry/exit
    #     trees, timeframe string). Used by the chat backtest runner.
    #   • no overlay → fall back to the in-process Python translator so
    #     the strategy is forward-test-ready immediately after save.
    overlay = payload.get("itb_overlay") or {}
    if not (overlay.get("entry") or overlay.get("exit")):
        from app.services import chat_dsl
        derived = chat_dsl.translate_chat_rule(rule)
        if derived:
            overlay = {**derived, **overlay}
    chat_universe = rule.get("universe")
    chat_symbols_list = (
        chat_universe.get("symbols")
        if isinstance(chat_universe, dict)
        else (chat_universe if isinstance(chat_universe, list) else [])
    )
    flat_universe = (
        overlay.get("universe")
        or [s.get("symbol") for s in (chat_symbols_list or [])
            if isinstance(s, dict) and s.get("symbol")]
    )
    timeframe = (
        overlay.get("timeframe")
        or (chat_universe.get("timeframe") if isinstance(chat_universe, dict) else None)
        or "5m"
    )
    persisted_rules: dict[str, Any] = {
        "source": "samco-chat",
        "chat_strategy_id": payload.get("chat_strategy_id"),
        "chat_version": payload.get("chat_version"),
        # ── Executable shape (read by ITB backtest engine) ──
        "universe": flat_universe,
        "timeframe": timeframe,
        "entry": overlay.get("entry") or {},
        "exit": overlay.get("exit") or {},
        # ── Chat-shape kept for forensics / future re-translation ──
        "chat_universe": chat_universe,
        "window": rule.get("window"),
        "entries": rule.get("entries"),
        "exits": rule.get("exits"),
        "filters": rule.get("filters"),
        "sizing": sizing,
        "execution": rule.get("execution"),
        "costs": rule.get("costs"),
        "initial_capital": rule.get("initial_capital"),
        "chat_rule": rule,
    }

    try:
        s = await strat_svc.create(uid, {
            "name": name,
            "description": description,
            "type": "chat",
            "segment": segment,
            "allocation_mode": "percent",
            "allocation_value": alloc_value,
            "rules": persisted_rules,
            "rms_overrides": {},
        })
    except ValueError as e:
        raise ValidationError(str(e))

    return {"success": True, "strategy": s}


@router.post("/strategies/{strategy_id}/tick")
async def tick_strategy(strategy_id: int,
                         payload: dict = Body(default={}),
                         uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Run one forward-test tick of any strategy immediately. Routes by
    type — ``chat`` → chat_executor (equity), ``template:*`` →
    template_executor (FNO options entry pipeline), ``agentic`` → the
    auto-trader's per-user tick. Same evaluators the 5-min cron uses.

    Body (chat strategies only)::

        { "universe_preset": "nifty50" }    // expand to curated list
        { "universe": ["RELIANCE","TCS"] }   // explicit override list
    """
    from app.services import chat_executor, template_executor, auto_trader
    s = await strategies_repo.get_by_id(strategy_id)
    if not s:
        raise ValidationError(f"strategy {strategy_id} not found")
    if s.get("status") != "active":
        raise ValidationError(
            f"strategy is {s.get('status')!r} — resume it before ticking",
        )

    stype = (s.get("type") or "").lower()

    if stype == "chat":
        # Resolve universe override: explicit list wins over preset name.
        override = None
        explicit = payload.get("universe")
        preset = payload.get("universe_preset")
        if isinstance(explicit, list) and explicit:
            override = [str(x).strip().upper() for x in explicit if str(x).strip()]
        elif preset:
            override = chat_executor.expand_universe(preset)
            if override is None:
                raise ValidationError(
                    f"unknown universe_preset {preset!r}; "
                    f"available: {list(chat_executor.UNIVERSE_PRESETS.keys())}",
                )
        result = await chat_executor.evaluate_chat_strategy(
            uid, s, override_universe=override,
        )
        return {
            "success": True,
            "universe_used": override or s.get("rules", {}).get("universe"),
            **result,
        }

    if stype.startswith("template:"):
        result = await template_executor.evaluate_strategy(uid, s)
        # template_executor returns its own shape; normalise so the
        # client's TickResult type still parses.
        fired = result.get("fired") or []
        return {
            "success": True,
            "strategy_id": s["id"],
            "name": s.get("name"),
            "evaluated": result.get("evaluated", 0),
            "entered": [f"{c.get('symbol','?')} ×{c.get('qty','?')}" for c in fired],
            "exited": [],
            "skipped": result.get("skipped") or [],
            "universe_used": s.get("rules", {}).get("universe"),
        }

    if stype == "agentic":
        # The agentic auto-trader runs the whole user loop — phantom
        # checks + order placement against Samco can take 5-20s on a
        # busy tick. Time-box it so a slow Samco call never wedges the
        # dashboard (which awaits this response then refreshes 6 more
        # endpoints). If the tick exceeds the budget, return a
        # "still running" result and let the next cron pick up the
        # work — auto-trader is idempotent (held_option_syms +
        # daily-cap + max-per-underlying guards prevent dupes).
        import asyncio as _asyncio
        from app.services import signals as signals_mod
        import time as _time

        # Snapshot signal count BEFORE awaiting auto_tick so we can
        # report a real "evaluated N" even when the tick times out.
        try:
            pre_payload = await signals_mod.get_signals(uid)
            pre_sigs = pre_payload.get("signals") or []
        except Exception:
            pre_sigs = []
        strategy_seg = (s.get("segment") or "").upper()
        scoped = [
            sig for sig in pre_sigs
            if (sig.get("segment") or "FNO").upper() == strategy_seg
        ]

        t0 = _time.time()
        TICK_BUDGET_S = 8.0
        timed_out = False
        result: dict[str, Any] = {}
        try:
            result = await _asyncio.wait_for(
                auto_trader.auto_tick(uid), timeout=TICK_BUDGET_S,
            )
        except _asyncio.TimeoutError:
            timed_out = True
        elapsed_ms = int((_time.time() - t0) * 1000)

        per_strategy = (result or {}).get("perStrategy") or []
        own = next((p for p in per_strategy if p.get("strategyId") == s["id"]), None)

        entered: list[str] = []
        skipped: list[dict[str, Any]] = []
        if timed_out:
            skipped.append({
                "symbol": "—",
                "reason": f"tick exceeded {int(TICK_BUDGET_S)}s budget; the scheduled auto-trader will continue in the background",
            })
        elif own and own.get("placed"):
            r = own.get("result") or {}
            sym = (r.get("position") or {}).get("symbol") or "—"
            qty = (r.get("position") or {}).get("qty") or "—"
            entered.append(f"{sym} ×{qty}")
        elif own:
            reason = own.get("reason") or own.get("rejected") or "no fire this tick"
            skipped.append({"symbol": "—", "reason": reason})
        else:
            skipped.append({
                "symbol": "—",
                "reason": "agentic tick completed; no per-strategy result returned",
            })

        return {
            "success": True,
            "strategy_id": s["id"],
            "name": s.get("name"),
            "evaluated": len(scoped),
            "entered": entered,
            "exited": [],
            "skipped": skipped,
            "segment": strategy_seg,
            "elapsedMs": elapsed_ms,
            "timedOut": timed_out,
        }

    raise ValidationError(
        f"strategy {strategy_id} has unknown type {s.get('type')!r}; "
        f"can't tick",
    )


@router.delete("/strategies/{strategy_id}")
async def delete_strategy(strategy_id: int,
                           _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Soft-delete a strategy. The row is preserved (so backtests +
    audit trail keep resolving) but it disappears from the default
    listing and the forward-test executor skips it on every tick."""
    s = await strategies_repo.get_by_id(strategy_id)
    if not s:
        raise ValidationError(f"strategy {strategy_id} not found")
    if s.get("status") == "deleted":
        return {"success": True, "strategy": s, "already_deleted": True}
    deleted = await strat_svc.delete(strategy_id)
    return {"success": True, "strategy": deleted}


@router.post("/strategies/{strategy_id}/pause")
async def pause_strategy(strategy_id: int,
                          payload: dict = Body(default={}),
                          _uid: str = Depends(require_profile)) -> dict[str, Any]:
    s = await strat_svc.pause(strategy_id, reason=payload.get("reason"))
    return {"success": True, "strategy": s}


@router.post("/strategies/{strategy_id}/resume")
async def resume_strategy(strategy_id: int,
                           _uid: str = Depends(require_profile)) -> dict[str, Any]:
    s = await strat_svc.resume(strategy_id)
    return {"success": True, "strategy": s}


@router.post("/strategies/{strategy_id}/stop")
async def stop_strategy(strategy_id: int,
                         payload: dict = Body(default={}),
                         _uid: str = Depends(require_profile)) -> dict[str, Any]:
    s = await strat_svc.stop(strategy_id, reason=payload.get("reason"))
    return {"success": True, "strategy": s}


@router.get("/strategies/{strategy_id}/pending-signals")
async def strategy_pending_signals(strategy_id: int,
                                    min_conviction: float = 70.0,
                                    lookback_minutes: int = 30,
                                    limit: int = 20,
                                    _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """BRD 4.2.4 — "setup detected but not entered" feed. Surfaces
    high-conviction signals where the entry pipeline skipped or rejected
    them so the user can see why their strategy isn't firing."""
    rows = await strategies_repo.recent_pending_signals(
        strategy_id, min_conviction=min_conviction,
        lookback_minutes=lookback_minutes, limit=limit,
    )
    return {"success": True, "pending": rows, "count": len(rows)}


@router.get("/strategies/{strategy_id}/allocation")
async def strategy_allocation(strategy_id: int,
                                uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Per-strategy allocation envelope + used + remaining.

    The strategy detail page calls this to render the Allocation panel.
    Also includes the portfolio-level totals so the editor can validate
    a new allocation against ``investable`` + ``free_cash``."""
    snap = await alloc_svc.snapshot(uid)
    s_info = next((s for s in snap["strategies"] if s["id"] == strategy_id),
                   None)
    if not s_info:
        raise ValidationError(
            f"strategy {strategy_id} not found in allocation snapshot — "
            f"it may be stopped / killed (only active + paused appear)")
    return {
        "success": True,
        "strategy": s_info,
        "portfolio": {
            "total_capital": snap["total_capital"],
            "reserve_pct": snap["reserve_pct"],
            "reserve_rupee": snap["reserve_rupee"],
            "investable": snap["investable"],
            "allocated_rupee": snap["allocated_rupee"],
            "free_cash": snap["free_cash"],
        },
    }


@router.post("/strategies/{strategy_id}/reset-stats")
async def reset_strategy_stats(strategy_id: int,
                                payload: dict = Body(default={}),
                                _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Forward-testing reset (BRD 4.2.4) — zero P&L + drawdown counters
    while preserving the trade log and open positions."""
    s = await strat_svc.reset_stats(strategy_id, reason=payload.get("reason"))
    return {"success": True, "strategy": s}


@router.post("/strategies/{strategy_id}/kill")
async def kill_strategy(strategy_id: int,
                         payload: dict = Body(default={}),
                         _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Hard stop — sets status=killed. Squaring off positions is the
    caller's responsibility (use POST /api/positions/square-off-all
    immediately before/after for the BRD's kill-switch semantics)."""
    s = await strat_svc.kill(strategy_id, reason=payload.get("reason"))
    return {"success": True, "strategy": s}


# ── Allocation (BRD 4.2.3) ────────────────────────────────────────────


@router.get("/allocation")
async def get_allocation(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **await alloc_svc.snapshot(uid)}


@router.post("/allocation/{strategy_id}")
async def reallocate_strategy(strategy_id: int,
                               payload: dict = Body(...),
                               uid: str = Depends(require_profile)) -> dict[str, Any]:
    mode = payload.get("mode")
    value = payload.get("value")
    if mode not in ("fixed_rupee", "percent", "equal_weight"):
        raise ValidationError("mode must be fixed_rupee|percent|equal_weight")
    if value is None:
        raise ValidationError("value required")
    try:
        snap = await alloc_svc.reallocate(uid, strategy_id, mode=mode,
                                            value=float(value),
                                            reason=payload.get("reason"))
    except ValueError as e:
        raise ValidationError(str(e))
    return {"success": True, **snap}


@router.post("/allocation/{strategy_id}/total-budget")
async def set_total_budget(strategy_id: int,
                            payload: dict = Body(...),
                            uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Set / clear the per-strategy total deployment cap (₹).

    Payload: ``{"total_budget": float | null}``. NULL clears the cap
    so only the per-trade limit + buying-power gate apply. Independent
    of allocation_mode — works for fixed_rupee + percent alike.
    Audited.
    """
    val = payload.get("total_budget")
    if val is not None:
        try:
            val = float(val)
        except (TypeError, ValueError):
            raise ValidationError("total_budget must be numeric or null")
        if val <= 0:
            raise ValidationError("total_budget must be > 0 (or null to clear)")
    try:
        snap = await alloc_svc.set_total_budget(
            uid, strategy_id, total_budget=val,
            reason=payload.get("reason"),
        )
    except ValueError as e:
        raise ValidationError(str(e))
    return {"success": True, **snap}


@router.post("/allocation/reserve")
async def set_reserve(payload: dict = Body(...),
                       uid: str = Depends(require_profile)) -> dict[str, Any]:
    pct = payload.get("pct")
    if pct is None:
        raise ValidationError("pct required")
    try:
        snap = await alloc_svc.set_reserve_buffer(uid, float(pct),
                                                    reason=payload.get("reason"))
    except ValueError as e:
        raise ValidationError(str(e))
    return {"success": True, **snap}


# ── Audit log (BRD 5) ─────────────────────────────────────────────────


@router.get("/audit")
async def query_audit(uid: str = Depends(require_uid),
                      action: str | None = None,
                      target_type: str | None = None,
                      target_id: int | None = None,
                      limit: int = 200) -> dict[str, Any]:
    """Filtered query into the durable audit log. Used by the BRD's
    strategy-detail allocation-change history (4.2.3) and the system-
    wide "what changed?" view."""
    user_id = await users_data.ensure_user(uid)
    rows = await audit_repo.query(
        user_id=user_id, action=action,
        target_type=target_type, target_id=target_id, limit=limit,
    )
    return {"success": True, "events": rows, "count": len(rows)}
