"""Per-strategy performance roll-up — BRD 4.2.2 stats row.

Computes the six metrics the strategy detail page shows:
  * Total P&L (₹) — sum of realised P&L across closed trades, plus the
    live unrealised across open positions
  * Total P&L (%) — relative to the strategy's allocated envelope
  * Win rate — wins / total closed
  * Trade count — W/L breakdown
  * Max Drawdown — peak-to-trough on the strategy's equity curve
  * CAGR — annualised return from first trade to today
  * Sharpe — annualised risk-adjusted return from the daily-return series

Sharpe uses a zero risk-free baseline (the BRD allows a configurable
``rf`` later; paper-trade portfolios are short-horizon so the baseline
adds noise rather than signal at our trade volume). Trading-day
annualisation factor is 252.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from app.database import client as db
from app.repositories import strategies as strat_repo


TRADING_DAYS_PER_YEAR = 252


def _daily_pnl_series(trades: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Bucket realised P&L by ``exit_time`` calendar date (IST). Returns
    a list of (YYYY-MM-DD, pnl) tuples in ascending date order. Empty
    when the strategy has no closed trades."""
    by_date: dict[str, float] = {}
    for t in trades:
        et = t.get("exit_time")
        if not isinstance(et, datetime):
            continue
        # Promote naive → UTC, then shift to IST so trading days align
        # with the user's perception (an exit at 22:00 UTC is next-day IST).
        if et.tzinfo is None:
            et = et.replace(tzinfo=timezone.utc)
        # IST = UTC + 5:30. We approximate by adding 330 minutes before
        # taking the date part. Good enough for daily bucketing.
        from datetime import timedelta
        ist = et + timedelta(minutes=330)
        key = ist.strftime("%Y-%m-%d")
        by_date[key] = by_date.get(key, 0.0) + float(t.get("pnl") or 0)
    return sorted(by_date.items())


def _sharpe(daily_returns: list[float]) -> float | None:
    """Annualised Sharpe over the daily-return series. ``None`` if fewer
    than 2 samples or zero stdev (a flat strategy is undefined-Sharpe)."""
    n = len(daily_returns)
    if n < 2:
        return None
    mean = sum(daily_returns) / n
    var = sum((r - mean) ** 2 for r in daily_returns) / (n - 1)
    sd = math.sqrt(var)
    if sd <= 0:
        return None
    return round((mean / sd) * math.sqrt(TRADING_DAYS_PER_YEAR), 3)


async def _resolve_envelope(strategy_id: int, s: dict[str, Any]) -> float:
    """Resolve a strategy's ₹ envelope. ``current_capital`` is authoritative
    when set; otherwise resolve via the allocation service so percent-mode
    + equal-weight strategies don't get a zero baseline (which would null
    out CAGR + Sharpe). Late import dodges the circular with allocation
    (which imports strategies_repo)."""
    cur = float(s.get("current_capital") or 0)
    mode = s.get("allocation_mode")
    if mode == "fixed_rupee":
        return cur if cur > 0 else float(s.get("allocation_value") or 0)
    # PERCENT MODES: `current_capital` is NOT trustworthy here (2026-08-12).
    # Strategy 10 (percent_corpus, allocation_value 10) carries
    # current_capital = 10.0 — the PERCENT written into a rupee column. Taken
    # as an envelope that is ₹10, which made the capital-based drawdown read
    # 2,411,502% and would have auto-paused a live strategy the moment the
    # circuit's limit came down to a realistic 30%. Resolve percent modes
    # through the allocation service, and only fall back to current_capital if
    # it is large enough to be a real rupee figure.
    try:
        from . import allocation as allocation_svc
        # Resolve uid from user_id on the strategy row.
        uid_row = await db.query_one(
            "SELECT samco_uid FROM users WHERE id = :u", {"u": s["user_id"]})
        if not uid_row:
            return 0.0
        snap = await allocation_svc.snapshot(uid_row["samco_uid"])
        info = next((x for x in snap["strategies"]
                     if x["id"] == strategy_id), None)
        env = float(info["envelope_rupee"]) if info else 0.0
        if env > 0:
            return env
    except Exception:
        pass
    # Last resort: current_capital, but only when it is plausibly rupees. A
    # percent value (<= 100) in this column is the bug described above, and
    # returning it would fabricate an enormous drawdown.
    return cur if cur > 100 else 0.0


