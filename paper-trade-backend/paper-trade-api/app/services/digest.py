"""End-of-day digest — one daily message summarising the day.

Pulls together: live + paper P&L, what the AI LEARNED today (new mistake-ledger
entries), the orchestrator selectivity edge, and tomorrow's watchlist. Sent via
push.notify (Telegram if configured) and returnable for the UI.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data
from app.services import push
from app.services.user_context import using_uid

log = structlog.get_logger("eod_digest")


def _inr(v: float) -> str:
    return f"{'+' if v >= 0 else '−'}₹{abs(v):,.0f}"


async def build(uid: str) -> dict[str, Any]:
    """Assemble the day's digest (data + a ready-to-send text block)."""
    user_id = await users_data.ensure_user(uid)

    live = await db.query_one(
        "SELECT COALESCE(SUM(pnl),0) pnl, COUNT(*) n FROM live_positions "
        "WHERE user_id=:u AND status='CLOSED' AND DATE(closed_at)=CURDATE()", {"u": user_id})
    paper = await db.query_one(
        "SELECT COALESCE(SUM(pnl),0) pnl, COUNT(*) n, "
        "COALESCE(SUM(pnl>0),0) wins FROM paper_trades "
        "WHERE user_id=:u AND DATE(exit_time)=CURDATE()", {"u": user_id})
    lessons = await db.query(
        "SELECT pattern, action, hits, lesson FROM mistake_ledger "
        "WHERE user_id=:u AND active=1 AND DATE(last_seen_at)=CURDATE() "
        "ORDER BY hits DESC LIMIT 5", {"u": user_id})

    live_pnl = float(live["pnl"] or 0); live_n = int(live["n"] or 0)
    paper_pnl = float(paper["pnl"] or 0); paper_n = int(paper["n"] or 0)
    wins = int(paper["wins"] or 0)
    win_rate = round(wins / paper_n * 100) if paper_n else None

    # Orchestrator selectivity edge (best-effort — module may be cold).
    edge = None
    try:
        from app.orchestration import shadow_log
        sb = await shadow_log.scoreboard(uid)
        edge = sb.get("selectivityEdge")
    except Exception:  # noqa: BLE001
        pass

    # Tomorrow's watchlist — top live signals by conviction.
    watch = []
    try:
        from app.services import signals as signals_mod
        payload = await signals_mod.get_signals(uid)
        sigs = sorted((payload.get("signals") or []),
                      key=lambda s: s.get("convictionPct") or 0, reverse=True)
        watch = [f"{s.get('symbol')} ({s.get('convictionPct')}%)"
                 for s in sigs[:3] if s.get("symbol")]
    except Exception:  # noqa: BLE001
        pass

    lines = ["📋 *Green Book — EOD digest*", ""]
    lines.append(f"💰 Paper: {_inr(paper_pnl)} · {paper_n} trades"
                 + (f" · {win_rate}% win" if win_rate is not None else ""))
    if live_n:
        lines.append(f"🔴 Live: {_inr(live_pnl)} · {live_n} closed")
    if lessons:
        lines.append("")
        lines.append("🧠 Learned today:")
        for l in lessons:
            lines.append(f"  • [{l['action']}×{l['hits']}] {l.get('lesson') or l['pattern']}")
    if edge is not None:
        lines.append("")
        lines.append(f"⚖️ Orchestrator selectivity edge: {_inr(float(edge))}")
    if watch:
        lines.append("")
        lines.append("👀 Watchlist tomorrow: " + ", ".join(watch))

    return {
        "text": "\n".join(lines),
        "data": {"livePnl": live_pnl, "liveClosed": live_n, "paperPnl": paper_pnl,
                 "paperTrades": paper_n, "winRatePct": win_rate,
                 "lessonsToday": len(lessons), "selectivityEdge": edge,
                 "watchlist": watch},
    }


async def send(uid: str) -> dict[str, Any]:
    """Build + push the digest (Telegram/log/persist via push.notify)."""
    d = await build(uid)
    with using_uid(uid):
        await push.notify({"event": "eod_digest", "priority": 1,
                           "title": "📋 EOD digest", "message": d["text"]})
    log.info("eod_digest_sent", uid=uid, **{k: d["data"][k] for k in ("paperPnl", "livePnl", "lessonsToday")})
    return d
