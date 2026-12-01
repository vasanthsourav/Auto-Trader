"""Backtest engine — BRD 4.2.5.

Walks historical candles, evaluates the strategy's entry/exit rule tree
bar-by-bar, simulates fills with slippage, and rolls up the trade list
into ``total_pnl / cagr / sharpe / max_drawdown / win_rate``.

Scope (Phase 2 entry):
  * Single direction per run (CE = long, PE = short — paper-trade only)
  * One position at a time per symbol (no scaling in/out)
  * Market-style fills on next-bar open with configurable slippage
  * Trailing stop / partial exits — deferred to walk-forward (Phase 2.5)
  * SL + Target conditions from the exit rule tree are respected via
    the existing ``strategy_rules.evaluate`` chain — same gate path as
    the live forward run, so behaviour matches the dashboard
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import structlog

from . import samco3
from . import strategy_rules
from app.repositories import backtests as backtests_repo
from app.repositories import strategies as strategies_repo

log = structlog.get_logger("backtest")


TRADING_DAYS_PER_YEAR = 252


# ── Window math ───────────────────────────────────────────────────────


_TIMEFRAME_TO_RESOLUTION = {
    "1m":  "1MIN",
    "5m":  "5MIN",
    "15m": "15MIN",
    "1h":  "60MIN",
    "1d":  "1D",
}


def _resolution_for(timeframe: str) -> str:
    return _TIMEFRAME_TO_RESOLUTION.get(timeframe, "5MIN")


def _iso(dt: datetime) -> str:
    # Samco's historical-chart endpoint requires the trailing ``.000Z``
    # millisecond suffix — calls without it silently return 0 bars.
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ── Stats ─────────────────────────────────────────────────────────────


def _compute_stats(trades: list[dict[str, Any]],
                    equity_points: list[dict[str, Any]],
                    initial_capital: float,
                    start_date: str, end_date: str) -> dict[str, Any]:
    """Roll up trade list + equity curve into the headline metrics."""
    if not trades:
        return {
            "total_pnl": 0.0, "total_pnl_pct": 0.0,
            "trade_count": 0, "win_rate_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "cagr_pct": 0.0, "sharpe": None,
        }
    pnls = [float(t["pnl"]) for t in trades]
    total_pnl = sum(pnls)
    wins = sum(1 for p in pnls if p > 0)
    win_rate = round(wins / len(pnls) * 100, 2) if pnls else 0.0

    # Peak-to-trough drawdown on the equity series.
    running = initial_capital
    peak = initial_capital
    max_dd = 0.0
    for p in equity_points:
        running = p["equity"]
        if running > peak:
            peak = running
        if peak > 0:
            dd = (peak - running) / peak * 100.0
            if dd > max_dd:
                max_dd = dd

    # CAGR — annualised return over the window.
    try:
        sd = datetime.fromisoformat(start_date)
        ed = datetime.fromisoformat(end_date)
        years = max((ed - sd).days / 365.0, 1 / 365.0)
        growth = (initial_capital + total_pnl) / initial_capital \
            if initial_capital > 0 else 1.0
        cagr = ((growth ** (1 / years) - 1) * 100) if growth > 0 else None
    except Exception:
        cagr = None

    # Sharpe — annualised, daily returns. Bucket equity points by date.
    daily_eq: dict[str, float] = {}
    for p in equity_points:
        daily_eq[p["date"]] = p["equity"]
    series = sorted(daily_eq.items())
    sharpe: float | None = None
    if len(series) >= 2:
        rets = []
        prev = initial_capital
        for _, eq in series:
            rets.append((eq - prev) / prev if prev else 0.0)
            prev = eq
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
        sd_ret = math.sqrt(var)
        if sd_ret > 0:
            sharpe = round((mean / sd_ret) * math.sqrt(TRADING_DAYS_PER_YEAR), 3)

    return {
        "total_pnl": round(total_pnl, 2),
        "total_pnl_pct": round(total_pnl / initial_capital * 100, 2)
                         if initial_capital > 0 else 0.0,
        "trade_count": len(trades),
        "win_rate_pct": win_rate,
        "max_drawdown_pct": round(max_dd, 2),
        "cagr_pct": round(cagr, 2) if cagr is not None else None,
        "sharpe": sharpe,
    }


# ── Engine ────────────────────────────────────────────────────────────


async def _backtest_symbol(*, symbol: str, rules: dict[str, Any],
                            start_date: str, end_date: str,
                            initial_capital: float,
                            slippage_pct: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run the rule tree across one symbol's historical candles.
    Returns ``(trades, equity_points)``. equity_points is daily-bucketed
    cumulative equity for the headline stats."""
    timeframe = rules.get("timeframe", "5m")
    resolution = _resolution_for(timeframe)
    side = (rules.get("side") or "CE").upper()
    long_side = side == "CE"

    start_iso = _iso(datetime.fromisoformat(start_date)
                      .replace(hour=0, minute=0, second=0))
    end_iso = _iso(datetime.fromisoformat(end_date)
                    .replace(hour=23, minute=59, second=59))

    # Bar resolution order:
    #   1. Samco's historicalChart (best fidelity, restricted by account)
    #   2. candle_history cache (populated by data_loader / yfinance)
    #   3. yfinance live fetch + cache (only for daily / >=15m intraday)
    raw = await samco3.candles(symbol, start_iso=start_iso,
                                end_iso=end_iso, resolution=resolution)
    if not raw:
        # Fall back to the bulk cache; populate it lazily from yfinance if
        # missing. This unblocks long-window backtests on accounts where
        # Samco's historicalChart endpoint is restricted.
        from app.services import data_loader
        try:
            await data_loader.ensure_loaded(symbol, timeframe, start_iso, end_iso)
        except Exception as e:  # noqa: BLE001
            log.warning("data_loader_failed",
                         symbol=symbol, timeframe=timeframe, err=str(e))
        start_ms = int(datetime.fromisoformat(start_date)
                        .replace(hour=0, minute=0, second=0,
                                 tzinfo=timezone.utc).timestamp() * 1000)
        end_ms = int(datetime.fromisoformat(end_date)
                      .replace(hour=23, minute=59, second=59,
                               tzinfo=timezone.utc).timestamp() * 1000)
        raw = await data_loader.get_cached(symbol, timeframe, start_ms, end_ms)
        log.info("backtest_candles_from_cache", symbol=symbol,
                  timeframe=timeframe, bars=len(raw))
    else:
        log.info("backtest_candles_fetched", symbol=symbol,
                  resolution=resolution, bars=len(raw))
    if not raw:
        return [], []

    # Project candles to the shape rule_evaluator expects + add iso time.
    bars: list[dict[str, Any]] = []
    for c in raw:
        t_epoch = int(c.get("t") or 0)
        bars.append({
            "time": datetime.fromtimestamp(t_epoch / 1000, tz=timezone.utc),
            "open": float(c["open"]), "high": float(c["high"]),
            "low":  float(c["low"]),  "close": float(c["close"]),
            "volume": float(c.get("volume") or 0),
        })
    if not bars:
        return [], []

    lookback = int(rules.get("lookback_bars") or 100)
    entry_tree = rules.get("entry") or {}
    exit_tree = rules.get("exit") or {}

    trades: list[dict[str, Any]] = []
    equity_points: list[dict[str, Any]] = []
    cumulative_pnl = 0.0
    last_date_seen = ""

    in_pos = False
    entry_price = 0.0
    entry_time: datetime | None = None
    qty = 1   # one-unit sizing; capital sizing comes later

    for i in range(lookback, len(bars) - 1):
        window = bars[: i + 1]
        bar = bars[i]
        next_bar = bars[i + 1]

        if not in_pos:
            r = strategy_rules.evaluate(entry_tree, window, ctx={})
            if r.get("met"):
                # Fill on next-bar open with slippage.
                slip_mult = (1 + slippage_pct / 100) if long_side \
                            else (1 - slippage_pct / 100)
                entry_price = round(next_bar["open"] * slip_mult, 4)
                entry_time = next_bar["time"]
                in_pos = True
        else:
            r = strategy_rules.evaluate(exit_tree, window,
                                         ctx={"entry_price": entry_price,
                                              "side": side})
            # Force exit on the last bar so the trade closes.
            if r.get("met") or i >= len(bars) - 2:
                slip_mult = (1 - slippage_pct / 100) if long_side \
                            else (1 + slippage_pct / 100)
                exit_price = round(next_bar["open"] * slip_mult, 4)
                exit_time = next_bar["time"]
                pnl_per_unit = (exit_price - entry_price) if long_side \
                                else (entry_price - exit_price)
                pnl = pnl_per_unit * qty
                reason = "rule_met" if r.get("met") else "window_end"
                trades.append({
                    "symbol": symbol, "side": "BUY" if long_side else "SELL",
                    "qty": qty,
                    "entry_price": entry_price, "exit_price": exit_price,
                    "entry_time": entry_time, "exit_time": exit_time,
                    "exit_reason": reason, "pnl": round(pnl, 4),
                })
                cumulative_pnl += pnl
                in_pos = False

        # Equity-curve point at each new IST trading day boundary.
        bar_date = bar["time"].strftime("%Y-%m-%d")
        if bar_date != last_date_seen:
            equity_points.append({
                "date": bar_date,
                "equity": round(initial_capital + cumulative_pnl, 2),
                "cumulative_pnl": round(cumulative_pnl, 2),
            })
            last_date_seen = bar_date

    return trades, equity_points


