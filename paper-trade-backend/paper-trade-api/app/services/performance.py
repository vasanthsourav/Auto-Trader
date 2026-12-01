"""Forward-test / performance harness (2026-07-15, Section A).

The one thing a trader pays for is a demonstrable, cost-aware edge. This service
turns the book into an auditable track record: rolling win-rate, expectancy,
profit factor, max drawdown, and a (corpus-normalised) Sharpe — all off the
CANONICAL P&L in pnl.py (net-of-cost; trades are never summed elsewhere, so the
curve can't drift from the tiles). A daily snapshot + a frozen-ruleset fingerprint
make it a real forward test: same rules, N sessions, published metrics.
"""

from __future__ import annotations

import hashlib
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db
from app.services import pnl as pnl_svc

log = structlog.get_logger("performance")

# Env flags that DEFINE the trading ruleset — their fingerprint proves the rules
# were frozen across a forward-test window (a changed hash = rules changed).
_RULESET_ENV = [
    "ITB_THRESHOLD_ONLY", "ITB_EDGE_WINRATE_FLOOR", "ITB_PAYOFF_RATIO_FLOOR",
    "ITB_MCX_MAX_NOTIONAL_INR", "ITB_REENTRY_MAX_CONSEC_LOSS",
    "ITB_MAX_SPREADS_PER_UNDERLYING", "ITB_MAX_POS_PER_UNDERLYING",
    "ITB_REVERSAL_FILTER_SIGNAL", "ITB_PAPER_LOT_MANDATE", "ITB_MAX_OPEN_SPREADS",
]

