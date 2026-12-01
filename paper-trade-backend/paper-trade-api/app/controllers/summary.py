"""/api/summary — dashboard's main aggregate read.

Returns corpus + goal + dailyPnL + equityCurve + completedTrades + stats +
todayTrades + cash in a single round-trip so the frontend doesn't fan out
8+ separate fetches.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_profile
from app.services import day_peak_lock
from app.services import paper_broker
from app.services import samco3
from app.services import stats as stats_mod
from app.services.user_context import using_uid
from app.repositories import corpus as corpus_data
from app.database import client as db
from app.repositories import positions as positions_data
from app.repositories import users as users_data

router = APIRouter(prefix="/api", tags=["summary"])

IST = ZoneInfo("Asia/Kolkata")


async def _daily_pnl(uid: str) -> list[dict[str, Any]]:
    """Per-day P&L + win-rate for the calendar/heatmap. Uses the CANONICAL
    pnl.closed_pnl_by_day so it aggregates EVERY closed book (paper_trades +
    spreads), not just paper_trades — otherwise days with profitable spreads
    showed red (found 2026-07-07). All money math flows through pnl.py."""
    from app.services import pnl as pnl_svc
    days = await pnl_svc.closed_pnl_by_day(uid)
    out = []
    for r in days:
        wins = int(r.get("wins") or 0)
        losses = int(r.get("losses") or 0)
        decided = wins + losses  # exclude break-even trades from the denominator
        win_rate = (wins / decided * 100.0) if decided else 0.0
        out.append({
            "date": r["date"],
            "pnl": float(r.get("pnl") or 0),
            "trades": int(r.get("trades") or 0),
            "wins": wins,
            "losses": losses,
            "winRate": round(win_rate, 1),
        })
    return out


async def _today_trades(user_id: int) -> list[dict[str, Any]]:
    today_ist = datetime.now(IST).date().isoformat()
    rows = await db.query(
        """SELECT symbol, side, qty, entry_price, exit_price, pnl,
                  exit_reason, exit_time
           FROM paper_trades
           WHERE user_id = :u AND DATE(exit_time) = :d
           ORDER BY exit_time""",
        {"u": user_id, "d": today_ist},
    )
    out = []
    for r in rows:
        et = r.get("exit_time")
        out.append({
            "symbol": r["symbol"], "side": r["side"], "qty": int(r["qty"]),
            "entry": float(r["entry_price"]), "exitPrice": float(r["exit_price"]),
            "pnl": float(r["pnl"]),
            "exitReason": r.get("exit_reason"),
            "exitTime": et.isoformat() if hasattr(et, "isoformat") else et,
        })
    return out


async def _equity_curve(user_id: int) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT curve_date, corpus FROM equity_curve_points
           WHERE user_id = :u ORDER BY curve_date""",
        {"u": user_id},
    )
    return [
        {
            "date": (r["curve_date"].isoformat()
                     if hasattr(r.get("curve_date"), "isoformat") else r.get("curve_date")),
            "corpus": float(r["corpus"]),
        }
        for r in rows
    ]


@router.get("/summary")
async def summary(uid: str = Depends(require_profile)) -> dict[str, Any]:
    user_id = await users_data.ensure_user(uid)
    with using_uid(uid):
        await corpus_data.ensure_rolled_to_today(uid)
        corpus = await corpus_data.get_corpus(uid) or {}
        goal = await corpus_data.get_goal_progress(uid)
        cash = await paper_broker.get_available_cash()
        day_peak = await day_peak_lock.get_state(uid)
    # `completedTrades` drives the dashboard's "Completed Trades" panel —
    # show TODAY's exits only (the History tab still pages through the
    # full archive via /api/trades/history).
    today_iso = datetime.now(IST).date().isoformat()
    full_history = await positions_data.get_history(uid, limit=200)
    completed_today = [t for t in full_history
                       if (t.get("exitTime") or "").startswith(today_iso)]
    stats = await stats_mod.get_stats(uid)
    daily = await _daily_pnl(uid)
    today = await _today_trades(user_id)
    equity = await _equity_curve(user_id)
    # Credit-spread book (2026-07-03) — the primary sleeve was invisible in
    # the dashboard (user saw "+₹7k today, no positions anywhere").
    spreads_open = await db.query(
        """SELECT id, underlying, type, expiry, lots, lot_size, credit, width,
                  max_loss, max_profit, current_value, unrealised, breakevens,
                  entry_time, spread_key
           FROM spread_positions WHERE user_id = :u AND status = 'OPEN'
           ORDER BY entry_time DESC""", {"u": user_id})
    spreads_closed_today = await db.query(
        """SELECT id, underlying, type, expiry, lots, credit, pnl, exit_reason,
                  entry_time, exit_time
           FROM spread_positions WHERE user_id = :u AND status = 'CLOSED'
             AND DATE(exit_time) = CURDATE()
           ORDER BY exit_time DESC""", {"u": user_id})
    from app.services import day_loss_lock, day_profit_lock
    with using_uid(uid):
        profit_lock = await day_profit_lock.get_state(uid)
        loss_lock = await day_loss_lock.get_state(uid)
    return {
        "success": True,
        "corpus": corpus,
        "goal": goal,
        "cash": cash,
        "stats": stats,
        "dailyPnL": daily,
        "todayTrades": today,
        "equityCurve": equity,
        "completedTrades": completed_today,
        "dayPeakLock": day_peak,
        "dayProfitLock": profit_lock,
        "dayLossLock": loss_lock,
        "spreads": {
            "open": [dict(s) for s in spreads_open],
            "closedToday": [dict(s) for s in spreads_closed_today],
        },
    }