async def run(backtest_id: int) -> dict[str, Any]:
    """Execute a queued backtest end-to-end. Loads its row, runs through
    each symbol in the universe, persists trades + stats, marks done.
    Returns the final result dict (also persisted)."""
    bt = await backtests_repo.get_by_id(backtest_id)
    if not bt:
        raise ValueError(f"backtest {backtest_id} not found")
    if bt["status"] not in ("queued", "failed"):
        return bt

    await backtests_repo.mark_running(backtest_id)
    try:
        rules = bt["rules"] or {}
        universe = rules.get("universe") or []
        if not universe:
            raise ValueError("strategy.rules.universe is empty — "
                             "nothing to backtest")

        all_trades: list[dict[str, Any]] = []
        # Aggregate equity points across symbols by date — each symbol
        # contributes its own cumulative pnl; the run-level series is
        # the sum across symbols on each date (so the equity curve
        # reflects the whole strategy, not one ticker).
        date_pnl: dict[str, float] = {}

        for symbol in universe:
            try:
                trades, eq_pts = await _backtest_symbol(
                    symbol=symbol, rules=rules,
                    start_date=bt["start_date"], end_date=bt["end_date"],
                    initial_capital=bt["initial_capital"],
                    slippage_pct=bt["slippage_pct"],
                )
            except Exception as e:
                log.warning("backtest_symbol_failed",
                             id=backtest_id, symbol=symbol, err=str(e))
                continue
            for t in trades:
                await backtests_repo.insert_trade(
                    backtest_id=backtest_id,
                    symbol=t["symbol"], side=t["side"], qty=t["qty"],
                    entry_price=t["entry_price"], exit_price=t["exit_price"],
                    entry_time=t["entry_time"].strftime("%Y-%m-%d %H:%M:%S"),
                    exit_time=t["exit_time"].strftime("%Y-%m-%d %H:%M:%S"),
                    exit_reason=t["exit_reason"], pnl=t["pnl"],
                )
            log.info("backtest_symbol_done", id=backtest_id,
                      symbol=symbol, trades=len(trades))
            all_trades.extend(trades)
            # Re-derive a day-level pnl-delta from trades so multi-symbol
            # runs sum cleanly (per-symbol equity_points are computed but
            # not used at the run-level — kept inside _backtest_symbol for
            # potential per-symbol drill-downs later).
            for t in trades:
                d = t["exit_time"].strftime("%Y-%m-%d")
                date_pnl[d] = date_pnl.get(d, 0.0) + float(t["pnl"])

        # Combined equity curve.
        running = bt["initial_capital"]
        equity_curve: list[dict[str, Any]] = []
        for d in sorted(date_pnl.keys()):
            running += date_pnl[d]
            equity_curve.append({
                "date": d,
                "daily_pnl": round(date_pnl[d], 2),
                "cumulative_pnl": round(running - bt["initial_capital"], 2),
                "equity": round(running, 2),
            })

        stats = _compute_stats(all_trades, equity_curve,
                                 bt["initial_capital"],
                                 bt["start_date"], bt["end_date"])
        meta = {
            "symbols_run": list(universe),
            "bars_resolution": _resolution_for(rules.get("timeframe", "5m")),
            "slippage_pct": bt["slippage_pct"],
        }
        await backtests_repo.mark_done(backtest_id, stats, equity_curve, meta)
        log.info("backtest_done", id=backtest_id,
                  trades=stats["trade_count"], pnl=stats["total_pnl"])
        return await backtests_repo.get_by_id(backtest_id) or {}
    except Exception as e:
        await backtests_repo.mark_failed(backtest_id, str(e))
        log.error("backtest_failed", id=backtest_id, err=str(e))
        raise


async def queue_for_strategy(*, user_id: int, strategy_id: int,
                              start_date: str, end_date: str,
                              initial_capital: float = 100000.0,
                              slippage_pct: float = 0.05) -> int:
    """Snapshot the strategy + create a queued backtest row. Returns
    the new backtest id; caller (controller or cron) invokes ``run()``."""
    s = await strategies_repo.get_by_id(strategy_id)
    if not s:
        raise ValueError(f"strategy {strategy_id} not found")
    return await backtests_repo.create(
        user_id=user_id, strategy_id=strategy_id,
        strategy_name=s["name"], strategy_type=s["type"],
        rules=s.get("rules") or {},
        start_date=start_date, end_date=end_date,
        timeframe=(s.get("rules") or {}).get("timeframe") or "5m",
        initial_capital=initial_capital, slippage_pct=slippage_pct,
    )