_DDL = """
CREATE TABLE IF NOT EXISTS perf_daily (
  user_id BIGINT UNSIGNED NOT NULL,
  day DATE NOT NULL,
  trades INT NOT NULL DEFAULT 0,
  wins INT NOT NULL DEFAULT 0,
  net_pnl DECIMAL(16,2) NOT NULL DEFAULT 0,
  cum_pnl DECIMAL(16,2) NOT NULL DEFAULT 0,
  win_rate DECIMAL(6,2) NULL,
  ruleset_tag VARCHAR(16) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def ruleset_tag() -> str:
    """8-char fingerprint of the strategy-defining env. Constant hash across a
    window ⇒ the ruleset was frozen (a real forward test, not a moving target)."""
    blob = "|".join(f"{k}={os.getenv(k, '')}" for k in _RULESET_ENV)
    return hashlib.sha256(blob.encode()).hexdigest()[:8]


def _max_drawdown(equity: list[float]) -> float:
    """Largest peak-to-trough drop on the cumulative equity curve (rupees)."""
    peak = -math.inf
    mdd = 0.0
    for v in equity:
        peak = max(peak, v)
        mdd = min(mdd, v - peak)
    return round(mdd, 2)


def _sharpe(returns: list[float]) -> float | None:
    """Annualised Sharpe from a daily return series (~252 trading days)."""
    n = len(returns)
    if n < 2:
        return None
    mean = sum(returns) / n
    var = sum((r - mean) ** 2 for r in returns) / (n - 1)
    sd = math.sqrt(var)
    if sd == 0:
        return None
    return round((mean / sd) * math.sqrt(252), 2)


async def rolling(uid: str, *, days: int = 30, book: str = "paper") -> dict[str, Any]:
    """Rolling performance over the last `days` calendar days — the core
    forward-test scorecard. ``book`` = paper (default) | live | all, so the
    LIVE real-money book gets the same scorecard as paper (parity)."""
    by_day = await pnl_svc.closed_pnl_by_day(uid, book=book)
    if not by_day:
        return {"ok": True, "window_days": days, "sessions": 0, "trades": 0,
                "note": "no closed trades yet"}
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
    window = [d for d in by_day if d["date"] >= cutoff]
    if not window:
        return {"ok": True, "window_days": days, "sessions": 0, "trades": 0,
                "note": "no closed trades in window"}

    # trade-level stats (win-rate / expectancy / profit factor)
    since = f"{cutoff}T00:00:00"
    pnls = await pnl_svc.closed_pnls(uid, since_utc=since, book=book)
    trades = len(pnls)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    net_pnl = round(sum(pnls), 2)
    win_rate = round(len(wins) / trades * 100, 1) if trades else 0.0
    expectancy = round(net_pnl / trades, 2) if trades else 0.0
    avg_win = round(gross_win / len(wins), 2) if wins else 0.0
    avg_loss = round(-gross_loss / len(losses), 2) if losses else 0.0
    profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else None

    # equity curve, drawdown, day stats
    equity: list[float] = []
    run = 0.0
    for d in window:
        run += float(d["pnl"])
        equity.append(round(run, 2))
    max_dd = _max_drawdown(equity)
    green_days = sum(1 for d in window if float(d["pnl"]) > 0)
    sessions = len(window)
    best_day = max(window, key=lambda d: d["pnl"])
    worst_day = min(window, key=lambda d: d["pnl"])

    # corpus-normalised daily returns → Sharpe + drawdown %
    from app.repositories import corpus as corpus_data
    corpus = float((await corpus_data.get_corpus(uid) or {}).get("current_corpus") or 0)
    returns = [float(d["pnl"]) / corpus for d in window] if corpus > 0 else []

    return {
        "ok": True,
        "book": book,
        "window_days": days,
        "sessions": sessions,
        "green_days": green_days,
        "green_day_rate_pct": round(green_days / sessions * 100, 1) if sessions else 0.0,
        "trades": trades,
        "win_rate_pct": win_rate,
        "net_pnl": net_pnl,
        "expectancy_per_trade": expectancy,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "max_drawdown": max_dd,
        "max_drawdown_pct_of_corpus": round(max_dd / corpus * 100, 2) if corpus > 0 else None,
        "sharpe_annualised": _sharpe(returns),
        "best_day": {"date": best_day["date"], "pnl": round(best_day["pnl"], 2)},
        "worst_day": {"date": worst_day["date"], "pnl": round(worst_day["pnl"], 2)},
        "corpus": round(corpus, 2),
        "ruleset_tag": ruleset_tag(),
        "equity_curve": [{"date": w["date"], "cum_pnl": e}
                         for w, e in zip(window, equity)],
        "verdict": _verdict(win_rate, expectancy, profit_factor, max_dd, corpus),
    }


def _verdict(win_rate: float, expectancy: float, profit_factor: float | None,
             max_dd: float, corpus: float) -> str:
    """One-line, honest read — is there edge yet?"""
    if expectancy > 0 and (profit_factor or 0) >= 1.3:
        return "POSITIVE edge in-window (net-of-cost). Keep the ruleset frozen and extend the sample."
    if expectancy > 0:
        return "Marginally positive — thin edge; needs a longer sample + higher profit factor."
    return "NO edge yet — expectancy is non-positive net-of-cost. Do not scale; fix entries first."


async def snapshot_daily(uid: str, day: str | None = None) -> dict[str, Any]:
    """Persist today's row into perf_daily (durable forward-test record)."""
    await _ensure()
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    by_day = await pnl_svc.closed_pnl_by_day(uid)
    if not by_day:
        return {"ok": False, "reason": "no trades"}
    if not day:
        day = datetime.now(timezone.utc).date().isoformat()
    row = next((d for d in by_day if d["date"] == day), None)
    if not row:
        return {"ok": False, "reason": "no trades on day", "day": day}
    cum = round(sum(float(d["pnl"]) for d in by_day if d["date"] <= day), 2)
    wr = round(row["wins"] / row["trades"] * 100, 1) if row["trades"] else 0.0
    await db.execute(
        """INSERT INTO perf_daily (user_id, day, trades, wins, net_pnl, cum_pnl,
             win_rate, ruleset_tag)
           VALUES (:u,:d,:t,:w,:np,:cp,:wr,:rt)
           ON DUPLICATE KEY UPDATE trades=VALUES(trades), wins=VALUES(wins),
             net_pnl=VALUES(net_pnl), cum_pnl=VALUES(cum_pnl),
             win_rate=VALUES(win_rate), ruleset_tag=VALUES(ruleset_tag)""",
        {"u": user_id, "d": day, "t": row["trades"], "w": row["wins"],
         "np": round(row["pnl"], 2), "cp": cum, "wr": wr, "rt": ruleset_tag()},
    )
    return {"ok": True, "day": day, "net_pnl": round(row["pnl"], 2),
            "cum_pnl": cum, "ruleset_tag": ruleset_tag()}