@router.get("/spreads")
async def spreads(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Credit-spread book — open spreads + today's closed. Lighter than
    /api/summary for the positions panel's 3s poll."""
    user_id = await users_data.ensure_user(uid)
    open_rows = await db.query(
        """SELECT id, underlying, type, expiry, lots, lot_size, credit, width,
                  max_loss, max_profit, current_value, unrealised, breakevens,
                  entry_time, spread_key, legs_json
           FROM spread_positions WHERE user_id = :u AND status = 'OPEN'
           ORDER BY entry_time DESC""", {"u": user_id})
    closed_rows = await db.query(
        """SELECT id, underlying, type, expiry, lots, credit, pnl, exit_reason,
                  entry_time, exit_time, legs_json
           FROM spread_positions WHERE user_id = :u AND status = 'CLOSED'
             AND DATE(exit_time) = CURDATE()
           ORDER BY exit_time DESC""", {"u": user_id})
    # Resolve each spread's legs to readable strikes (e.g. "SELL 23800 PE /
    # BUY 23700 PE") so the UI shows exactly what was traded, not just the name.
    from app.live_sleeve.execute import spread_legs_readable

    def _enrich(r: Any) -> dict[str, Any]:
        d = dict(r)
        rl = spread_legs_readable(d.pop("legs_json", None))
        d["legs"] = rl["legs"]
        d["legsText"] = rl["legsText"]
        return d

    return {"success": True,
            "open": [_enrich(r) for r in open_rows],
            "closedToday": [_enrich(r) for r in closed_rows]}


@router.get("/ninety")
async def ninety(days: int = 20,
                 uid: str = Depends(require_profile)) -> dict[str, Any]:
    """The 90% scoreboard — rolling green-day rate per sleeve (momentum /
    commodity / spreads / combined) vs the goal, today-so-far, and the
    day-profit-lock state. THE number this project is chasing."""
    from app.services import ninety as ninety_svc
    from app.services import shadow as shadow_svc
    with using_uid(uid):
        board = await ninety_svc.scoreboard(uid, days=max(5, min(60, days)))
        gates = await shadow_svc.gate_report(30)
    return {"success": True, **board, "gateReport": gates}


@router.get("/model/report")
async def model_report(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Offline feature-importance — win-rate + expectancy by decision-time
    feature, ranked by edge vs the base rate. The dependency-free 'which setups
    predict wins' model, and the training-export foundation (2026-07-13)."""
    from app.services import model_pipeline
    with using_uid(uid):
        return {"success": True, **(await model_pipeline.feature_report(uid))}


@router.get("/model/dataset")
async def model_dataset(limit: int = 2000,
                        uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Labeled training samples (features + win + pnl) for offline model training."""
    from app.services import model_pipeline
    with using_uid(uid):
        rows = await model_pipeline.build_dataset(uid, limit=max(1, min(5000, limit)))
    return {"success": True, "count": len(rows), "samples": rows}


@router.get("/execution-quality")
async def execution_quality(days: int = 30,
                            uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Slippage / fill-rate / rejection analytics on the live order book —
    the paper→live execution reality gap (2026-07-13)."""
    from app.services import execution_quality as eq
    _d = max(1, min(120, days))
    with using_uid(uid):
        base = await eq.stats(uid, days=_d)
        # Stop-vs-fill (2026-07-30) — the measure that actually has data. The
        # order-level slippage above needs fill_price, which no live_order has
        # carried; this reads the stop we decided on against the fill we got.
        base["stopSlippage"] = await eq.stop_slippage(uid, days=_d)
    return {"success": True, **base}


@router.get("/risk")
async def risk(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Portfolio-level risk — net Greeks (delta/vega/theta), concentration,
    directional tilt, premium-at-risk, live drawdown. Surfaces book-level
    exposure that lot/mandate sizing is blind to (2026-07-13)."""
    from app.services import portfolio_risk
    with using_uid(uid):
        return {"success": True, **(await portfolio_risk.compute(uid))}


_INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"]


@router.get("/dashboard/indices")
async def dashboard_indices(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Live index prices for the dashboard widget (BRD 4.1). Returns
    one row per major index with LTP + day change %. Missing rows are
    silently dropped (e.g. weekend / pre-market when Samco returns no
    quote)."""
    with using_uid(uid):
        try:
            rows = await samco3.multi_quote(_INDEX_SYMBOLS)
        except Exception:
            rows = []
    return {
        "success": True,
        "indices": [
            {"symbol": r["symbol"], "ltp": r["ltp"],
             "change": r["change"], "changePct": r["changePct"]}
            for r in rows if r.get("ltp")
        ],
    }
