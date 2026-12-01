"""Analyst agent — the post-trade learning loop.

After a session it dissects every LOSING trade, attributes the loss to a
concrete mistake category (counter-trend, stock-divergence, lunch-chop,
SL-bleed, stale-data, over-trading…), aggregates the day into a structured
post-mortem, and writes two artifacts:

  1. A machine-readable **playbook** of lessons (``analyst_lessons`` table) —
     the agent's memory. Each lesson carries evidence (₹ impact, sample
     trades) and a concrete guardrail. The auto-trader can read these back
     so the same mistake isn't repeated, and the analyst itself reads its
     own history to refine the rules each run (self-iteration).
  2. A human-readable markdown self-summary under ``logs/analyst/``.

Deterministic rule-based attribution is the backbone (always works); the LLM
gateway adds a senior-analyst narrative + extra lessons on top when available,
degrading gracefully if it's budget-capped or down.

Entry point: ``await analyze_day(uid, day)`` — usually run at EOD by the
scheduler, or ad-hoc for any past session.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date as _date, datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("analyst")

IST = timezone(timedelta(hours=5, minutes=30))
TREND_TH = 0.3          # NIFTY %chg that defines a trend (mirrors entry gate)
LUNCH_START, LUNCH_END = 12, 14   # IST hours where bounce signals chop


# ── schema (idempotent — first run creates it) ──────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS analyst_lessons (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id      BIGINT UNSIGNED NOT NULL,
  day          DATE NOT NULL,
  grade        VARCHAR(8),
  trades       INT,
  win_rate     DECIMAL(6,2),
  expectancy   DECIMAL(12,2),
  day_pnl      DECIMAL(14,2),
  summary      TEXT,
  metrics_json LONGTEXT,
  lessons_json LONGTEXT,
  created_at   DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_user_day (user_id, day)
)"""


async def _ensure_schema() -> None:
    await db.execute(_DDL, {})
    # provisional flag (2026-07-15): the 15:35 IST intraday run grades on a PARTIAL
    # book (MCX evening trades not yet closed) — it once scored a −₹3.9L day as
    # +₹63k. The 23:35 full-day run is authoritative (provisional=0). Idempotent.
    try:
        col = await db.query_one(
            """SELECT 1 FROM information_schema.columns
                WHERE table_schema=DATABASE() AND table_name='analyst_lessons'
                  AND column_name='provisional'""")
        if not col:
            await db.execute(
                "ALTER TABLE analyst_lessons ADD COLUMN provisional TINYINT NOT NULL DEFAULT 0")
    except Exception:  # noqa: BLE001
        pass


# ── per-trade mistake attribution (deterministic) ───────────────────────

def _entry_hour_ist(entry_time: Any) -> int:
    if not hasattr(entry_time, "hour"):
        return -1
    # stored UTC → IST
    return (entry_time + timedelta(hours=5, minutes=30)).hour


def _side(symbol: str) -> str:
    s = (symbol or "").upper()
    return "CE" if s.endswith("CE") else "PE" if s.endswith("PE") else "?"


# Over-sizing thresholds: a single trade controlling more notional than the whole
# book, OR losing more than this fraction of it, is an over-leverage mistake.
OVERSIZE_NOTIONAL_MULT = 1.0   # notional (qty×entry) > 1× corpus = leveraged beyond the book
OVERSIZE_LOSS_PCT = 0.05       # a single loss > 5% of corpus = position too big


def _tag_mistakes(t: dict[str, Any], corpus: float = 0.0) -> list[str]:
    """Return the list of mistake tags for a LOSING trade."""
    tags: list[str] = []
    side = _side(t["symbol"])
    nchg = t.get("nifty_chg_pct_at_entry")
    nchg = float(nchg) if nchg is not None else None
    reason = (t.get("exit_reason") or "").upper()
    exit_px = float(t.get("exit_price") or 0)

    # 0. Over-sized / over-leveraged — exposure disproportionate to the book.
    # Catches the MCX leverage blunder (₹1.36cr SILVER on a ₹9L corpus = a ₹70k
    # swing on a 0.5% move) that the equity-pattern tags below miss entirely.
    if corpus > 0:
        notional = float(t.get("qty") or 0) * float(t.get("entry_price") or 0)
        loss = abs(float(t.get("pnl") or 0))
        if notional > corpus * OVERSIZE_NOTIONAL_MULT or loss > corpus * OVERSIZE_LOSS_PCT:
            tags.append("over_sized")

    # 1. Counter-trend — fought the index (the −51k mistake of 2026-06-23)
    if nchg is not None:
        if side == "PE" and nchg > TREND_TH:
            tags.append("counter_trend")   # bearish bet on a rising market
        elif side == "CE" and nchg < -TREND_TH:
            tags.append("counter_trend")   # bullish bet on a falling market
    # 2. Stale/zero price artifact — corrupts P&L + circuits, not a real loss
    if exit_px == 0:
        tags.append("stale_zero_price")
    # 3. SL bleed — a full stop-out (the largest loss bucket historically)
    if reason == "SL_HIT":
        tags.append("sl_bleed")
    # 4. Lunch-hour chop — bounce signals with no follow-through midday
    h = _entry_hour_ist(t.get("entry_time"))
    if LUNCH_START <= h < LUNCH_END:
        tags.append("lunch_chop")
    # 5. Forced give-back — winner squared by a reversal/peak-lock/EOD
    if reason in ("INDEX_REVERSAL", "DAY_PEAK_LOCK", "EOD_SQUAREOFF"):
        tags.append("forced_exit")
    return tags or ["other"]


# Each tag → (human label, the concrete guardrail/lesson it implies)
_TAG_LESSON = {
    "over_sized": (
        "Over-sized / over-leveraged positions (exposure >> the book)",
        "Cap a single trade's COST to ≤ funds available (ITB_MCX_MAX_TRADE_COST=₹2L for MCX) and prefer mini/micro contracts; a tiny % move on a huge notional is what blows up the day."),
    "counter_trend": (
        "Counter-trend entries (side fighting the NIFTY trend)",
        "Enforce the don't-fight-index gate (ITB_RELAX_FIGHTS_INDEX=0); never take PE on a >+0.3% day or CE on a <−0.3% day."),
    "stale_zero_price": (
        "Trades marked at a stale/zero arya price",
        "Treat arya ltp<=0 as no-data and fall back to samco3 live, so P&L and circuit-breakers aren't corrupted."),
    "sl_bleed": (
        "Full stop-outs (SL_HIT) — the dominant loss bucket",
        "Add a breakeven stop at +1R and book 50% at target so reversing winners exit flat, not at a full −1R loss."),
    "lunch_chop": (
        "Midday (12:00–14:00 IST) bounce entries with no follow-through",
        "Suppress or raise the conviction bar for new entries 12:00–13:30 IST; concentrate risk in the momentum windows."),
    "forced_exit": (
        "Winners given back via reversal / peak-lock / EOD square-off",
        "Tighten the profit ratchet: once the day is green by a target, stop opening new positions and lock a rising floor."),
    "other": (
        "Uncategorised losers",
        "Review individually — likely stock-specific (gap/news) or IV crush; candidate for a relative-strength + IV filter."),
}


# ── winner attribution + conditional edge (learn what WORKS) ────────────

def _factors(t: dict[str, Any]) -> dict[str, bool]:
    """Boolean setup conditions for a trade — the levers we can choose at
    entry. Conditional win rate over these is the edge map."""
    side = _side(t["symbol"])
    nchg = t.get("nifty_chg_pct_at_entry")
    nchg = float(nchg) if nchg is not None else None
    h = _entry_hour_ist(t.get("entry_time"))
    with_trend = nchg is not None and (
        (side == "CE" and nchg > TREND_TH) or (side == "PE" and nchg < -TREND_TH))
    against_trend = nchg is not None and (
        (side == "PE" and nchg > TREND_TH) or (side == "CE" and nchg < -TREND_TH))
    return {
        "with_trend": with_trend,
        "against_trend": against_trend,
        "trend_neutral": nchg is not None and abs(nchg) <= TREND_TH,
        "momentum_window": (9 <= h < 12) or (13 <= h < 15) and h != -1,
        "lunch_window": LUNCH_START <= h < LUNCH_END,
        "side_CE": side == "CE",
        "side_PE": side == "PE",
    }


