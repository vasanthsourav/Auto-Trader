"""AI portfolio chat (2026-07-07).

A conversational coach over the user's OWN data — win rate, drawdown, edge map,
streaks, today's P&L. Answers "why am I losing on MCX?", "what should I practise?"
in plain English. Education/practice framing — NEVER real-money advice. Grounded
strictly in the user's numbers (all from pnl.py + analyst), so it can't drift.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.services import analyst, llm, pnl, streaks, track_record

log = structlog.get_logger("coach_chat")

_MAX_HISTORY = 6   # keep the prompt bounded


async def _context(uid: str) -> str:
    """Compact snapshot of the user's real performance for grounding."""
    try:
        tr = await track_record.build(uid)
    except Exception:  # noqa: BLE001
        tr = {}
    trades = tr.get("trades", {})
    risk = tr.get("risk", {})
    returns = tr.get("returns", {})
    try:
        prof = await analyst.edge_profile(uid)
    except Exception:  # noqa: BLE001
        prof = {}
    edge = {k: f"{v.get('win_rate', 0):.0f}% ({v.get('n', 0)}n)" for k, v in prof.items()}
    try:
        st = await streaks.streaks(uid)
    except Exception:  # noqa: BLE001
        st = {}
    try:
        today = await pnl.day_total(uid)
    except Exception:  # noqa: BLE001
        today = 0.0

    return (
        f"Win rate: {trades.get('winRatePct', 0)}% over {trades.get('total', 0)} trades. "
        f"Net return: {returns.get('pct', 0)}%. Max drawdown: {risk.get('maxDrawdownPct', 0)}%. "
        f"Profit factor: {trades.get('profitFactor')}. Green/red days: "
        f"{risk.get('greenDays', 0)}/{risk.get('redDays', 0)}. "
        f"Current green streak: {st.get('currentStreak', 0)} (best {st.get('bestStreak', 0)}). "
        f"Today's P&L: {today}. "
        f"Edge map (win% by setup): {edge or 'not enough data yet'}."
    )


async def pre_trade(uid: str, symbol: str, side: str) -> dict[str, Any]:
    """A fast, rule-based 'second opinion' before a MANUAL trade — grounded in
    the user's edge map + time-of-day. No LLM (must be instant). Returns
    {verdict: go|caution|neutral, note, winRate}."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.services import analyst
    try:
        prof = await analyst.edge_profile(uid)
    except Exception:  # noqa: BLE001
        prof = {}

    su = (side or "").upper()
    notes: list[str] = []
    scores: list[float] = []

    key = {"CE": "side_CE", "PE": "side_PE"}.get(su)
    if key and key in prof and int(prof[key].get("n", 0)) >= 8:
        wr = float(prof[key]["win_rate"])
        notes.append(f"You win {wr:.0f}% on {su} setups ({prof[key]['n']} trades)")
        scores.append(wr)

    # lunch lull (12:00–13:00 IST) is a documented low-edge window
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if 12 * 60 <= now.hour * 60 + now.minute < 13 * 60:
        lw = prof.get("lunch_window") or {}
        if int(lw.get("n", 0)) >= 8:
            notes.append(f"It's the lunch lull — your win rate dips to {float(lw['win_rate']):.0f}% here")
            scores.append(float(lw["win_rate"]))

    avg = sum(scores) / len(scores) if scores else None
    verdict = ("caution" if avg is not None and avg < 45
               else "go" if avg is not None and avg >= 55
               else "neutral")
    if not notes:
        notes.append("Not enough history on this setup yet — trade small and log it.")

    return {"verdict": verdict, "note": " · ".join(notes),
            "winRate": round(avg, 1) if avg is not None else None,
            "symbol": symbol, "side": su}


async def answer(uid: str, message: str, history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    message = (message or "").strip()
    if not message:
        return {"answer": "Ask me anything about your trading — e.g. “where am I losing?” or “what should I practise?”"}

    ctx = await _context(uid)
    hist = (history or [])[-_MAX_HISTORY:]
    hist_txt = "\n".join(
        f"{'You' if h.get('role') == 'user' else 'Coach'}: {str(h.get('content', ''))[:300]}"
        for h in hist)

    prompt = (
        "You are Green Book's trading COACH. Answer the student's question about THEIR OWN "
        "paper-trading performance, grounded ONLY in the data below. Be warm, specific and "
        "concise (<=90 words). Point to concrete patterns (setups, time-of-day, with/against "
        "trend) from the edge map. This is practice/education — NEVER tell them to buy or sell "
        "anything with real money, and never invent numbers not in the data. Return STRICT JSON "
        "{\"answer\":\"...\"}.\n\n"
        f"THEIR DATA: {ctx}\n\n"
        f"{('CONVERSATION SO FAR:\n' + hist_txt + '\n\n') if hist_txt else ''}"
        f"QUESTION: {message}\n\nJSON:")

    try:
        out = await llm.llm_json(prompt, timeout_s=15)
        if isinstance(out, dict) and out.get("answer"):
            return {"answer": str(out["answer"])[:900]}
    except Exception as e:  # noqa: BLE001
        log.info("coach_chat_llm_failed", err=str(e)[:80])
    return {"answer": "I couldn't think that through just now — try again in a moment. "
                      "Meanwhile, your edge map on the Edge tab shows where you win and lose."}