async def scorecard(uid: str) -> dict[str, Any]:
    """One consolidated edge scorecard across ALL of a user's strategies —
    each strategy's live performance (from compute()) paired with its SHADOW
    proven-status (the exact bar promote() gates on: >= EDGE_PROVEN_WINRATE over
    >= EDGE_PROVEN_MIN_N resolved shadow counterfactuals). This is the "which
    strategies have actually earned capital" view — proven ones rank first."""
    from app.repositories import users as users_data
    from app.services import strategies as strat_svc
    from app.services import analyst

    user_id = await users_data.ensure_user(uid)
    strategies = await strat_svc.list_for(uid)
    min_n = int(await analyst.tuned("EDGE_PROVEN_MIN_N", 30))
    wr_floor = float(await analyst.tuned("EDGE_PROVEN_WINRATE", 55))

    rows: list[dict[str, Any]] = []
    for s in strategies:
        sid = int(s["id"])
        m = await compute(sid)
        shadow = await db.query_one(
            """SELECT COUNT(*) n, COALESCE(SUM(win = 1), 0) w FROM shadow_trades
               WHERE user_id = :u AND strategy_id = :s AND status = 'closed'
                 AND win IS NOT NULL""",
            {"u": user_id, "s": sid})
        sn = int(shadow["n"]) if shadow else 0
        sw = int(shadow["w"]) if shadow else 0
        shadow_wr = round(sw / sn * 100, 1) if sn else 0.0
        tc = int(m.get("trade_count", 0) or 0)
        proven = sn >= min_n and shadow_wr >= wr_floor
        rows.append({
            "id": sid,
            "name": s.get("name"),
            "status": s.get("status"),                       # shadow | active | paused
            "trades": tc,
            "winRate": m.get("win_rate_pct", 0.0),
            "expectancy": round((m.get("total_pnl", 0.0) or 0.0) / tc, 2) if tc else 0.0,
            "totalPnl": round(m.get("total_pnl", 0.0) or 0.0, 2),
            "maxDrawdownPct": m.get("max_drawdown_pct", 0.0),
            "sharpe": m.get("sharpe"),
            "shadowSamples": sn,
            "shadowWinRate": shadow_wr,
            "proven": proven,
            "promotable": (s.get("status") == "shadow") and proven,
            "progressPct": round(min(100.0, sn / min_n * 100), 0) if min_n else 0.0,
        })
    # Proven first, then by win rate — the "ready to carry capital" order.
    rows.sort(key=lambda r: (not r["proven"], -(r["winRate"] or 0.0)))
    return {
        "strategies": rows,
        "bar": {"minSamples": min_n, "minWinRate": wr_floor},
        "provenCount": sum(1 for r in rows if r["proven"]),
        "total": len(rows),
    }


