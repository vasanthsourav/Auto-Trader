"""Factor edge attribution — does any Alpha Zoo factor predict trade outcomes?

Correlates each factor's daily cross-sectional percentile (from
``daily_factor_scores``) against the realised outcome of closed trades whose
underlying is that symbol. This is the payoff of the shadow-only factor engine:
before any alpha influences entries, we measure whether it actually carried
edge on OUR trades.

Lookahead-safe: a trade entered on day D is matched only to factor scores from
a day STRICTLY BEFORE D (scores are computed post-close, so same-day scores
would be future information at entry time). Read-only; no trading side effects.
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import structlog

from app.database import client as db

log = structlog.get_logger("factor_edge")

# How far back before a trade's entry we'll accept a score snapshot.
_MAX_STALE_DAYS = 7


async def _known_underlyings() -> list[str]:
    rows = await db.query("SELECT DISTINCT symbol FROM daily_factor_scores")
    # longest first so prefix matching is unambiguous (LTIM before LT)
    return sorted((r["symbol"] for r in rows), key=len, reverse=True)


def _underlying_of(symbol: str, known: list[str]) -> str | None:
    """Resolve an option/derivative symbol to its equity underlying by
    longest-prefix match against the known factor universe. Token symbols
    (e.g. ``569907_MFO``) and non-equity names return None."""
    s = (symbol or "").upper()
    if "_" in s:  # token_EXCHANGE form — not an equity underlying we score
        return None
    for u in known:  # already longest-first
        if s.startswith(u) and len(s) > len(u):
            nxt = s[len(u)]
            if nxt.isdigit() or s[len(u):len(u) + 3] in ("JUL", "AUG", "SEP", "OCT",
                                                         "NOV", "DEC", "JAN", "FEB",
                                                         "MAR", "APR", "MAY", "JUN"):
                return u
    return None


async def _closed_trades(days: int) -> list[dict[str, Any]]:
    """Closed trades (paper + live) with an outcome, within the window."""
    paper = await db.query(
        """SELECT symbol, pnl, DATE(entry_time) AS d
             FROM paper_trades
            WHERE exit_time IS NOT NULL AND excluded_from_learning = 0
              AND entry_time >= (CURDATE() - INTERVAL :n DAY)""",
        {"n": int(days)},
    )
    live = await db.query(
        """SELECT display AS symbol, pnl, DATE(opened_at) AS d
             FROM live_positions
            WHERE status='CLOSED' AND pnl IS NOT NULL
              AND opened_at >= (CURDATE() - INTERVAL :n DAY)""",
        {"n": int(days)},
    )
    return [
        {"symbol": r["symbol"], "pnl": float(r["pnl"] or 0), "d": r["d"]}
        for r in (paper + live)
        if r.get("symbol") and r.get("d") is not None
    ]


async def _scores_before(underlying: str, day: Any) -> dict[str, float] | None:
    """Latest factor-score snapshot strictly before ``day`` (lookahead-safe)."""
    row = await db.query_one(
        """SELECT scores_json FROM daily_factor_scores
            WHERE symbol=:s AND day < :d AND day >= (:d - INTERVAL :w DAY)
            ORDER BY day DESC LIMIT 1""",
        {"s": underlying, "d": day, "w": _MAX_STALE_DAYS},
    )
    return json.loads(row["scores_json"]) if row else None


async def attribute(*, days: int = 180, min_n: int = 8, top: int = 25) -> dict[str, Any]:
    """Rank factors by how well their percentile predicted trade outcomes.

    For each closed trade we look up the pre-entry factor snapshot of its
    underlying, then per factor correlate percentile vs win (0/1) and vs pnl.
    Only factors with ``>= min_n`` matched trades are ranked.
    """
    trades = await _closed_trades(days)
    known = await _known_underlyings()
    if not known:
        return {"ok": False, "reason": "no_factor_scores_yet", "matched_trades": 0}

    records: list[dict[str, Any]] = []
    matched = 0
    for t in trades:
        u = _underlying_of(t["symbol"], known)
        if not u:
            continue
        scores = await _scores_before(u, t["d"])
        if not scores:
            continue
        matched += 1
        win = 1.0 if t["pnl"] > 0 else 0.0
        for fid, pct in scores.items():
            records.append({"factor": fid, "pct": float(pct), "win": win, "pnl": t["pnl"]})

    if not records:
        return {
            "ok": True, "matched_trades": matched, "ranked": [],
            "note": ("no factor/trade overlap yet — scores only exist from "
                     "2026-07-15, so attribution grows as daily scores accumulate "
                     "against future trades (lookahead-safe)."),
        }

    df = pd.DataFrame.from_records(records)
    ranked: list[dict[str, Any]] = []
    for fid, g in df.groupby("factor"):
        n = len(g)
        if n < min_n or g["pct"].std(ddof=0) == 0:
            continue
        ic_win = g["pct"].corr(g["win"])           # point-biserial: pct vs win
        ic_pnl = g["pct"].corr(g["pnl"])           # pct vs realised pnl
        hi = g[g["pct"] >= 0.6]["pnl"]
        lo = g[g["pct"] <= 0.4]["pnl"]
        ranked.append({
            "factor": fid,
            "n": int(n),
            "ic_win": None if pd.isna(ic_win) else round(float(ic_win), 4),
            "ic_pnl": None if pd.isna(ic_pnl) else round(float(ic_pnl), 4),
            "win_rate": round(float(g["win"].mean()), 4),
            "top_pctile_mean_pnl": None if hi.empty else round(float(hi.mean()), 2),
            "bot_pctile_mean_pnl": None if lo.empty else round(float(lo.mean()), 2),
        })

    ranked.sort(key=lambda r: abs(r["ic_pnl"] or 0), reverse=True)
    log.info("factor_edge_attributed", matched=matched, factors_ranked=len(ranked))
    return {
        "ok": True,
        "days": days,
        "matched_trades": matched,
        "factors_ranked": len(ranked),
        "min_n": min_n,
        "top": ranked[:top],
    }
