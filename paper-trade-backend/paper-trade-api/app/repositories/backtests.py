"""Backtests data access — BRD 4.2.5.

One row per historical-data run of a strategy. Children in
``backtest_trades`` capture each simulated trade. Engine math is in
``app/services/backtest_engine.py``; this layer is pure SQL.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.database import client as db


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "user_id": int(r["user_id"]),
        "strategy_id": int(r["strategy_id"]),
        "strategy_name": r["strategy_name"],
        "strategy_type": r["strategy_type"],
        "rules": json.loads(r["rules_json"]) if r.get("rules_json") else {},
        "start_date": r["start_date"].isoformat() if hasattr(r["start_date"], "isoformat") else r["start_date"],
        "end_date": r["end_date"].isoformat() if hasattr(r["end_date"], "isoformat") else r["end_date"],
        "timeframe": r["timeframe"],
        "initial_capital": float(r["initial_capital"]),
        "slippage_pct": float(r["slippage_pct"]),
        "total_pnl": float(r["total_pnl"]) if r.get("total_pnl") is not None else None,
        "total_pnl_pct": float(r["total_pnl_pct"]) if r.get("total_pnl_pct") is not None else None,
        "cagr_pct": float(r["cagr_pct"]) if r.get("cagr_pct") is not None else None,
        "sharpe": float(r["sharpe"]) if r.get("sharpe") is not None else None,
        "max_drawdown_pct": float(r["max_drawdown_pct"]) if r.get("max_drawdown_pct") is not None else None,
        "win_rate_pct": float(r["win_rate_pct"]) if r.get("win_rate_pct") is not None else None,
        "trade_count": int(r.get("trade_count") or 0),
        "status": r["status"],
        "error_message": r.get("error_message"),
        "started_at": r.get("started_at"),
        "finished_at": r.get("finished_at"),
        "equity_curve": json.loads(r["equity_curve_json"]) if r.get("equity_curve_json") else [],
        "meta": json.loads(r["meta_json"]) if r.get("meta_json") else {},
        "created_at": r["created_at"],
    }


async def create(*, user_id: int, strategy_id: int,
                 strategy_name: str, strategy_type: str,
                 rules: dict[str, Any],
                 start_date: str, end_date: str,
                 timeframe: str = "5m",
                 initial_capital: float = 100000.0,
                 slippage_pct: float = 0.05) -> int:
    return await db.insert(
        """INSERT INTO backtests
             (user_id, strategy_id, strategy_name, strategy_type, rules_json,
              start_date, end_date, timeframe,
              initial_capital, slippage_pct, status, created_at)
           VALUES (:u, :sid, :sn, :st, :r, :sd, :ed, :tf, :ic, :sp,
                   'queued', :now)""",
        {
            "u": user_id, "sid": strategy_id,
            "sn": strategy_name[:191], "st": strategy_type[:64],
            "r": json.dumps(rules or {}),
            "sd": start_date, "ed": end_date, "tf": timeframe,
            "ic": float(initial_capital), "sp": float(slippage_pct),
            "now": _now(),
        },
    )


async def mark_running(backtest_id: int) -> None:
    await db.execute(
        """UPDATE backtests SET status='running', started_at=:now
            WHERE id=:id""",
        {"id": int(backtest_id), "now": _now()},
    )


async def mark_done(backtest_id: int, stats: dict[str, Any],
                     equity_curve: list[dict[str, Any]],
                     meta: dict[str, Any] | None = None) -> None:
    await db.execute(
        """UPDATE backtests SET
             status='done', finished_at=:now,
             total_pnl=:p, total_pnl_pct=:pp, cagr_pct=:c, sharpe=:sh,
             max_drawdown_pct=:dd, win_rate_pct=:wr, trade_count=:tc,
             equity_curve_json=:ec, meta_json=:mj
           WHERE id=:id""",
        {
            "id": int(backtest_id),
            "p": stats.get("total_pnl"), "pp": stats.get("total_pnl_pct"),
            "c": stats.get("cagr_pct"), "sh": stats.get("sharpe"),
            "dd": stats.get("max_drawdown_pct"),
            "wr": stats.get("win_rate_pct"),
            "tc": int(stats.get("trade_count") or 0),
            "ec": json.dumps(equity_curve or []),
            "mj": json.dumps(meta or {}),
            "now": _now(),
        },
    )


async def mark_failed(backtest_id: int, error: str) -> None:
    await db.execute(
        """UPDATE backtests SET status='failed', error_message=:e,
             finished_at=:now WHERE id=:id""",
        {"id": int(backtest_id), "e": error[:1024], "now": _now()},
    )


async def get_by_id(backtest_id: int) -> dict[str, Any] | None:
    rows = await db.query("SELECT * FROM backtests WHERE id = :id",
                            {"id": int(backtest_id)})
    return _row(rows[0]) if rows else None


async def list_for_strategy(strategy_id: int,
                              limit: int = 50) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT * FROM backtests WHERE strategy_id = :sid
            ORDER BY created_at DESC LIMIT :lim""",
        {"sid": int(strategy_id), "lim": int(limit)},
    )
    return [_row(r) for r in rows]


# ── Backtest trades ───────────────────────────────────────────────────


async def insert_trade(*, backtest_id: int, symbol: str, side: str,
                        qty: int, entry_price: float, exit_price: float,
                        entry_time: str, exit_time: str,
                        exit_reason: str, pnl: float) -> None:
    await db.execute(
        """INSERT INTO backtest_trades
             (backtest_id, symbol, side, qty, entry_price, exit_price,
              entry_time, exit_time, exit_reason, pnl)
           VALUES (:b, :s, :sd, :q, :ep, :xp, :et, :xt, :xr, :p)""",
        {
            "b": int(backtest_id), "s": symbol[:64], "sd": side[:8],
            "q": int(qty), "ep": float(entry_price), "xp": float(exit_price),
            "et": entry_time, "xt": exit_time,
            "xr": exit_reason[:64] if exit_reason else None,
            "p": float(pnl),
        },
    )


async def list_trades(backtest_id: int,
                       limit: int = 500) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT * FROM backtest_trades WHERE backtest_id = :b
            ORDER BY entry_time LIMIT :lim""",
        {"b": int(backtest_id), "lim": int(limit)},
    )
    return [{
        "id": int(r["id"]), "symbol": r["symbol"], "side": r["side"],
        "qty": int(r["qty"]), "entry_price": float(r["entry_price"]),
        "exit_price": float(r["exit_price"]) if r.get("exit_price") is not None else None,
        "entry_time": r["entry_time"], "exit_time": r.get("exit_time"),
        "exit_reason": r.get("exit_reason"),
        "pnl": float(r["pnl"]),
    } for r in rows]
