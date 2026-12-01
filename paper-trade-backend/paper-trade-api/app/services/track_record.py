"""Verifiable track record — the honest, auditable performance page.

Design principle: a skeptical trader trusts "we cut losses" over "we always
win". So this leads with RISK (max drawdown, red days, worst day) and shows
EVERY day — green and red — not a cherry-picked highlight reel. A new learner
gets the same page framed as education: what a real edge looks like (low win
rate can still be profitable via asymmetric payoff), and that losing days are
normal, not failure.

Every number is derived from the CANONICAL closed-trade truth in
app/services/pnl.py (paper_trades + spreads), NOT from corpus_accounts — the
corpus figure has had manual resets in its history and would not reconcile with
the trade ledger. The equity curve, drawdown, win rate and profit factor are
therefore internally consistent and auditable against the trade list.
"""
from __future__ import annotations

from typing import Any

from app.database import client as db
from app.repositories import users as users_data
from app.services import pnl as pnl_svc


async def _starting_capital(uid: str) -> float:
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT starting_capital FROM corpus_accounts WHERE user_id = :u",
        {"u": user_id})
    return float(row["starting_capital"]) if row and row.get("starting_capital") else 1_000_000.0


def _max_drawdown(curve: list[float]) -> tuple[float, float]:
    """(absolute, pct) worst peak-to-trough drop along the equity curve."""
    peak = curve[0] if curve else 0.0
    dd_abs = 0.0
    dd_pct = 0.0
    for v in curve:
        peak = max(peak, v)
        drop = peak - v
        if drop > dd_abs:
            dd_abs = drop
            dd_pct = (drop / peak * 100) if peak else 0.0
    return round(dd_abs, 2), round(dd_pct, 2)


async def build(uid: str, book: str = "paper") -> dict[str, Any]:
    daily = await pnl_svc.closed_pnl_by_day(uid, book=book)   # canonical, dated
    pnls = await pnl_svc.closed_pnls(uid, book=book)          # canonical, all trades

    if book == "live":
        # Real-money starting capital = current real funds − net realised P&L, so
        # the equity curve runs from the true start to today's actual funds (a
        # ₹10L paper base would be nonsense on a small live account).
        start_cap = 0.0
        try:
            from app.live_sleeve import trader as _live_trader
            funds = float((await _live_trader.status(uid)).get("realFundsInr") or 0)
            start_cap = max(1.0, funds - round(sum(pnls), 2))
        except Exception:  # noqa: BLE001
            start_cap = max(1.0, abs(round(sum(pnls), 2)))
    else:
        start_cap = await _starting_capital(uid)

    # ── Equity curve from the trade ledger (start + running realised P&L) ──
    equity: list[dict[str, Any]] = []
    running = start_cap
    for d in daily:
        running = round(running + d["pnl"], 2)
        wr = round(d["wins"] / d["trades"] * 100, 1) if d["trades"] else 0.0
        equity.append({"date": d["date"], "corpus": running,
                       "pnl": d["pnl"], "trades": d["trades"], "winRate": wr})
    curve_vals = [start_cap] + [p["corpus"] for p in equity]

    # ── Canonical trade stats (win rate / profit factor / expectancy) ──
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    total_pnl = round(sum(pnls), 2)
    n = len(pnls)
    profit_factor = round(gross_win / gross_loss, 2) if gross_loss else None

    green = [e for e in equity if e["pnl"] > 0]
    red = [e for e in equity if e["pnl"] < 0]
    best = max(equity, key=lambda e: e["pnl"], default=None)
    worst = min(equity, key=lambda e: e["pnl"], default=None)
    dd_abs, dd_pct = _max_drawdown(curve_vals)
    end_cap = curve_vals[-1]

    return {
        "mode": book,                          # "paper" (simulated) or "live" (real money)
        "period": {
            "start": daily[0]["date"] if daily else None,
            "end": daily[-1]["date"] if daily else None,
            "tradingDays": len(daily),
        },
        "capital": {
            "starting": round(start_cap, 2),
            "current": round(end_cap, 2),
            "peak": round(max(curve_vals), 2),
        },
        "returns": {
            "absolute": total_pnl,
            "pct": round(total_pnl / start_cap * 100, 2) if start_cap else 0.0,
        },
        "risk": {                              # LEAD with this
            "maxDrawdownAbs": dd_abs,
            "maxDrawdownPct": dd_pct,
            "redDays": len(red),
            "greenDays": len(green),
            "worstDay": {"date": worst["date"], "pnl": worst["pnl"]} if worst else None,
        },
        "trades": {
            "total": n,
            "wins": len(wins),
            "losses": len(losses),
            "winRatePct": round(len(wins) / n * 100, 2) if n else 0.0,
            "avgWin": round(gross_win / len(wins), 2) if wins else 0.0,
            "avgLoss": round(-gross_loss / len(losses), 2) if losses else 0.0,
            "expectancy": round(total_pnl / n, 2) if n else 0.0,
            "profitFactor": profit_factor,
            "bestDay": {"date": best["date"], "pnl": best["pnl"]} if best else None,
        },
        "equityCurve": equity,                 # [{date, corpus, pnl, trades, winRate}]
        "disclaimer": (
            "REAL-MONEY results from your live broker account, net of costs. Past "
            "performance does not guarantee future returns. Not investment advice."
            if book == "live" else
            "Simulated (paper) results, net of modelled costs. Past performance "
            "does not guarantee future returns. Not investment advice."
        ),
    }
