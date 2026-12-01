"""Streaks & goals (2026-07-07, idea #7).

Habit-formation from the canonical daily P&L: consecutive profitable days, the
best run on record, consistency, and a simple streak goal. Small, motivational,
on-brand for the discipline story — reuses pnl.closed_pnl_by_day so the numbers
can never drift from the track record.
"""
from __future__ import annotations

from typing import Any

from app.services import pnl

_GOAL = 5   # target green-day streak


async def streaks(uid: str) -> dict[str, Any]:
    days = await pnl.closed_pnl_by_day(uid)   # ascending by date; {date,pnl,trades,wins}

    # current streak of consecutive profitable days, counting back from today
    current = 0
    for d in reversed(days):
        if d["pnl"] > 0:
            current += 1
        else:
            break

    # best historical run of profitable days
    best = run = 0
    for d in days:
        if d["pnl"] > 0:
            run += 1
            best = max(best, run)
        else:
            run = 0

    total = len(days)
    green = sum(1 for d in days if d["pnl"] > 0)

    if current >= _GOAL:
        msg = f"🔥 {current}-day green streak — you're on fire. Keep the discipline."
    elif current > 0:
        msg = f"{current} green day{'s' if current != 1 else ''} in a row — {_GOAL - current} more to hit your streak goal."
    elif total == 0:
        msg = "No closed days yet — your streak starts with your first green day."
    else:
        msg = "Streak reset — a green day today starts a fresh run."

    return {
        "currentStreak": current,
        "bestStreak": best,
        "greenDays": green,
        "tradingDays": total,
        "consistencyPct": round(green / total * 100, 1) if total else 0.0,
        "goal": _GOAL,
        "goalProgress": min(current, _GOAL),
        "message": msg,
    }