async def compute(strategy_id: int) -> dict[str, Any]:
    """Build the stats dict for one strategy. Returns ``{}`` if the
    strategy doesn't exist."""
    s = await strat_repo.get_by_id(strategy_id)
    if not s:
        return {}

    # Closed trades attributed to this strategy.
    trades = await db.query(
        """SELECT entry_price, exit_price, qty, pnl, entry_time, exit_time,
                  side, exit_reason, symbol
             FROM paper_trades
            WHERE strategy_id = :sid
            ORDER BY exit_time""",
        {"sid": strategy_id},
    )
    closed_pnl = sum(float(t["pnl"] or 0) for t in trades)
    wins = sum(1 for t in trades if float(t["pnl"] or 0) > 0)
    losses = sum(1 for t in trades if float(t["pnl"] or 0) < 0)
    trade_count = len(trades)
    win_rate = round(wins / trade_count * 100, 2) if trade_count else 0.0

    # Open positions — sum unrealised for the live P&L column.
    open_rows = await db.query(
        """SELECT unrealised, symbol, entry_price, ltp, qty
             FROM paper_positions
            WHERE strategy_id = :sid AND status = 'OPEN'""",
        {"sid": strategy_id},
    )
    open_unrealised = sum(float(p["unrealised"] or 0) for p in open_rows)

    total_pnl = closed_pnl + open_unrealised

    envelope = await _resolve_envelope(strategy_id, s)
    pnl_pct = round(total_pnl / envelope * 100, 2) if envelope > 0 else None

    # Max drawdown — walk closed trades chronologically and track peak.
    # The dd circuit (drawdown_monitor) reads this to decide whether to
    # auto-pause; when the user resumes a paused strategy we stamp
    # ``dd_baseline_at`` so the dd window starts fresh from the resume
    # time. Trades before the baseline keep contributing to ``total_pnl``
    # / ``win_rate`` (historical performance stays visible) but DON'T
    # feed the dd calc — otherwise the strategy gets re-paused on the
    # same equity curve that just paused it. ``dd_baseline_at`` is NULL
    # for never-resumed strategies → all trades count (original behaviour).
    dd_baseline = s.get("dd_baseline_at")
    dd_trades = trades
    if dd_baseline is not None:
        # Both sides are naive UTC datetimes coming back from MySQL.
        from datetime import datetime as _dt
        if isinstance(dd_baseline, str):
            dd_baseline = _dt.fromisoformat(dd_baseline.replace("Z", ""))
        dd_trades = [
            t for t in trades
            if isinstance(t.get("exit_time"), _dt)
            and t["exit_time"] >= dd_baseline
        ]
    running = 0.0
    peak = 0.0
    max_dd_rupee = 0.0
    for t in dd_trades:
        running += float(t["pnl"] or 0)
        if running > peak:
            peak = running
        dd = peak - running
        if dd > max_dd_rupee:
            max_dd_rupee = dd
    # DRAWDOWN AS A % OF CAPITAL, NOT OF PEAK PROFIT (2026-08-12 fix).
    #
    # This was `max_dd_rupee / peak`, where `peak` is the high-water mark of the
    # strategy's own CUMULATIVE P&L. That is loss ÷ best-ever-profit, which
    # explodes toward infinity as the early peak approaches zero: a strategy
    # that peaked at +₹500 and then lost ₹6,500 reported a "1,300% drawdown".
    #
    # It was not academic. The circuit auto-paused AB10003's entire FNO book on
    # 2026-07-23 citing "drawdown 1299.85% breached limit 300%", and nobody
    # noticed for three weeks — a paused strategy emits no signals and no
    # refusals, so the account simply went quiet. The 25% limit had already been
    # raised to 300% at some earlier point, which is what treating the symptom
    # looks like.
    #
    # Denominator is now the capital envelope — the standard definition, and the
    # same figure CAGR already uses a few lines below. The limit MUST move with
    # it (config.trading.max_strategy_drawdown_pct 300 -> 30): against capital,
    # 300% is unreachable and would silently disable the breaker, which is the
    # opposite failure. Both halves of this change belong together.
    _dd_base = float(envelope or 0)
    if _dd_base > 0:
        max_dd_pct = round(max_dd_rupee / _dd_base * 100, 2)
    else:
        # No resolvable capital base (unallocated strategy) — fall back to the
        # old peak-relative figure rather than reporting a falsely clean 0%,
        # but cap it so a near-zero peak cannot fabricate a four-digit number.
        max_dd_pct = round(min(max_dd_rupee / peak * 100, 999.0), 2) if peak > 0 else 0.0

    # CAGR — first trade time → now; needs annualised compounded return.
    # ``years`` clamped to ≥ 1/365 so a freshly-launched strategy doesn't
    # produce an explosive value from a half-day window.
    cagr_pct: float | None = None
    if trades and envelope > 0:
        first_exit = trades[0]["exit_time"]
        if isinstance(first_exit, datetime):
            days = (datetime.now(timezone.utc) - first_exit.replace(
                tzinfo=timezone.utc)).days
            years = max(days / 365.0, 1 / 365.0)
            growth = (envelope + total_pnl) / envelope
            if growth > 0:
                try:
                    cagr_pct = round((growth ** (1 / years) - 1) * 100, 2)
                except (ValueError, OverflowError):
                    cagr_pct = None

    # Decision counts for the "skip reasons" widget on the detail page.
    decision_counts = await db.query(
        """SELECT decision, COUNT(*) AS n
             FROM strategy_signals
            WHERE strategy_id = :sid
            GROUP BY decision""",
        {"sid": strategy_id},
    )
    by_decision = {r["decision"]: int(r["n"]) for r in decision_counts}

    # Sharpe — daily-return series ÷ envelope, annualised by √252.
    sharpe: float | None = None
    if envelope > 0:
        daily = _daily_pnl_series(trades)
        if len(daily) >= 2:
            returns = [pnl / envelope for _, pnl in daily]
            sharpe = _sharpe(returns)

    return {
        "strategy_id": strategy_id,
        "total_pnl": round(total_pnl, 2),
        "total_pnl_pct": pnl_pct,
        "closed_pnl": round(closed_pnl, 2),
        "open_unrealised": round(open_unrealised, 2),
        "wins": wins,
        "losses": losses,
        "trade_count": trade_count,
        "win_rate_pct": win_rate,
        "max_drawdown_rupee": round(max_dd_rupee, 2),
        "max_drawdown_pct": max_dd_pct,
        # Published so callers can tell a MEASURED drawdown from a fallback
        # one: 0 here means the % above is peak-relative guesswork, and the
        # drawdown circuit refuses to pause on it (2026-08-12).
        "capital_envelope": round(float(envelope or 0), 2),
        "cagr_pct": cagr_pct,
        "sharpe": sharpe,
        "open_positions": len(open_rows),
        "signal_decisions": by_decision,
    }


