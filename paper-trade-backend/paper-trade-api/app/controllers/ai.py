"""/api/ai — Claude-powered debrief, pre-market briefing, and anomaly
alerts. Each endpoint pulls live trade state, formats a compact context
block, and asks Haiku-4.5 for a short reply. Results are cached in
memory for a few minutes so the dashboard's auto-refresh doesn't burn
budget.

The brief / debrief style: very short, plain English, no bullet markup
clutter — these are scanned by a stressed trader between ticks, not
read carefully.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import require_profile
from app.database import client as db
from app.repositories import users as users_data
from app.services import llm as llm_mod

router = APIRouter(prefix="/api/ai", tags=["ai"])

IST = ZoneInfo("Asia/Kolkata")

# In-process cache so refreshes within a few minutes don't re-spend on
# the LLM. Keyed by (user_id, endpoint, date). Plenty for a single-user
# dev deploy; if we ever multi-tenant this, move to MySQL.
_cache: dict[tuple[int, str, str], tuple[float, dict[str, Any]]] = {}

DEBRIEF_TTL_S = 600   # 10 min — debrief is point-in-time, refreshable
BRIEFING_TTL_S = 1800  # 30 min — briefing is morning-window
ANOMALY_TTL_S = 60   # 1 min — anomalies must be near-real-time


def _cache_get(key: tuple[int, str, str], ttl: int) -> dict[str, Any] | None:
    hit = _cache.get(key)
    if not hit:
        return None
    if (time.time() - hit[0]) > ttl:
        return None
    return hit[1]


def _cache_put(key: tuple[int, str, str], value: dict[str, Any]) -> None:
    _cache[key] = (time.time(), value)


# ── Debrief ────────────────────────────────────────────────────────────

async def _gather_debrief_context(user_id: int, day_iso: str) -> dict[str, Any]:
    """Pull everything the LLM needs for one day's trading review."""
    trades = await db.query(
        """SELECT symbol, side, qty, entry_price, exit_price, pnl,
                  exit_reason, entry_time, exit_time
             FROM paper_trades
            WHERE user_id = :u AND DATE(exit_time) = :d
            ORDER BY exit_time""",
        {"u": user_id, "d": day_iso},
    )
    open_pos = await db.query(
        """SELECT symbol, side, qty, entry_price, sl, target,
                  trail_active, trail_sl, peak_ltp, sl_pct_effective
             FROM active_trade_monitors
            WHERE user_id = :u AND status = 'OPEN'
            ORDER BY entry_time""",
        {"u": user_id},
    )
    # Simple aggregates
    wins = sum(1 for t in trades if (t["pnl"] or 0) > 0)
    losses = sum(1 for t in trades if (t["pnl"] or 0) < 0)
    total_pnl = sum(float(t["pnl"] or 0) for t in trades)
    by_reason: dict[str, int] = {}
    for t in trades:
        k = (t.get("exit_reason") or "UNKNOWN").upper()
        by_reason[k] = by_reason.get(k, 0) + 1
    return {
        "trades": trades, "open": open_pos,
        "wins": wins, "losses": losses, "totalPnl": total_pnl,
        "exitReasons": by_reason,
    }


def _format_debrief_prompt(day_iso: str, ctx: dict[str, Any]) -> str:
    trades = ctx["trades"]
    open_pos = ctx["open"]
    # Compact trade list — symbol, P&L, exit reason. Keep tokens tight.
    trade_lines = []
    for t in trades:
        pnl = float(t["pnl"] or 0)
        sign = "+" if pnl >= 0 else ""
        trade_lines.append(
            f"  {t['symbol']:<28} {t['side']:<4} qty={t['qty']:>4} "
            f"entry={float(t['entry_price']):.2f} exit={float(t['exit_price']):.2f} "
            f"pnl={sign}{pnl:.0f} reason={(t.get('exit_reason') or '-').upper()}"
        )
    open_lines = []
    for p in open_pos[:15]:
        ltp_note = "trail" if p.get("trail_active") else "base"
        open_lines.append(
            f"  {p['symbol']:<28} {p['side']:<4} qty={p['qty']:>4} "
            f"entry={float(p['entry_price']):.2f} sl={float(p['sl']):.2f} ({ltp_note})"
        )
    trades_block = "\n".join(trade_lines) or "  (none closed today)"
    open_block = "\n".join(open_lines) or "  (no open positions)"
    reasons = ", ".join(f"{k}={v}" for k, v in ctx["exitReasons"].items()) or "—"

    return f"""You are a calm, sharp trading coach reviewing one day of an Indian
options paper-trading desk. Be specific, useful, and brief. Avoid hype,
generic "stay disciplined" platitudes, or restating the numbers.

DATE: {day_iso}
CLOSED TRADES TODAY ({len(trades)} total · {ctx['wins']}W / {ctx['losses']}L · net ₹{ctx['totalPnl']:.0f})
{trades_block}

EXIT REASON MIX: {reasons}

STILL OPEN ({len(open_pos)}):
{open_block}

Write a debrief in this exact JSON shape:
{{
  "headline": "<one sentence, 12 words max, captures the day>",
  "wins": ["<best 1-2 decisions today, very short, name the symbol>"],
  "lessons": ["<1-3 specific lessons from the losses or exit-reason pattern, name the symbol or pattern>"],
  "watch": ["<1-2 things to watch on currently-open positions for next session>"],
  "verdict": "<one short line: was today a good day for this trader, why>"
}}
No commentary outside the JSON."""