def _conditional_edge(rows: list[dict[str, Any]],
                      pnls: list[float]) -> list[dict[str, Any]]:
    """For each setup factor, the win rate + expectancy of trades WHERE it
    holds. This is the agent's map of what to do MORE of (high win rate,
    positive expectancy) and what to stop (low win rate)."""
    buckets: dict[str, list[float]] = defaultdict(list)
    for t, p in zip(rows, pnls):
        for f, on in _factors(t).items():
            if on:
                buckets[f].append(p)
    edge = []
    for f, ps in buckets.items():
        if not ps:
            continue
        w = sum(1 for x in ps if x > 0)
        edge.append({
            "factor": f, "n": len(ps),
            "win_rate": round(w / len(ps) * 100, 1),
            "expectancy": round(sum(ps) / len(ps)),
            "total_pnl": round(sum(ps)),
        })
    # rank by win rate desc — the top rows are the playbook to favour
    return sorted(edge, key=lambda x: (-x["win_rate"], -x["expectancy"]))


_WIN_LESSON = {
    "with_trend": "Trades aligned with the NIFTY trend — the core edge. Bias size and signal-acceptance toward with-trend setups.",
    "momentum_window": "Entries in the momentum windows (09:15–11:30, 13:30–15:00). Concentrate the day's risk here.",
    "side_CE": "Call (bullish) setups in this regime.",
    "side_PE": "Put (bearish) setups in this regime.",
}


# ── day analysis ────────────────────────────────────────────────────────