async def equity_curve(strategy_id: int) -> dict[str, Any]:
    """Daily P&L + cumulative equity series for the strategy detail
    chart (BRD 4.2.2 "Equity curve toggle"). Each point is one trading
    day (IST) with at least one closed trade.

    Shape::

        {
          "strategy_id": 3,
          "envelope": 12500.0,
          "points": [
            {"date": "2026-05-01", "daily_pnl": 320.0,
             "cumulative_pnl": 320.0, "equity": 12820.0},
            ...
          ]
        }

    ``equity = envelope + cumulative_pnl`` — what the strategy's bucket
    is worth at the close of that day. Front-end sparkline can use either
    series; the absolute equity is friendlier for the y-axis label.
    """
    s = await strat_repo.get_by_id(strategy_id)
    if not s:
        return {"strategy_id": strategy_id, "envelope": 0.0, "points": []}
    trades = await db.query(
        """SELECT pnl, exit_time FROM paper_trades
            WHERE strategy_id = :sid
            ORDER BY exit_time""",
        {"sid": strategy_id},
    )
    envelope = await _resolve_envelope(strategy_id, s)
    daily = _daily_pnl_series(trades)
    cum = 0.0
    points: list[dict[str, Any]] = []
    for date, pnl in daily:
        cum += pnl
        points.append({
            "date": date,
            "daily_pnl": round(pnl, 2),
            "cumulative_pnl": round(cum, 2),
            "equity": round(envelope + cum, 2),
        })
    return {"strategy_id": strategy_id, "envelope": envelope,
            "points": points}


async def trade_log(strategy_id: int, limit: int = 100) -> list[dict[str, Any]]:
    """Closed trades for the detail page table."""
    rows = await db.query(
        """SELECT id, symbol, side, qty, entry_price, exit_price,
                  entry_time, exit_time, pnl, exit_reason
             FROM paper_trades
            WHERE strategy_id = :sid
            ORDER BY exit_time DESC LIMIT :lim""",
        {"sid": strategy_id, "lim": int(limit)},
    )
    return [{
        "id": r["id"],
        "symbol": r["symbol"], "side": r["side"], "qty": int(r["qty"]),
        "entry_price": float(r["entry_price"]),
        "exit_price": float(r["exit_price"]),
        "entry_time": r["entry_time"],
        "exit_time": r["exit_time"],
        "pnl": float(r["pnl"]),
        "exit_reason": r["exit_reason"],
    } for r in rows]


async def open_positions(strategy_id: int) -> list[dict[str, Any]]:
    """Open positions snapshot for the "Simulated order book" panel."""
    rows = await db.query(
        """SELECT p.id, p.symbol, p.side, p.qty, p.entry_price, p.ltp,
                  p.unrealised, p.entry_time
             FROM paper_positions p
            WHERE p.strategy_id = :sid AND p.status = 'OPEN'
            ORDER BY p.entry_time""",
        {"sid": strategy_id},
    )
    return [{
        "id": r["id"],
        "symbol": r["symbol"], "side": r["side"], "qty": int(r["qty"]),
        "entry": float(r["entry_price"]),
        "ltp": float(r["ltp"]) if r.get("ltp") is not None else None,
        "unrealised": float(r.get("unrealised") or 0),
        "entry_time": r["entry_time"],
    } for r in rows]