@router.get("/debrief")
async def debrief(
    uid: str = Depends(require_profile),
    date: str | None = Query(None, description="IST date YYYY-MM-DD, defaults to today"),
    force: bool = Query(False, description="bypass the in-memory cache"),
) -> dict[str, Any]:
    user_id = await users_data.ensure_user(uid)
    day_iso = date or datetime.now(IST).date().isoformat()
    key = (user_id, "debrief", day_iso)

    if not force:
        cached = _cache_get(key, DEBRIEF_TTL_S)
        if cached:
            return cached

    ctx = await _gather_debrief_context(user_id, day_iso)
    if not ctx["trades"]:
        out = {
            "date": day_iso, "cached": False, "empty": True,
            "summary": {
                "headline": "No closed trades yet today.",
                "wins": [], "lessons": [], "watch": [],
                "verdict": "Come back after the market closes for a real debrief.",
            },
        }
        _cache_put(key, out)
        return out

    prompt = _format_debrief_prompt(day_iso, ctx)
    try:
        # model omitted → llm.py picks up config.llm.default_model
        # (xai/grok-4-fast-non-reasoning as of 2026-06-01 — central swap).
        summary = await llm_mod.llm_json(prompt, timeout_s=20)
    except Exception as e:
        return {
            "date": day_iso, "cached": False, "error": str(e),
            "summary": None,
            "stats": {
                "trades": len(ctx["trades"]), "wins": ctx["wins"],
                "losses": ctx["losses"], "totalPnl": ctx["totalPnl"],
                "exitReasons": ctx["exitReasons"],
            },
        }
    out = {
        "date": day_iso, "cached": False, "empty": False,
        "summary": summary,
        "stats": {
            "trades": len(ctx["trades"]), "wins": ctx["wins"],
            "losses": ctx["losses"], "totalPnl": ctx["totalPnl"],
            "exitReasons": ctx["exitReasons"],
        },
    }
    _cache_put(key, out)
    return out


# ── Pre-market briefing ────────────────────────────────────────────────

async def _gather_briefing_context(user_id: int) -> dict[str, Any]:
    """Yesterday's P&L + top signals in the cache + open exposure."""
    yday_iso = (datetime.now(IST).date() - timedelta(days=1)).isoformat()
    yday_trades = await db.query(
        """SELECT COUNT(*) AS n, SUM(pnl) AS pnl,
                  SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins
             FROM paper_trades
            WHERE user_id = :u AND DATE(exit_time) = :d""",
        {"u": user_id, "d": yday_iso},
    )
    yday = yday_trades[0] if yday_trades else {"n": 0, "pnl": 0, "wins": 0}

    open_count_row = await db.query(
        """SELECT COUNT(*) AS n
             FROM active_trade_monitors
            WHERE user_id = :u AND status = 'OPEN'""",
        {"u": user_id},
    )
    open_count = int(open_count_row[0]["n"]) if open_count_row else 0

    # Top signals from cache (highest convictionPct).
    sigs_row = await db.query(
        "SELECT raw_json FROM signals_cache WHERE user_id = :u LIMIT 1",
        {"u": user_id},
    )
    top_signals: list[dict[str, Any]] = []
    if sigs_row:
        try:
            payload = json.loads(sigs_row[0]["raw_json"])
            sigs = sorted(
                payload.get("signals") or [],
                key=lambda s: -(s.get("convictionPct") or 0),
            )
            for s in sigs[:6]:
                top_signals.append({
                    "symbol": s.get("symbol"),
                    "side": s.get("side"),
                    "convictionPct": s.get("convictionPct"),
                    "optionSymbol": s.get("optionSymbol"),
                })
        except Exception:
            pass
    return {
        "yesterday": {
            "trades": int(yday.get("n") or 0),
            "pnl": float(yday.get("pnl") or 0),
            "wins": int(yday.get("wins") or 0),
        },
        "openCount": open_count,
        "topSignals": top_signals,
    }