async def analyze_day(uid: str, day: _date | None = None,
                      strategy_id: int | None = 2,
                      is_final: bool = True) -> dict[str, Any]:
    """Analyse one session, persist the lesson row, return the post-mortem.

    ``is_final`` False marks the row PROVISIONAL — the 15:35 IST intraday run
    grades before the MCX evening session closes, so its P&L is partial and must
    not be treated as the day's authoritative grade (the 23:35 full-day run is)."""
    await _ensure_schema()
    user_id = await users_data.ensure_user(uid)
    if day is None:
        day = datetime.now(IST).date()

    # Learn from the agentic equity sleeve (2) AND the MCX commodity sleeve (3)
    # together, so leverage/sizing mistakes on commodities are attributed too.
    params: dict[str, Any] = {"u": user_id, "d": day.isoformat()}
    if strategy_id == 2:
        where_strat = "AND strategy_id IN (2,3)"
    elif strategy_id is not None:
        where_strat = "AND strategy_id = :sid"
        params["sid"] = strategy_id
    else:
        where_strat = ""
    rows = await db.query(
        f"""SELECT symbol, side, qty, entry_price, exit_price, pnl, exit_reason,
                   nifty_chg_pct_at_entry, entry_time, exit_time
            FROM paper_trades
            WHERE user_id = :u AND DATE(exit_time) = :d {where_strat}
            ORDER BY exit_time""", params)

    # LIVE real-money trades (2026-07-16 parity). The analyst reviewed ONLY the
    # paper book (paper_trades + strategy_id), so real-money losses were never
    # attributed, never became lessons, and never fed expectancy — the one book
    # where mistakes actually cost money was the one it couldn't see. live_positions
    # is its own book (display/opened_at/closed_at), so map it into the same shape
    # and review both together.
    live_rows = await db.query(
        """SELECT display AS symbol, side, qty, entry_price, exit_price, pnl,
                  exit_reason, NULL AS nifty_chg_pct_at_entry,
                  opened_at AS entry_time, closed_at AS exit_time
             FROM live_positions
            WHERE user_id = :u AND status = 'CLOSED' AND pnl IS NOT NULL
              AND DATE(closed_at) = :d
            ORDER BY closed_at""",
        {"u": user_id, "d": day.isoformat()})
    if live_rows:
        rows = list(rows) + list(live_rows)

    # The credit-spread sleeve (2026-07-03): it's the book actually built
    # for the 90%-green-days goal, yet it was invisible to this review —
    # the analyst dissected every option loser while its most reliable
    # winners taught it nothing. Wins are as learnable as losses.
    spread_rows = await db.query(
        """SELECT underlying, type, lots, credit, exit_value, pnl, exit_reason,
                  entry_time, exit_time
           FROM spread_positions
           WHERE user_id = :u AND status = 'CLOSED' AND DATE(exit_time) = :d
           ORDER BY exit_time""", params)

    if not rows and not spread_rows:
        return {"day": day.isoformat(), "trades": 0,
                "summary": "No closed trades this session — nothing to learn."}
    if not rows:
        rows = []

    # ── metrics ──
    pnls = [float(r["pnl"]) for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    n, w, l = len(pnls), len(wins), len(losses)
    win_rate = w / n * 100 if n else 0.0
    avg_w = sum(wins) / w if w else 0.0
    avg_l = sum(losses) / l if l else 0.0
    rr = abs(avg_w / avg_l) if avg_l else 0.0
    day_pnl = sum(pnls)
    expectancy = day_pnl / n if n else 0.0

    by_side = defaultdict(lambda: [0, 0.0])
    by_hour = defaultdict(lambda: [0, 0.0])
    for r, p in zip(rows, pnls):
        s = _side(r["symbol"]); by_side[s][0] += 1; by_side[s][1] += p
        h = _entry_hour_ist(r["entry_time"]); by_hour[h][0] += 1; by_hour[h][1] += p

    # ── attribute every loser ── (corpus drives the over-sizing check)
    from app.repositories import corpus as corpus_data
    corpus_val = float((await corpus_data.get_corpus(uid) or {}).get("current_corpus") or 0)
    tag_n: Counter = Counter()
    tag_pnl: Counter = Counter()
    tag_samples: dict[str, list[str]] = defaultdict(list)
    for r, p in zip(rows, pnls):
        if p >= 0:
            continue
        for tag in _tag_mistakes(r, corpus_val):
            tag_n[tag] += 1
            tag_pnl[tag] += p
            if len(tag_samples[tag]) < 3:
                tag_samples[tag].append(f"{r['symbol']} ({p:+.0f})")

    # ── lessons (deterministic, ranked by ₹ impact) ──
    lessons = []
    for tag, _cnt in sorted(tag_n.items(), key=lambda kv: tag_pnl[kv[0]]):
        label, guardrail = _TAG_LESSON.get(tag, _TAG_LESSON["other"])
        lessons.append({
            "tag": tag,
            "pattern": label,
            "count": tag_n[tag],
            "pnl_impact": round(tag_pnl[tag], 0),
            "samples": tag_samples[tag],
            "guardrail": guardrail,
            "severity": "high" if tag_pnl[tag] <= -5000 else "med" if tag_pnl[tag] <= -1000 else "low",
        })

    # ── attribute every WINNER too (2026-07-03, user directive: "a learning
    # is a learning" — wins must teach as precisely as losses do). Group by
    # the mechanism that banked the money so "do more of this" is concrete.
    _WIN_MECHANISM = {
        "TRAIL_HIT": ("✓ WORKED: trailing stop banked the move", "trailing discipline pays — let the trail do the exit"),
        "TARGET_HIT": ("✓ WORKED: target discipline", "pre-set targets banked it — keep setting them"),
        "PARTIAL_TARGET": ("✓ WORKED: partial profit booking", "banking a tranche at +1R kept the rest riskless"),
        "PROFIT_TAKE": ("✓ WORKED: credit-capture exit (spread sleeve)", "taking 50% of max credit early is the sleeve's engine — repeat"),
        "DAY_PROFIT_LOCK": ("✓ WORKED: day banked at target", "locking the day is how green days become the norm"),
        "DAY_PEAK_LOCK": ("✓ WORKED: peak lock preserved the day", "giving back less beats making more"),
        "EOD_SQUAREOFF": ("✓ WORKED: time exit went out green", "flat by close — no overnight hope trades"),
        "MCX_EOD_SQUAREOFF": ("✓ WORKED: MCX session exit went out green", "flat by commodity close — same rule, later clock"),
    }
    win_n: Counter = Counter()
    win_pnl: Counter = Counter()
    win_samples: dict[str, list[str]] = defaultdict(list)
    for r, p in zip(rows, pnls):
        if p <= 0:
            continue
        reason = r.get("exit_reason") or "other"
        win_n[reason] += 1
        win_pnl[reason] += p
        if len(win_samples[reason]) < 3:
            win_samples[reason].append(f"{r['symbol']} ({p:+.0f})")
    for s in spread_rows:
        p = float(s.get("pnl") or 0)
        if p <= 0:
            continue
        reason = s.get("exit_reason") or "other"
        win_n[reason] += 1
        win_pnl[reason] += p
        if len(win_samples[reason]) < 3:
            win_samples[reason].append(f"{s['underlying']} {s['type']} ({p:+.0f})")
    for reason, _cnt in sorted(win_n.items(), key=lambda kv: -win_pnl[kv[0]]):
        label, guardrail = _WIN_MECHANISM.get(
            reason, (f"✓ WORKED: {reason} exits were profitable", "understand why and repeat"))
        lessons.append({
            "tag": f"win:{reason}", "pattern": label,
            "count": win_n[reason], "pnl_impact": round(win_pnl[reason], 0),
            "samples": win_samples[reason], "guardrail": guardrail,
            "severity": "win",
        })

    # Day-level grade across BOTH books — the 90% goal is measured on how
    # the DAY ends, not on how the option sleeve alone did.
    spread_pnls = [float(s.get("pnl") or 0) for s in spread_rows]
    combined_pnl = day_pnl + sum(spread_pnls)
    combined_n = n + len(spread_pnls)
    combined_wins = w + sum(1 for p in spread_pnls if p > 0)
    combined_expectancy = combined_pnl / combined_n if combined_n else 0.0
    grade = ("A" if combined_expectancy > 500 else "B" if combined_expectancy > 0
             else "C" if combined_expectancy > -500 else "D")

    # conditional edge — win rate by setup factor (learn what WORKS)
    edge = _conditional_edge(rows, pnls)

    metrics = {
        "trades": n, "wins": w, "losses": l, "win_rate": round(win_rate, 1),
        "avg_win": round(avg_w), "avg_loss": round(avg_l), "rr": round(rr, 2),
        "expectancy": round(expectancy), "day_pnl": round(day_pnl),
        "by_side": {k: {"n": v[0], "pnl": round(v[1])} for k, v in by_side.items()},
        "by_hour_ist": {str(k): {"n": v[0], "pnl": round(v[1])} for k, v in sorted(by_hour.items())},
        "edge": edge,
    }
    # Intraday equity path (2026-07-03, user directive): closed-trade stats
    # can't see the +₹27k-at-11:00 → −₹28k-at-close round trip — the single
    # most demoralizing loss shape. Feed the day's PEAK combined P&L and the
    # giveback from it so "we were up big and gave it all back" becomes a
    # first-class, learnable mistake with its own number.
    try:
        _pk = await db.query_one(
            "SELECT peak_total_pnl_today, day_peak_lock_tripped "
            "FROM corpus_accounts WHERE user_id = :u", {"u": user_id})
        peak = float((_pk or {}).get("peak_total_pnl_today") or 0)
        metrics["intraday_peak_pnl"] = round(peak)
        metrics["giveback_from_peak"] = round(peak - day_pnl) if peak > 0 else 0
        metrics["day_peak_lock_tripped"] = bool((_pk or {}).get("day_peak_lock_tripped") or 0)
    except Exception:  # noqa: BLE001
        pass

    # Infrastructure incidents + gate counterfactuals (2026-07-02) — so the
    # post-mortem can tell an outage day from a strategy failure and judge
    # its own gates on what the refused candidates would have done.
    try:
        # EVERY event key the day emitted — not a fixed whitelist (2026-07-16).
        # The old query named 4 keys, so any NEW failure mode was invisible to the
        # post-mortem by construction: the day we shipped a bug that silently
        # blocked orders, the analyst saw a clean day. We cannot learn from what
        # we refuse to look at, so ingest the lot and let the LLM judge relevance.
        inc = await db.query(
            "SELECT event_key, COUNT(*) n FROM push_notification_events "
            "WHERE user_id=:u AND DATE(created_at)=:d GROUP BY event_key",
            {"u": user_id, "d": day.isoformat()})
        metrics["infra_incidents"] = {r["event_key"]: int(r["n"]) for r in inc}
    except Exception:  # noqa: BLE001
        metrics["infra_incidents"] = {}

    # Orders we ATTEMPTED and the broker (or our own gate) refused. A reject is a
    # mistake with a receipt — 3 margin rejects in 1 second on 2026-07-16 was a
    # sizing bug, invisible in P&L because no position was ever opened.
    try:
        rej = await db.query(
            "SELECT COALESCE(NULLIF(TRIM(reason),''), status, 'unknown') r, COUNT(*) n "
            "FROM live_orders WHERE user_id=:u AND DATE(placed_at)=:d AND ok=0 "
            "GROUP BY r ORDER BY n DESC LIMIT 10",
            {"u": user_id, "d": day.isoformat()})
        metrics["order_rejects"] = {str(x["r"])[:120]: int(x["n"]) for x in rej}
    except Exception:  # noqa: BLE001
        metrics["order_rejects"] = {}

    # Guardrail self-checks: a FAILING check means a protection we believe is on
    # is actually a silent no-op — the single most dangerous class of bug here.
    try:
        from . import guardrails as _gr
        _h = await _gr.health_report(uid)
        metrics["guardrail_failures"] = [
            {"check": c.get("name"), "detail": str(c.get("detail"))[:160]}
            for c in (_h.get("checks") or [])
            if str(c.get("status", "")).lower() in ("fail", "warn")
        ][:10]
    except Exception:  # noqa: BLE001
        metrics["guardrail_failures"] = []
    try:
        from app.services import shadow as shadow_svc
        metrics["gate_quality_7d"] = await shadow_svc.gate_report(7)
    except Exception:  # noqa: BLE001
        metrics["gate_quality_7d"] = []

    # Both books + the goal itself in every review (2026-07-03): the spread
    # sleeve's record, the combined day, and the rolling green-day rate vs
    # the 90% target — so every lesson is weighed against the ONE metric
    # this project exists to move.
    metrics["spread_sleeve"] = {
        "trades": len(spread_pnls),
        "wins": sum(1 for p in spread_pnls if p > 0),
        "pnl": round(sum(spread_pnls)),
        "by_exit": {(s.get("exit_reason") or "?"): round(float(s.get("pnl") or 0))
                    for s in spread_rows},
    }
    metrics["combined_day"] = {
        "trades": combined_n, "wins": combined_wins,
        "pnl": round(combined_pnl),
        "green_day": combined_pnl > 0,
        "expectancy": round(combined_expectancy),
    }
    try:
        from app.services import ninety
        board = await ninety.scoreboard(uid, days=20)
        metrics["goal_progress"] = {
            "target_green_rate_pct": 90.0,
            "combined_green_rate_20d": board["sleeves"]["combined"].get("greenRate"),
            "spreads_green_rate_20d": board["sleeves"]["spreads"].get("greenRate"),
            "momentum_green_rate_20d": board["sleeves"]["momentum"].get("greenRate"),
        }
    except Exception:  # noqa: BLE001
        pass

    # "Favour" lessons — the high-win-rate setups to take MORE of. This is the
    # positive half of learning: not just what to avoid, but what to repeat to
    # push the win rate toward the goal.
    for e in edge:
        if e["win_rate"] >= 55 and e["expectancy"] > 0 and e["n"] >= 3:
            label = _WIN_LESSON.get(e["factor"], e["factor"])
            lessons.append({
                "tag": f"favour:{e['factor']}", "pattern": f"✓ WORKS: {label}",
                "count": e["n"], "pnl_impact": e["total_pnl"],
                "samples": [f"{e['win_rate']:.0f}% win, ₹{e['expectancy']}/trade"],
                "guardrail": f"Take MORE of these — {e['win_rate']:.0f}% win rate; "
                             f"raise the conviction bar on everything else.",
                "severity": "favour",
            })

    # deterministic headline (works even if the LLM is down)
    top = lessons[0] if lessons else None
    headline = (
        f"{day.isoformat()}: {n} trades, {win_rate:.0f}% win, R:R {rr:.2f}, "
        f"day P&L ₹{day_pnl:,.0f} (grade {grade}). "
        + (f"Biggest leak: {top['pattern']} — ₹{top['pnl_impact']:,.0f} across "
           f"{top['count']} trades." if top else "Clean session."))

    # ── LLM narrative + extra lessons (optional, graceful) ──
    narrative = await _synthesize(metrics, lessons, day)

    summary = narrative or headline

    await db.execute(
        """INSERT INTO analyst_lessons
             (user_id, day, grade, trades, win_rate, expectancy, day_pnl,
              summary, metrics_json, lessons_json, provisional, created_at)
           VALUES (:u,:d,:g,:t,:wr,:ex,:pnl,:sm,:mj,:lj,:prov,:now)
           ON DUPLICATE KEY UPDATE grade=:g, trades=:t, win_rate=:wr,
             expectancy=:ex, day_pnl=:pnl, summary=:sm, metrics_json=:mj,
             lessons_json=:lj, provisional=:prov, created_at=:now""",
        {"u": user_id, "d": day.isoformat(), "g": grade, "t": n,
         "wr": round(win_rate, 2), "ex": round(expectancy, 2),
         "pnl": round(day_pnl, 2), "sm": summary,
         "mj": json.dumps(metrics, default=str), "lj": json.dumps(lessons, default=str),
         "prov": 0 if is_final else 1,
         "now": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")})

    log.info("analyst_day_done", day=day.isoformat(), trades=n,
             win_rate=round(win_rate, 1), grade=grade, lessons=len(lessons))
    return {"day": day.isoformat(), "grade": grade, "headline": headline,
            "summary": summary, "metrics": metrics, "lessons": lessons}


async def _synthesize(metrics: dict, lessons: list, day: _date) -> str | None:
    """Ask the LLM for a senior-analyst narrative. Returns None on any failure
    so the deterministic headline is used instead."""
    try:
        from app.services import llm
        prior = await active_playbook_text()
        prompt = (
            "You are a senior options trading desk analyst writing a terse, blunt "
            "post-mortem of one paper-trading session for a self-learning auto-trader. "
            "THE DESK'S SINGULAR GOAL: >=90% of trading days must end GREEN "
            "(metrics.goal_progress shows the rolling rate vs that target). Weigh "
            "every observation by whether acting on it raises the probability the "
            "DAY ends green — not by whether it maximizes any single trade.\n"
            "Learn from BOTH sides: identify the biggest controllable mistake AND "
            "the mechanism that made money today (win: lessons) that must be "
            "repeated or scaled. A win unexamined is a lesson wasted. "
            "Be specific and quantitative. 5-7 sentences max.\n"
            "CRITICAL: if metrics.infra_incidents shows risk_layer_down, the "
            "stop/lock system was DOWN part of the session — attribute stop-out "
            "damage to the outage, grade the day as an infrastructure incident, "
            "and do NOT prescribe strategy changes based on those exits. Use "
            "metrics.gate_quality_7d to call out any gate whose refused "
            "candidates mostly won (gate too tight) with numbers.\n"
            "MISTAKES WITHOUT A P&L FOOTPRINT — you MUST examine these every day, "
            "because they are invisible in the trade list and so never get fixed:\n"
            "  * metrics.order_rejects — orders the broker or our own gate refused. "
            "Repeats of one reason are a BUG, not bad luck (e.g. several 'margin "
            "exceeds available' in the same minute = a sizing/funds-check defect). "
            "Name the defect and prescribe the engineering fix, not a strategy tweak.\n"
            "  * metrics.guardrail_failures — a protection we BELIEVE is armed that "
            "is actually a silent no-op. Treat any entry here as the day's most "
            "serious finding even on a green day, and say so plainly.\n"
            "  * metrics.infra_incidents now contains EVERY event the day emitted, "
            "not a fixed list — call out any key that looks like a malfunction, "
            "including ones not described to you here.\n"
            "PEAK GIVEBACK: metrics.intraday_peak_pnl is the day's combined P&L "
            "high-water mark and giveback_from_peak is how much of it was "
            "surrendered by the close. A large positive peak that ends red is "
            "the worst controllable loss shape — if giveback_from_peak exceeds "
            "half the peak, name it explicitly and evaluate whether the "
            "day-profit target / day-peak lock thresholds should be tightened "
            "(they are tunable: DAY_PROFIT_TARGET_INR, DAY_PEAK_*).\n\n"
            f"Session metrics:\n{json.dumps(metrics, indent=2)}\n\n"
            f"Attributed mistakes (ranked by ₹ loss):\n{json.dumps(lessons, indent=2)}\n\n"
            f"Lessons already in the playbook from prior sessions:\n{prior or '(none yet)'}\n\n"
            "Write the post-mortem:")
        text = await llm.llm(prompt, timeout_s=20)
        return (text or "").strip() or None
    except Exception as e:  # noqa: BLE001
        log.info("analyst_llm_skipped", err=str(e))
        return None


# ── the agent's memory (read back for self-iteration + feedback) ─────────

async def active_playbook(uid: str | None = None, days: int = 30,
                          limit: int = 12) -> list[dict[str, Any]]:
    """Accumulated high-severity lessons across recent sessions — deduped by
    tag, ranked by total ₹ impact. This IS the agent's learned memory."""
    await _ensure_schema()
    cutoff = (datetime.now(IST).date() - timedelta(days=days)).isoformat()
    rows = await db.query(
        "SELECT lessons_json FROM analyst_lessons WHERE day >= :c ORDER BY day DESC",
        {"c": cutoff})
    agg: dict[str, dict[str, Any]] = {}
    for r in rows:
        for les in json.loads(r["lessons_json"] or "[]"):
            tag = les["tag"]
            a = agg.setdefault(tag, {"tag": tag, "pattern": les["pattern"],
                                     "guardrail": les["guardrail"],
                                     "count": 0, "pnl_impact": 0.0, "sessions": 0})
            a["count"] += les.get("count", 0)
            a["pnl_impact"] += les.get("pnl_impact", 0)
            a["sessions"] += 1
    out = sorted(agg.values(), key=lambda x: x["pnl_impact"])
    return out[:limit]


# ── #10 Auto-tuning — propose param changes, persist for approval, apply ──
# Allow-list of tunable params with [min, max] guard-rails. The analyst can
# only ever propose within these bounds; nothing else is touchable.
TUNABLES: dict[str, dict[str, Any]] = {
    "EDGE_WINRATE_FLOOR":     {"default": 38.0, "min": 30.0, "max": 55.0, "env": "ITB_EDGE_WINRATE_FLOOR"},
    "BREAKEVEN_TRIGGER_PCT":  {"default": 0.12, "min": 0.06, "max": 0.25, "env": "ITB_BREAKEVEN_TRIGGER_PCT"},
    "RS_FLOOR_PCT":           {"default": 0.30, "min": 0.0,  "max": 1.0,  "env": "ITB_RS_FLOOR_PCT"},
    "MAX_SAME_SIDE":          {"default": 8.0,  "min": 3.0,  "max": 20.0, "env": "ITB_MAX_SAME_SIDE"},
    "MAX_CORRELATED_INDEX_POSITIONS": {"default": 4.0, "min": 1.0, "max": 10.0, "env": "ITB_MAX_CORRELATED_INDEX"},
    "PARTIAL_BOOK_FRACTION":  {"default": 0.5,  "min": 0.25, "max": 0.75, "env": "ITB_PARTIAL_BOOK_FRACTION"},
    # 2026-07-02 batch — the 90%-green-days build-out. Everything the day
    # locks, payoff gates, spread ladder and delta budget read is proposable.
    "DAY_PROFIT_TARGET_INR":  {"default": 25000.0, "min": 0.0, "max": 100000.0, "env": "ITB_DAY_PROFIT_TARGET_INR"},
    "DAY_MAX_LOSS_INR":       {"default": 15000.0, "min": 0.0, "max": 50000.0, "env": "ITB_DAY_MAX_LOSS_INR"},
    "PAYOFF_RATIO_FLOOR":     {"default": 2.0,  "min": 1.0,  "max": 4.0,  "env": "ITB_PAYOFF_RATIO_FLOOR"},
    "EDGE_PROVEN_WINRATE":    {"default": 55.0, "min": 45.0, "max": 70.0, "env": "ITB_EDGE_PROVEN_WINRATE"},
    "EDGE_PROVEN_MIN_N":      {"default": 30.0, "min": 10.0, "max": 200.0, "env": "ITB_EDGE_PROVEN_MIN_N"},
    "SPREAD_LOTS_STEP_WINS":  {"default": 10.0, "min": 3.0,  "max": 30.0, "env": "ITB_SPREAD_LOTS_STEP_WINS"},
    "SPREAD_MAX_LOTS":        {"default": 3.0,  "min": 1.0,  "max": 10.0, "env": "ITB_SPREAD_MAX_LOTS"},
    "DAY_PEAK_ARM_INR":       {"default": 10000.0, "min": 3000.0, "max": 50000.0, "env": "ITB_DAY_PEAK_ARM_INR"},
    "DAY_PEAK_DROP_PCT":      {"default": 40.0, "min": 15.0, "max": 60.0, "env": "ITB_DAY_PEAK_DROP_PCT"},
    "DAY_PEAK_DROP_ABS_INR":  {"default": 15000.0, "min": 5000.0, "max": 40000.0, "env": "ITB_DAY_PEAK_DROP_ABS_INR"},
    "NET_DELTA_BUDGET_INR":   {"default": 100000.0, "min": 20000.0, "max": 500000.0, "env": "ITB_NET_DELTA_BUDGET_INR"},
    "MAX_OPEN_SPREADS":       {"default": 5.0,  "min": 1.0,  "max": 12.0, "env": "ITB_MAX_OPEN_SPREADS"},
}

_TUNE_STORE_DDL = """
CREATE TABLE IF NOT EXISTS system_tuning (
  user_id BIGINT UNSIGNED NOT NULL DEFAULT 0,
  param VARCHAR(64) NOT NULL, value VARCHAR(64), source VARCHAR(32),
  updated_at DATETIME, PRIMARY KEY (user_id, param))"""
# user_id = 0 is the GLOBAL default row; a per-user row (user_id > 0) overrides
# it, so each user's approved tunings apply only to them (2026-07-06)."""
_PROPOSAL_DDL = """
CREATE TABLE IF NOT EXISTS analyst_proposals (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, user_id BIGINT UNSIGNED,
  created_at DATETIME, param VARCHAR(64), current_value VARCHAR(64),
  proposed_value VARCHAR(64), rationale TEXT, expected_impact TEXT,
  status VARCHAR(16) NOT NULL DEFAULT 'pending', PRIMARY KEY (id),
  KEY ix_status (status))"""

_tune_cache: dict[str, dict[str, Any]] = {}   # per-uid: {uid: {at, data}}


async def _ensure_tune_schema() -> None:
    await db.execute(_TUNE_STORE_DDL, {})
    await db.execute(_PROPOSAL_DDL, {})


async def tuned(param: str, default: float | None = None, uid: str | None = None) -> float:
    """Live value of a tunable for a user: their per-user system_tuning row →
    the GLOBAL (user_id=0) row → env → spec default. Approved analyst proposals
    write the store, so a tuning takes effect with no code change. Cached 60s
    per user. Per-user (2026-07-06): each user's own analyst tunings apply only
    to them; unset params fall back to the global default."""
    import os as _os
    spec = TUNABLES.get(param, {})
    dflt = default if default is not None else spec.get("default", 0.0)
    now = datetime.now(IST)
    entry = _tune_cache.setdefault(uid or "__global__", {"at": None, "data": {}})
    if entry["at"] and (now - entry["at"]).total_seconds() < 60:
        store = entry["data"]
    else:
        try:
            await _ensure_tune_schema()
            uid_row = await users_data.ensure_user(uid) if uid else 0
            rows = await db.query(
                "SELECT user_id, param, value FROM system_tuning WHERE user_id IN (0, :u)",
                {"u": uid_row})
            # global (user_id=0) first, then the user's own rows override it
            store = {}
            for r in sorted(rows, key=lambda r: int(r["user_id"])):
                store[r["param"]] = r["value"]
        except Exception:
            store = {}
        entry.update(at=now, data=store)
    if param in store:
        try: return float(store[param])
        except (TypeError, ValueError): pass
    env = _os.getenv(spec.get("env", ""), None) if spec.get("env") else None
    try: return float(env) if env is not None else float(dflt)
    except (TypeError, ValueError): return float(dflt)


_OUTCOME_DDL = """
CREATE TABLE IF NOT EXISTS proposal_outcomes (
  proposal_id BIGINT UNSIGNED NOT NULL, param VARCHAR(64), applied_at DATETIME,
  baseline_exp DECIMAL(12,2), outcome_exp DECIMAL(12,2), effective TINYINT NULL,
  graded_at DATETIME NULL, PRIMARY KEY (proposal_id))"""


async def _expectancy(days: int = 7, strategy_id: int = 2) -> float:
    cutoff = (datetime.now(IST).date() - timedelta(days=days)).isoformat()
    r = await db.query_one(
        "SELECT COUNT(*) n, COALESCE(SUM(pnl),0) p FROM paper_trades "
        "WHERE strategy_id=:s AND DATE(exit_time) >= :c", {"s": strategy_id, "c": cutoff})
    n = int(r["n"] or 0)
    return round(float(r["p"]) / n, 2) if n else 0.0


async def grade_proposals(uid: str | None = None) -> list[dict[str, Any]]:
    """Self-grading (#Theme4): for each applied proposal that's had >=1 session
    to take effect, compare expectancy now vs the baseline at apply time and
    mark it effective/not. This is how the agent learns HOW WELL it learns —
    ineffective changes stop getting re-proposed."""
    await db.execute(_OUTCOME_DDL, {})
    cut = (datetime.now(timezone.utc) - timedelta(hours=18)).strftime("%Y-%m-%d %H:%M:%S")
    rows = await db.query(
        "SELECT * FROM proposal_outcomes WHERE outcome_exp IS NULL AND applied_at <= :c", {"c": cut})
    graded = []
    post = await _expectancy(7)
    for r in rows:
        eff = 1 if post > float(r["baseline_exp"] or 0) else 0
        await db.execute(
            "UPDATE proposal_outcomes SET outcome_exp=:o, effective=:e, graded_at=:t WHERE proposal_id=:i",
            {"o": post, "e": eff, "t": cut, "i": r["proposal_id"]})
        graded.append({"param": r["param"], "baseline_exp": float(r["baseline_exp"] or 0),
                       "outcome_exp": post, "effective": bool(eff)})
    if graded:
        log.info("analyst_graded_proposals", n=len(graded),
                 effective=sum(1 for g in graded if g["effective"]))
    return graded


async def _ineffective_params(days: int = 30) -> set[str]:
    """Params whose last applied change did NOT improve expectancy — don't
    keep re-proposing them."""
    try:
        await db.execute(_OUTCOME_DDL, {})
        rows = await db.query(
            "SELECT param, effective FROM proposal_outcomes WHERE effective IS NOT NULL", {})
        return {r["param"] for r in rows if not r["effective"]}
    except Exception:
        return set()


_DIGEST_DDL = """
CREATE TABLE IF NOT EXISTS analyst_digests (
  day DATE NOT NULL, user_id BIGINT UNSIGNED NOT NULL, trades INT, wins INT,
  pnl DECIMAL(14,2), skipped INT, narrative MEDIUMTEXT, data JSON, created_at DATETIME,
  PRIMARY KEY (day, user_id))"""


async def daily_digest(uid: str, strategy_id: int = 2) -> dict[str, Any]:
    """Self-learning daily journal (#user 2026-06-30): in the analyst's own
    voice — what it LEARNED today and from which trades, what bad setups the
    judge AVOIDED, and what it CHANGED to improve the strategy. Persisted to
    analyst_digests + returned."""
    await db.execute(_DIGEST_DDL, {})
    user_id = await users_data.ensure_user(uid)
    day = datetime.now(IST).date().isoformat()

    # 1. today's trades — agentic equity (2) AND MCX commodity (3) sleeves
    tr = await db.query(
        "SELECT symbol, pnl, exit_reason, entry_time, exchange FROM paper_trades "
        "WHERE strategy_id IN (2,3) AND DATE(exit_time)=:d ORDER BY pnl", {"d": day})
    pnls = [float(t["pnl"]) for t in tr]
    n = len(pnls); wins = sum(1 for p in pnls if p > 0); pnl = round(sum(pnls), 0)
    best = tr[-1] if tr else None; worst = tr[0] if tr else None
    by_reason: dict[str, int] = {}
    for t in tr:
        by_reason[t["exit_reason"] or "?"] = by_reason.get(t["exit_reason"] or "?", 0) + 1
    # split equity vs MCX so the journal speaks to both sleeves
    _mcx = [t for t in tr if (t.get("exchange") or "").upper() == "MCX"]
    _eq = [t for t in tr if (t.get("exchange") or "").upper() != "MCX"]
    by_segment = {
        "equity_options": {"trades": len(_eq), "pnl": round(sum(float(t["pnl"]) for t in _eq), 0)},
        "mcx_commodities": {"trades": len(_mcx), "pnl": round(sum(float(t["pnl"]) for t in _mcx), 0),
                            "symbols": sorted({t["symbol"] for t in _mcx})},
    }
    # Credit-spread sleeve — the 90%-goal book belongs in the journal too.
    _sp = await db.query(
        "SELECT underlying, type, pnl, exit_reason FROM spread_positions "
        "WHERE user_id=:u AND status='CLOSED' AND DATE(exit_time)=:d",
        {"u": user_id, "d": day})
    by_segment["credit_spreads"] = {
        "trades": len(_sp),
        "wins": sum(1 for s in _sp if float(s.get("pnl") or 0) > 0),
        "pnl": round(sum(float(s.get("pnl") or 0) for s in _sp), 0),
        "detail": [f"{s['underlying']} {s['type']} {s['exit_reason']} "
                   f"{float(s['pnl'] or 0):+,.0f}" for s in _sp][:6],
    }

    # 2. what the judge / gates AVOIDED today
    decs = await db.query(
        "SELECT decision, reason_code, reason_text, symbol, side FROM strategy_signals "
        "WHERE user_id=:u AND DATE(fired_at)=:d", {"u": user_id, "d": day})
    # dedupe to DISTINCT setups (symbol+side) — the same signal is re-skipped
    # every 30s tick, so the raw row count is inflated by ~1000×.
    skip_distinct: dict[tuple, str] = {}
    for d in decs:
        if d["decision"] in ("skipped", "rejected"):
            skip_distinct[(d["symbol"], d["side"])] = (d["reason_code"] or d["reason_text"] or "?")[:60]
    skip_reasons: dict[str, int] = {}
    for k in skip_distinct.values():
        skip_reasons[k] = skip_reasons.get(k, 0) + 1
    skipped = skip_distinct  # for the count below
    top_skips = sorted(skip_reasons.items(), key=lambda x: -x[1])[:5]

    # 3. lessons learned + 4. what it changed (proposals / graded)
    lesson_rows = await db.query(
        "SELECT grade, summary, lessons_json FROM analyst_lessons WHERE DATE(created_at)=:d "
        "ORDER BY id DESC LIMIT 3", {"d": day})
    lessons_txt: list[str] = []
    for lr in lesson_rows:
        if lr.get("summary"):
            lessons_txt.append(f"[{lr.get('grade')}] {lr['summary'][:160]}")
        try:
            for x in (json.loads(lr["lessons_json"]) if lr.get("lessons_json") else [])[:5]:
                lessons_txt.append(str(x)[:140])
        except Exception:
            pass
    props = await db.query(
        "SELECT param, current_value, proposed_value, status FROM analyst_proposals "
        "WHERE DATE(created_at)=:d", {"d": day})
    try:
        graded = await db.query(
            "SELECT param, effective FROM proposal_outcomes WHERE DATE(graded_at)=:d", {"d": day})
    except Exception:
        graded = []

    # 4b. Infrastructure incidents (2026-07-02): a day when the risk layer
    # was down must be graded as an OUTAGE, not a strategy failure — on
    # 2026-07-02 the analyst prescribed "add a breakeven stop" while the
    # monitor was crash-looping and the (existing) stop simply never ran.
    # push_notification_events is the durable record of watchdog/lock events.
    try:
        inc = await db.query(
            "SELECT event_key, COUNT(*) n FROM push_notification_events "
            "WHERE user_id=:u AND DATE(created_at)=:d AND event_key IN "
            "('risk_layer_down','risk_layer_recovered','day_peak_lock','day_profit_lock') "
            "GROUP BY event_key", {"u": user_id, "d": day})
        incidents = {r["event_key"]: int(r["n"]) for r in inc}
    except Exception:  # noqa: BLE001
        incidents = {}

    # 4c. Gate counterfactuals (2026-07-02): what the refused candidates
    # WOULD have done. A gate whose refused set wins >50% is blocking
    # winners — evidence for loosening; <40% means it's earning its keep.
    try:
        from app.services import shadow as shadow_svc
        gate_quality = await shadow_svc.gate_report(7)
    except Exception:  # noqa: BLE001
        gate_quality = []

    facts = {
        "trades": n, "wins": wins, "losses": n - wins, "pnl": pnl,
        "best": (best and {"sym": best["symbol"], "pnl": float(best["pnl"]), "why": best["exit_reason"]}),
        "worst": (worst and {"sym": worst["symbol"], "pnl": float(worst["pnl"]), "why": worst["exit_reason"]}),
        "exit_reasons": by_reason, "skipped_count": len(skipped), "top_skips": top_skips,
        "by_segment": by_segment,
        "infra_incidents": incidents,
        "gate_quality_7d": gate_quality,
        "lessons": lessons_txt[:8],
        "proposed": [f"{p['param']} {p['current_value']}→{p['proposed_value']} ({p['status']})" for p in props],
        "graded": [f"{g['param']}: {'helped' if g['effective'] else 'no help'}" for g in graded],
    }

    # 5. LLM narrative — the analyst's own daily journal voice
    narrative = ""
    try:
        from app.services import llm
        prompt = (
            "You are the desk's self-learning trade analyst writing your private end-of-day journal. "
            "Your singular goal is >=90% of trading days ending GREEN — judge everything you "
            "learned today, from winners AND losers, by whether it moves that number. "
            "In FIRST PERSON, <=170 words, three short sections with these exact headers:\n"
            "📓 What I learned today (cite the specific trades/symbols that taught it — cover BOTH the "
            "equity-options sleeve AND the MCX commodity sleeve, see by_segment)\n"
            "🛑 What I refused (the bad setups the judge skipped + why — protecting the book)\n"
            "🔧 What I changed to improve (the tunings I proposed/applied, and any graded as working or not)\n"
            "Be concrete with symbols and ₹ numbers. If nothing happened in a section, say so briefly.\n"
            "IMPORTANT: if infra_incidents contains risk_layer_down, the risk "
            "layer (stops/locks) was DOWN part of the day — attribute stop-out "
            "losses to the OUTAGE, not to strategy flaws, and do NOT derive "
            "strategy lessons from those trades. Use gate_quality_7d (what the "
            "candidates each gate refused WOULD have done) to say whether any "
            "gate is blocking winners (refused win rate >50%) or earning its "
            "keep (<40%).\n\n"
            f"TODAY'S FACTS (JSON):\n{json.dumps(facts, default=str)}")
        narrative = (await llm.llm(prompt, timeout_s=25) or "").strip()
    except Exception as e:  # noqa: BLE001
        log.warning("daily_digest_llm_failed", err=str(e))
        narrative = (f"📓 {n} trades, {wins}W/{n-wins}L, ₹{pnl:,.0f}. "
                     f"🛑 Skipped {len(skipped)} setups. 🔧 {len(props)} tunings proposed. (LLM unavailable.)")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        "INSERT INTO analyst_digests (day,user_id,trades,wins,pnl,skipped,narrative,data,created_at) "
        "VALUES (:d,:u,:t,:w,:p,:sk,:nar,:dat,:now) ON DUPLICATE KEY UPDATE "
        "trades=:t,wins=:w,pnl=:p,skipped=:sk,narrative=:nar,data=:dat,created_at=:now",
        {"d": day, "u": user_id, "t": n, "w": wins, "p": pnl, "sk": len(skipped),
         "nar": narrative, "dat": json.dumps(facts, default=str), "now": now})
    log.info("analyst_daily_digest", day=day, trades=n, skipped=len(skipped), proposals=len(props))
    return {"day": day, **facts, "narrative": narrative}


async def latest_digest(uid: str) -> dict[str, Any] | None:
    try:
        await db.execute(_DIGEST_DDL, {})
        user_id = await users_data.ensure_user(uid)
        return await db.query_one(
            "SELECT day, trades, wins, pnl, skipped, narrative FROM analyst_digests "
            "WHERE user_id=:u ORDER BY day DESC LIMIT 1", {"u": user_id}) or None
    except Exception:
        return None


async def propose_tuning(uid: str | None = None) -> list[dict[str, Any]]:
    """Generate parameter-change proposals from the validated edge map + the
    playbook, each with a rationale and expected impact, and persist them as
    PENDING for the user to approve. Deterministic + bounded — the analyst can
    never apply anything itself; it only recommends within TUNABLES guard-rails."""
    await _ensure_tune_schema()
    user_id = await users_data.ensure_user(uid) if uid else 1
    prof = await edge_profile()
    pb = await active_playbook(uid)
    proposals: list[dict[str, Any]] = []

    # 1. Validated losing buckets just above the floor → raise the edge floor.
    floor = await tuned("EDGE_WINRATE_FLOOR")
    losers = [e for e in prof.values()
              if e.get("validated") is True and floor <= e["win_rate"] < floor + 7 and e["n"] >= 8]
    if losers:
        worst = min(losers, key=lambda x: x["win_rate"])
        newf = min(TUNABLES["EDGE_WINRATE_FLOOR"]["max"], round(worst["win_rate"] + 2))
        if newf > floor:
            proposals.append({
                "param": "EDGE_WINRATE_FLOOR", "current": floor, "proposed": float(newf),
                "rationale": f"'{worst['factor']}' is a validated loser at {worst['win_rate']:.0f}% "
                             f"(train {worst.get('train_wr')}/test {worst.get('test_wr')}) yet still passes the {floor:.0f}% floor.",
                "expected_impact": f"Stops the {worst['n']}+ {worst['factor']} trades that win <{newf}%."})

    # 2. SL-bleed is the dominant leak → tighten the breakeven trigger.
    sl_leak = next((x for x in pb if "SL_HIT" in x["pattern"]), None)
    if sl_leak and sl_leak["pnl_impact"] <= -20000:
        cur = await tuned("BREAKEVEN_TRIGGER_PCT")
        newt = round(max(TUNABLES["BREAKEVEN_TRIGGER_PCT"]["min"], cur - 0.03), 2)
        if newt < cur:
            proposals.append({
                "param": "BREAKEVEN_TRIGGER_PCT", "current": cur, "proposed": newt,
                "rationale": f"Full stop-outs are the #1 leak (₹{sl_leak['pnl_impact']:,.0f} over {sl_leak['sessions']} sessions).",
                "expected_impact": f"Moves the SL to breakeven at +{newt*100:.0f}% (was +{cur*100:.0f}%) — protects more reversing winners."})

    # 3. Gate counterfactuals (2026-07-03) — a gate whose REFUSED candidates
    # mostly won is blocking winners; propose loosening its mapped knob.
    # Only gates with a tunable mapping and a real sample count.
    _GATE_KNOB = {
        # gate name → (param, direction: +1 loosen-up / -1 loosen-down)
        "edge_filter": ("EDGE_WINRATE_FLOOR", -1),
        "payoff_ratio": ("PAYOFF_RATIO_FLOOR", -1),
        "shadow_only": ("EDGE_PROVEN_WINRATE", -1),
        "directional_cap": ("MAX_CORRELATED_INDEX_POSITIONS", +1),
        "max_open_spreads": ("MAX_OPEN_SPREADS", +1),
        "net_delta_budget": ("NET_DELTA_BUDGET_INR", +1),
    }
    try:
        from app.services import shadow as shadow_svc
        for g in await shadow_svc.gate_report(14):
            knob = _GATE_KNOB.get(g["gate"])
            if not knob or g["n"] < 15 or g["refused_win_rate"] <= 55:
                continue
            param, direction = knob
            spec = TUNABLES[param]
            cur = await tuned(param)
            step = (spec["max"] - spec["min"]) * 0.1
            newv = round(min(spec["max"], cur + step) if direction > 0
                         else max(spec["min"], cur - step), 2)
            if newv != cur:
                proposals.append({
                    "param": param, "current": cur, "proposed": newv,
                    "rationale": (f"Gate '{g['gate']}' refused {g['n']} candidates over 14d and "
                                  f"{g['refused_win_rate']:.0f}% of them WOULD have won "
                                  f"(avg {g['avg_pnl_pct']:+.1f}%). It is blocking winners."),
                    "expected_impact": f"Loosens {param} {cur} → {newv}; lets the proven fraction through."})
    except Exception:  # noqa: BLE001
        pass

    # 4. Peak giveback (2026-07-03) — if the last 5 sessions repeatedly gave
    # back >50% of an armed intraday peak, tighten the peak lock's envelope.
    try:
        gb = await db.query_one(
            """SELECT COUNT(*) n FROM analyst_lessons
               WHERE user_id=:u AND day >= CURDATE() - INTERVAL 7 DAY
                 AND JSON_EXTRACT(metrics_json,'$.intraday_peak_pnl') > 5000
                 AND JSON_EXTRACT(metrics_json,'$.giveback_from_peak') >
                     JSON_EXTRACT(metrics_json,'$.intraday_peak_pnl') * 0.5""",
            {"u": user_id})
        if gb and int(gb["n"]) >= 2:
            cur = await tuned("DAY_PEAK_DROP_ABS_INR")
            newv = round(max(TUNABLES["DAY_PEAK_DROP_ABS_INR"]["min"], cur * 0.7))
            if newv < cur:
                proposals.append({
                    "param": "DAY_PEAK_DROP_ABS_INR", "current": cur, "proposed": float(newv),
                    "rationale": f"{int(gb['n'])} of the last 7 sessions surrendered >50% of an armed intraday peak.",
                    "expected_impact": f"Peak lock trips after ₹{newv:,.0f} give-back (was ₹{cur:,.0f}) — banks more of what was earned."})
    except Exception:  # noqa: BLE001
        pass

    # self-grading guard (#Theme4): don't re-propose a param whose last applied
    # change failed to improve expectancy.
    bad = await _ineffective_params()
    proposals = [p for p in proposals if p["param"] not in bad]

    # persist as pending (dedupe same pending param)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for p in proposals:
        await db.execute(
            """INSERT INTO analyst_proposals
                 (user_id, created_at, param, current_value, proposed_value, rationale, expected_impact, status)
               SELECT :u,:t,:pm,:cv,:pv,:r,:ei,'pending' FROM DUAL
               WHERE NOT EXISTS (SELECT 1 FROM analyst_proposals
                   WHERE param=:pm AND status='pending')""",
            {"u": user_id, "t": now, "pm": p["param"], "cv": str(p["current"]),
             "pv": str(p["proposed"]), "r": p["rationale"], "ei": p["expected_impact"]})
    log.info("analyst_proposed_tuning", n=len(proposals),
             params=[p["param"] for p in proposals])
    # Surface pending proposals (2026-07-03) — they used to sit silently in
    # the DB until someone happened to look; now every review that leaves
    # proposals pending pushes a summary so approval isn't the bottleneck.
    if proposals:
        try:
            from app.services import push
            from app.services.user_context import using_uid
            lines = [f"• {p['param']}: {p['current']} → {p['proposed']}" for p in proposals]
            with using_uid(uid or "AB10003"):
                await push.notify({
                    "event": "analyst_proposals_pending",
                    "title": f"🧠 {len(proposals)} tuning proposal(s) await approval",
                    "message": "\n".join(lines)[:900] + "\nApprove/reject in the dashboard.",
                    "priority": 1,
                })
        except Exception:  # noqa: BLE001
            pass
    return proposals


async def list_proposals(status: str = "pending") -> list[dict[str, Any]]:
    await _ensure_tune_schema()
    return await db.query(
        "SELECT * FROM analyst_proposals WHERE status=:s ORDER BY created_at DESC",
        {"s": status})


async def apply_proposal(proposal_id: int, approve: bool = True) -> dict[str, Any]:
    """Approve (and apply) or reject a proposal. On approve, the value is
    written to system_tuning so the live gates pick it up within 60s."""
    await _ensure_tune_schema()
    p = await db.query_one("SELECT * FROM analyst_proposals WHERE id=:i", {"i": proposal_id})
    if not p:
        return {"ok": False, "reason": "not found"}
    if not approve:
        await db.execute("UPDATE analyst_proposals SET status='rejected' WHERE id=:i", {"i": proposal_id})
        return {"ok": True, "status": "rejected"}
    param = p["param"]
    spec = TUNABLES.get(param)
    if not spec:
        return {"ok": False, "reason": f"{param} not tunable"}
    val = max(spec["min"], min(spec["max"], float(p["proposed_value"])))  # clamp to guard-rails
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    # Write the tuning for the SAME user the proposal belongs to (per-user,
    # 2026-07-06). user_id=0 keeps the historical global default behaviour for
    # proposals with no owner.
    tuning_user = int(p.get("user_id") or 0)
    await db.execute(
        """INSERT INTO system_tuning (user_id,param,value,source,updated_at)
           VALUES (:u,:p,:v,'analyst',:t)
           ON DUPLICATE KEY UPDATE value=:v, source='analyst', updated_at=:t""",
        {"u": tuning_user, "p": param, "v": str(val), "t": now})
    await db.execute("UPDATE analyst_proposals SET status='approved' WHERE id=:i", {"i": proposal_id})
    _tune_cache.clear()  # bust ALL per-user caches so it applies now
    # record a baseline so the self-grader (grade_proposals) can later judge if
    # this change actually helped (#Theme4).
    try:
        await db.execute(_OUTCOME_DDL, {})
        base = await _expectancy(7)
        await db.execute(
            "INSERT INTO proposal_outcomes (proposal_id,param,applied_at,baseline_exp) "
            "VALUES (:i,:p,:t,:b) ON DUPLICATE KEY UPDATE applied_at=:t, baseline_exp=:b, "
            "outcome_exp=NULL, effective=NULL, graded_at=NULL",
            {"i": proposal_id, "p": param, "t": now, "b": base})
    except Exception:
        pass
    log.info("analyst_tuning_applied", param=param, value=val)
    return {"ok": True, "status": "approved", "param": param, "value": val}


async def active_playbook_text(uid: str | None = None) -> str:
    pb = await active_playbook(uid)
    return "\n".join(
        f"- {x['pattern']}: cost ₹{x['pnl_impact']:,.0f} over {x['sessions']} "
        f"sessions → {x['guardrail']}" for x in pb)


# ── live edge profile — the agent's learned win-rate-by-setup map, consumed
#    by the entry filter so the strategy only takes high-probability setups. ──
# Per-USER edge caches (keyed by uid; "__global__" for the legacy no-uid path).
# Each user's model/conviction yields a different edge map — never share one.
_EDGE_CACHE: dict[str, dict[str, Any]] = {}


async def edge_profile(uid: str | None = None, days: int = 40,
                       min_n: int = 6) -> dict[str, dict[str, Any]]:
    """Win rate / expectancy per setup factor over the last ``days`` of closed
    trades, keyed by factor, with a WALK-FORWARD ``validated`` flag. Cached
    15 min. This is what the entry filter reads to decide whether a candidate
    sits in a historically winning bucket — and whether that edge generalizes.

    Walk-forward (#9): split the window into an older 60% (train) and recent
    40% (test). A factor's edge is ``validated`` only when both halves agree on
    which side of 50% it sits AND the win-rate gap is within tolerance. This
    stops the live filter from blocking/favouring a setup on a recent fluke."""
    now = datetime.now(IST)
    # Per-user cache + per-user data: each user's own conviction model produces
    # a different edge, so User A's trades must never gate User B (2026-07-06).
    cache = _EDGE_CACHE.setdefault(uid or "__global__", {"at": None, "data": None})
    if (cache["data"] is not None and cache["at"]
            and (now - cache["at"]).total_seconds() < 900):
        return cache["data"]
    await _ensure_schema()
    cutoff = (now.date() - timedelta(days=days)).isoformat()
    if uid:
        user_id = await users_data.ensure_user(uid)
        rows = await db.query(
            "SELECT symbol, nifty_chg_pct_at_entry, entry_time, pnl FROM paper_trades "
            "WHERE user_id = :u AND DATE(exit_time) >= :c ORDER BY exit_time",
            {"u": user_id, "c": cutoff})
    else:  # legacy/global fallback (callers that don't yet pass a uid)
        rows = await db.query(
            "SELECT symbol, nifty_chg_pct_at_entry, entry_time, pnl FROM paper_trades "
            "WHERE strategy_id = 2 AND DATE(exit_time) >= :c ORDER BY exit_time", {"c": cutoff})
    pnls = [float(r["pnl"]) for r in rows]
    prof = {e["factor"]: e for e in _conditional_edge(rows, pnls) if e["n"] >= min_n}

    # walk-forward split → mark which factors generalize
    k = int(len(rows) * 0.6)
    train, test = rows[:k], rows[k:]
    te = {e["factor"]: e for e in _conditional_edge(train, pnls[:k])}
    se = {e["factor"]: e for e in _conditional_edge(test, pnls[k:])}
    for f, e in prof.items():
        t, s = te.get(f), se.get(f)
        if t and s and t["n"] >= 4 and s["n"] >= 4:
            same_side = (t["win_rate"] >= 50) == (s["win_rate"] >= 50)
            e["validated"] = bool(same_side and abs(t["win_rate"] - s["win_rate"]) <= 25)
            e["train_wr"], e["test_wr"] = t["win_rate"], s["win_rate"]
        else:
            e["validated"] = None  # not enough data to validate either way

    cache.update(at=now, data=prof)
    return prof
