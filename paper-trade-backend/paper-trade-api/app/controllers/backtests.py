"""/api/strategies/{id}/backtest + /api/backtests/* — BRD 4.2.5.

Run a historical backtest of a strategy. The body shape is small —
window + initial capital + slippage; everything else (rules,
universe, timeframe) is snapshotted from the strategy at queue time
so later edits don't retroactively rewrite history.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile
from app.exceptions import AppError, ValidationError
from app.repositories import backtests as backtests_repo
from app.repositories import users as users_data
from app.services import backtest_engine

router = APIRouter(prefix="/api", tags=["backtests"])


@router.post("/strategies/{strategy_id}/backtest")
async def queue_backtest(strategy_id: int,
                          payload: dict = Body(default={}),
                          uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Queue + immediately run a backtest synchronously. Body::

        {
          "start_date": "2026-04-01",
          "end_date":   "2026-05-12",
          "initial_capital": 100000,
          "slippage_pct": 0.05
        }
    """
    start_date = payload.get("start_date")
    end_date = payload.get("end_date")
    if not start_date or not end_date:
        raise ValidationError("start_date + end_date required (YYYY-MM-DD)")

    user_id = await users_data.ensure_user(uid)
    try:
        bid = await backtest_engine.queue_for_strategy(
            user_id=user_id, strategy_id=strategy_id,
            start_date=start_date, end_date=end_date,
            initial_capital=float(payload.get("initial_capital") or 100000),
            slippage_pct=float(payload.get("slippage_pct") or 0.05),
        )
    except ValueError as e:
        raise ValidationError(str(e))

    # Run synchronously — Phase 2 acceptable for short windows; async
    # worker queue lands once windows stretch past ~1 year.
    try:
        result = await backtest_engine.run(bid)
    except Exception as e:
        raise AppError(f"backtest failed: {e}", status_code=500)
    return {"success": True, "backtest_id": bid, "result": result}


@router.get("/strategies/{strategy_id}/backtests")
async def list_backtests(strategy_id: int, limit: int = 20,
                          _uid: str = Depends(require_profile)) -> dict[str, Any]:
    rows = await backtests_repo.list_for_strategy(strategy_id, limit=limit)
    return {"success": True, "backtests": rows, "count": len(rows)}


@router.get("/strategies/{strategy_id}/shadow-record")
async def strategy_shadow_record(strategy_id: int, days: int = 30,
                                  _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """The agent's REAL out-of-sample track record from its shadow book.

    Agentic strategies (news/momentum, LLM-judged) have no fixed rule-tree to
    replay over historical candles, so the candle backtest can't run on them.
    Instead we surface what the auto-trader already logged live: every signal
    the agent saw + whether it would have won. `canCandleBacktest` tells the UI
    which control to show — the candle-replay form (rule-set strategies) or this
    live track record (agentic)."""
    import json as _json
    from app.database import client as db
    from app.services import shadow

    row = await db.query_one(
        "SELECT type, rules_json FROM strategies WHERE id = :i", {"i": strategy_id})
    universe: list = []
    stype = ""
    if row:
        stype = (row.get("type") or "")
        rj = row.get("rules_json")
        try:
            rj = _json.loads(rj) if isinstance(rj, str) else (rj or {})
            universe = rj.get("universe") or []
        except (ValueError, TypeError):
            universe = []
    can_candle = bool(universe)

    record = await shadow.strategy_record(strategy_id, days=days)
    return {"success": True, "strategyType": stype,
            "canCandleBacktest": can_candle, "record": record}


@router.get("/backtests/{backtest_id}")
async def get_backtest(backtest_id: int,
                       _uid: str = Depends(require_profile)) -> dict[str, Any]:
    bt = await backtests_repo.get_by_id(backtest_id)
    if not bt:
        raise ValidationError(f"backtest {backtest_id} not found")
    return {"success": True, "backtest": bt}


@router.get("/backtests/{backtest_id}/trades")
async def get_backtest_trades(backtest_id: int, limit: int = 500,
                                _uid: str = Depends(require_profile)) -> dict[str, Any]:
    trades = await backtests_repo.list_trades(backtest_id, limit=limit)
    return {"success": True, "trades": trades, "count": len(trades)}