def _format_briefing_prompt(ctx: dict[str, Any]) -> str:
    y = ctx["yesterday"]
    sig_lines = "\n".join(
        f"  {s['symbol']:<14} {s['side']:<3} conviction={s['convictionPct']}%"
        for s in ctx["topSignals"]
    ) or "  (no fresh signals)"
    return f"""You are a calm, sharp Indian-markets briefing writer for an options
paper-trading desk. The user is about to start their session. Be brief,
specific, and skip filler.

YESTERDAY: {y['trades']} closed trades · net ₹{y['pnl']:.0f} · {y['wins']} wins
OPEN POSITIONS CARRIED IN: {ctx['openCount']}

TOP SIGNALS IN CACHE RIGHT NOW (sorted by conviction):
{sig_lines}

Write the briefing in this exact JSON:
{{
  "headline": "<one sentence framing today, 14 words max>",
  "focus": ["<2-3 specific names or themes to watch, 1 short clause each>"],
  "risks": ["<1-2 things that could go wrong today, specific>"],
  "thought": "<one short line of judgment — what to lean into, or what to sit out>"
}}
No prose outside the JSON."""


@router.get("/briefing")
async def briefing(
    uid: str = Depends(require_profile),
    force: bool = Query(False),
) -> dict[str, Any]:
    user_id = await users_data.ensure_user(uid)
    day_iso = datetime.now(IST).date().isoformat()
    key = (user_id, "briefing", day_iso)
    if not force:
        cached = _cache_get(key, BRIEFING_TTL_S)
        if cached:
            return cached

    ctx = await _gather_briefing_context(user_id)
    prompt = _format_briefing_prompt(ctx)
    try:
        summary = await llm_mod.llm_json(prompt, timeout_s=15)
    except Exception as e:
        return {"date": day_iso, "error": str(e), "summary": None, "context": ctx}
    out = {"date": day_iso, "summary": summary, "context": ctx, "cached": False}
    _cache_put(key, out)
    return out


# ── Anomaly alerts ─────────────────────────────────────────────────────

async def _detect_anomalies(user_id: int, lookback_min: int) -> list[dict[str, Any]]:
    """Heuristic anomaly checks — fast, no LLM. Surfaces the kinds of
    "something feels off" patterns a busy trader misses."""
    cutoff = (datetime.utcnow() - timedelta(minutes=lookback_min)).strftime("%Y-%m-%d %H:%M:%S")
    rows = await db.query(
        """SELECT symbol, pnl, exit_reason, exit_time
             FROM paper_trades
            WHERE user_id = :u AND exit_time >= :c
            ORDER BY exit_time""",
        {"u": user_id, "c": cutoff},
    )
    out: list[dict[str, Any]] = []
    if not rows:
        return out

    # 1) SL cascade: ≥4 SL hits in the window.
    sl_hits = [r for r in rows if (r.get("exit_reason") or "").upper() == "SL_HIT"]
    if len(sl_hits) >= 4:
        out.append({
            "severity": "high", "kind": "sl_cascade",
            "text": f"{len(sl_hits)} SL hits in the last {lookback_min} min — consider pausing the auto-trader and reviewing the regime.",
        })

    # 2) Loss streak: ≥5 consecutive losing trades, regardless of reason.
    streak = 0
    for r in reversed(rows):
        if (r.get("pnl") or 0) < 0:
            streak += 1
        else:
            break
    if streak >= 5:
        out.append({
            "severity": "high", "kind": "loss_streak",
            "text": f"{streak} losing trades in a row — circuit-breaker territory, take a breath.",
        })

    # 3) One-sided book: all recent exits same side (CE or PE in symbol).
    sides = {("CE" if (r["symbol"] or "").endswith("CE") else "PE" if (r["symbol"] or "").endswith("PE") else "?") for r in rows}
    if len(rows) >= 6 and sides == {"PE"}:
        out.append({
            "severity": "med", "kind": "one_sided_book",
            "text": "All recent exits were PE — the book is leaning very bearish. Check that your regime read still holds.",
        })
    elif len(rows) >= 6 and sides == {"CE"}:
        out.append({
            "severity": "med", "kind": "one_sided_book",
            "text": "All recent exits were CE — the book is leaning very bullish. Check that your regime read still holds.",
        })

    # 4) Big single-trade loss: any one trade > 3% of the day's gross.
    biggest_loss = min(rows, key=lambda r: float(r.get("pnl") or 0))
    if float(biggest_loss.get("pnl") or 0) < -3000:
        out.append({
            "severity": "med", "kind": "big_loss",
            "text": f"{biggest_loss['symbol']} closed at ₹{float(biggest_loss['pnl']):.0f} — that single trade is doing heavy lifting on the downside.",
        })

    return out


@router.get("/anomalies")
async def anomalies(
    uid: str = Depends(require_profile),
    lookback_min: int = Query(30, ge=5, le=240),
) -> dict[str, Any]:
    user_id = await users_data.ensure_user(uid)
    day_iso = datetime.now(IST).date().isoformat()
    key = (user_id, f"anomalies-{lookback_min}", day_iso)
    cached = _cache_get(key, ANOMALY_TTL_S)
    if cached:
        return cached
    items = await _detect_anomalies(user_id, lookback_min)
    out = {
        "lookbackMin": lookback_min,
        "count": len(items),
        "items": items,
        "checkedAt": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    _cache_put(key, out)
    return out
