"""Daily learning sweep — 16:00 IST, trading days (2026-08-06, user request).

WHY THIS EXISTS
---------------
Learning was entirely per-trade and entirely incremental: the orchestrator
diagnosed each closed trade in batches of five and wrote a pattern to the
mistake ledger. Nothing ever looked ACROSS the book. That misses the findings
that only appear in aggregate, and on 2026-08-06 a first look at the full
history (1,353 closed trades, 38 sessions) surfaced two of them immediately:

  * the whole book runs at a 45.7% win rate on a 1.25 reward:risk, which needs
    44.4% to break even — an edge of 1.4 points, thin enough that a single bad
    assumption erases it;
  * MCX made +808,710 while NFO lost -642,959. One book was quietly funding
    the other, and no per-trade lesson could ever have shown that.

WHAT IT DOES
------------
1. DRAINS the learn queue, so a day's trades are diagnosed the same day rather
   than trickling through five at a time (a busy day out-produced the drain
   rate, and the backlog was invisible).
2. Computes the day's and the rolling window's edge — win rate, reward:risk,
   the breakeven win rate implied by that R:R, and the per-segment split — and
   PERSISTS it, so the trend is measurable rather than re-derived by hand.
3. Alerts when the edge turns negative or a segment bleeds, because a number
   nobody looks at changes nothing.

Deterministic: no model call except the queue drain, which is already budgeted.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.database import client as db

log = structlog.get_logger("daily-learning")

IST = ZoneInfo("Asia/Kolkata")
ENABLED = os.getenv("ITB_DAILY_LEARNING", "1") == "1"
WINDOW_DAYS = int(os.getenv("ITB_LEARNING_WINDOW_DAYS", "30"))
# Drain up to this many trades per user; a busy day is ~40 closes.
DRAIN_MAX = int(os.getenv("ITB_LEARNING_DRAIN_MAX", "60"))

_DDL = """
CREATE TABLE IF NOT EXISTS learning_daily (
  day            DATE NOT NULL,
  scope          VARCHAR(24) NOT NULL,   -- 'ALL' | exchange | side
  trades         INT NOT NULL,
  wins           INT NOT NULL,
  win_pct        DECIMAL(6,2) NULL,
  avg_win        DECIMAL(14,2) NULL,
  avg_loss       DECIMAL(14,2) NULL,
  rr             DECIMAL(8,3) NULL,
  breakeven_pct  DECIMAL(6,2) NULL,
  edge_pts       DECIMAL(8,2) NULL,
  net_pnl        DECIMAL(16,2) NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (day, scope)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


async def _ensure() -> None:
    await db.execute(_DDL)


def _edge(wins: int, losses: int, avg_win: float | None,
          avg_loss: float | None) -> tuple[float | None, float | None, float | None]:
    """(reward:risk, breakeven win %, edge in points). None when undefined.

    Breakeven = 1/(1+R:R). Stating it next to the actual win rate is the whole
    point: 45.7% sounds like a coin flip and is worthless on its own, but at a
    1.25 R:R it is a 1.4-point edge — and at 0.8 it would be a losing system.
    """
    n = wins + losses
    if not n or not avg_win or not avg_loss:
        return None, None, None
    rr = abs(float(avg_win) / float(avg_loss))
    be = 1.0 / (1.0 + rr) * 100.0
    return round(rr, 3), round(be, 2), round(wins / n * 100.0 - be, 2)


async def _stats(where: str, params: dict[str, Any]) -> dict[str, Any]:
    """Aggregate the paper book, EXCLUDING quarantined trades.

    `excluded_from_learning` marks rows that record a defect rather than an
    outcome — currently the 29 trades (-Rs 327,500) whose stop never fired
    before the 2026-08-14 exit-geometry fix. Fitting a strategy to those is
    fitting it to a bug: the analyst would "learn" that MCX momentum loses
    Rs 10,000 a stop, when what actually happened is that no stop ran.
    They stay in the table, and in the P&L, which must still reconcile.
    """
    row = await db.query_one(
        f"""SELECT COUNT(*) n, SUM(pnl>0) w, SUM(pnl<0) l,
                   ROUND(AVG(CASE WHEN pnl>0 THEN pnl END),2) aw,
                   ROUND(AVG(CASE WHEN pnl<0 THEN pnl END),2) al,
                   ROUND(SUM(pnl),2) net
            FROM paper_trades
            WHERE exit_time IS NOT NULL AND excluded_from_learning = 0
              AND {where}""", params)
    if not row or not row["n"]:
        return {}
    w, l = int(row["w"] or 0), int(row["l"] or 0)
    rr, be, edge = _edge(w, l, row["aw"], row["al"])
    return {"trades": int(row["n"]), "wins": w,
            "win_pct": round(w / int(row["n"]) * 100, 2),
            "avg_win": row["aw"], "avg_loss": row["al"], "rr": rr,
            "breakeven_pct": be, "edge_pts": edge, "net_pnl": row["net"]}


async def _save(day: str, scope: str, s: dict[str, Any]) -> None:
    if not s:
        return
    await db.execute(
        """INSERT INTO learning_daily
             (day, scope, trades, wins, win_pct, avg_win, avg_loss, rr,
              breakeven_pct, edge_pts, net_pnl)
           VALUES (:d,:sc,:t,:w,:wp,:aw,:al,:rr,:be,:ed,:net)
           ON DUPLICATE KEY UPDATE
             trades=VALUES(trades), wins=VALUES(wins), win_pct=VALUES(win_pct),
             avg_win=VALUES(avg_win), avg_loss=VALUES(avg_loss), rr=VALUES(rr),
             breakeven_pct=VALUES(breakeven_pct), edge_pts=VALUES(edge_pts),
             net_pnl=VALUES(net_pnl)""",
        {"d": day, "sc": scope[:24], "t": s["trades"], "w": s["wins"],
         "wp": s["win_pct"], "aw": s["avg_win"], "al": s["avg_loss"],
         "rr": s["rr"], "be": s["breakeven_pct"], "ed": s["edge_pts"],
         "net": s["net_pnl"]})


async def _live_stats(where: str, params: dict[str, Any]) -> dict[str, Any]:
    """The same edge maths, over the REAL book.

    `_stats` reads `paper_trades` only, so every number this sweep has ever
    published — win rate, R:R, breakeven, edge — described the PRACTICE book.
    The live book (263 closed trades, net -Rs 56,096) was never in the figure
    the evening alert quotes. Live keeps open and closed rows in one table with
    different column names, hence the separate query rather than a parameter.
    """
    row = await db.query_one(
        f"""SELECT COUNT(*) n, SUM(pnl>0) w, SUM(pnl<0) l,
                   ROUND(AVG(CASE WHEN pnl>0 THEN pnl END),2) aw,
                   ROUND(AVG(CASE WHEN pnl<0 THEN pnl END),2) al,
                   ROUND(SUM(pnl),2) net
            FROM live_positions
           WHERE status='CLOSED' AND pnl IS NOT NULL AND {where}""", params)
    if not row or not row["n"]:
        return {}
    w, l = int(row["w"] or 0), int(row["l"] or 0)
    rr, be, edge = _edge(w, l, row["aw"], row["al"])
    return {"trades": int(row["n"]), "wins": w,
            "win_pct": round(w / int(row["n"]) * 100, 2),
            "avg_win": row["aw"], "avg_loss": row["al"], "rr": rr,
            "breakeven_pct": be, "edge_pts": edge, "net_pnl": row["net"]}


async def _drain_queue() -> dict[str, int]:
    """Diagnose everything still unlearned. Returns {uid: diagnosed}."""
    out: dict[str, int] = {}
    if os.getenv("ITB_ORCH_SHADOW", "0") != "1":
        return out
    try:
        from app.orchestration import orchestrator, learn_queue
        from app.orchestration.types import Ctx, Mode
        from app.repositories import users as users_data
        for uid in await users_data.list_users():
            done = 0
            for _ in range(DRAIN_MAX // 5 + 1):
                batch = await learn_queue.unlearned_closed(uid, limit=5)
                if not batch:
                    break
                res = await orchestrator.run_learn(Ctx(uid=uid, mode=Mode.PAPER), batch)
                keys = set(res.get("diagnosedKeys") or [])
                for t in batch:
                    if str(t["tradeKey"]) in keys:
                        await learn_queue.mark_learned(uid, t["tradeKey"])
                done += len(keys)
                if len(keys) < len(batch):
                    break      # diagnosis failing (budget/LLM) — stop, retry tomorrow
            if done:
                out[uid] = done
    except Exception as e:  # noqa: BLE001 — the sweep must still publish stats
        log.warning("daily_learning_drain_failed", err=str(e)[:140])
    return out


async def run(day: str | None = None) -> dict[str, Any]:
    """One daily sweep. Never raises."""
    if not ENABLED:
        return {"ok": False, "reason": "disabled"}
    try:
        await _ensure()
        d = day or datetime.now(IST).date().isoformat()
        drained = await _drain_queue()

        today = await _stats("DATE(entry_time) = :d", {"d": d})
        await _save(d, "ALL", today)
        for scope, where in (("NFO", "exchange='NFO'"), ("MCX", "exchange='MCX'"),
                             ("CE", "SUBSTRING(symbol,-2)='CE'"),
                             ("PE", "SUBSTRING(symbol,-2)='PE'")):
            await _save(d, scope, await _stats(
                f"DATE(entry_time) = :d AND {where}", {"d": d}))

        # REAL money, reported separately — never blended with paper, because
        # the two books size differently and mixing them hides both.
        await _save(d, "LIVE", await _live_stats("DATE(opened_at) = :d", {"d": d}))

        since = (datetime.now(IST).date() - timedelta(days=WINDOW_DAYS)).isoformat()
        window = await _stats("DATE(entry_time) >= :s", {"s": since})
        win_nfo = await _stats("DATE(entry_time) >= :s AND exchange='NFO'", {"s": since})
        win_mcx = await _stats("DATE(entry_time) >= :s AND exchange='MCX'", {"s": since})
        win_live = await _live_stats("DATE(opened_at) >= :s", {"s": since})
        await _save(f"{d}", "LIVE_WINDOW", win_live)

        log.warning("DAILY_LEARNING", day=d, drained=drained,
                    today=today or None, window=window or None)

        # Alert only on something ACTIONABLE: the rolling edge gone negative, or
        # one segment bleeding while the book looks fine.
        try:
            from app.services import ops_alert
            bits = []
            if window and window.get("edge_pts") is not None and window["edge_pts"] < 0:
                bits.append(f"{WINDOW_DAYS}d edge {window['edge_pts']:+.1f} pts "
                            f"(win {window['win_pct']}% vs {window['breakeven_pct']}% needed "
                            f"at R:R {window['rr']})")
            if win_live and win_live.get("edge_pts") is not None:
                bits.append(f"REAL {WINDOW_DAYS}d edge {win_live['edge_pts']:+.1f} pts "
                            f"(net Rs {float(win_live.get('net_pnl') or 0):,.0f} "
                            f"on {win_live['trades']} trades)")
            for nm, st in (("NFO", win_nfo), ("MCX", win_mcx)):
                if st and float(st.get("net_pnl") or 0) < 0:
                    bits.append(f"{nm} {WINDOW_DAYS}d net ₹{float(st['net_pnl']):,.0f} "
                                f"on {st['trades']} trades")
            if bits:
                ops_alert.alert_bg("daily_learning", "📉 Edge review",
                                   " · ".join(bits), priority="high")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "day": d, "drained": drained,
                "today": today, "window": window}
    except Exception as e:  # noqa: BLE001 — a reporting job must never break the app
        log.error("daily_learning_failed", err=str(e)[:160])
        return {"ok": False, "error": str(e)[:160]}
