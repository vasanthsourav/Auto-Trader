"""Discipline leaderboard (2026-07-07, idea #4).

Ranks traders on a DISCIPLINE score — risk control + consistency + edge —
NOT raw P&L. This is deliberate and on-brand: a gambler with huge swings
should rank BELOW a steady, low-drawdown trader even if their rupee number
is bigger. It rewards the behaviour we want to teach, the inverse of the
returns-chasing leaderboards elsewhere.

Other traders are shown anonymised (a stable handle derived from their uid);
the caller is marked and always included if they qualify.
"""
from __future__ import annotations

import hashlib
from typing import Any

import structlog

from app.repositories import users as users_data
from app.services import track_record as track_record_mod

log = structlog.get_logger("leaderboard")

_MIN_TRADES = 10          # need a real sample before ranking
_DD_CEIL = 30.0           # drawdown at/above this scores 0 on risk control


def _handle(uid: str) -> str:
    h = hashlib.sha256(uid.encode()).hexdigest()[:4].upper()
    return f"Trader {h}"


def _score(tr: dict[str, Any]) -> dict[str, float]:
    risk = tr.get("risk", {})
    trades = tr.get("trades", {})
    dd = float(risk.get("maxDrawdownPct") or 0.0)
    green = int(risk.get("greenDays") or 0)
    red = int(risk.get("redDays") or 0)
    wr = float(trades.get("winRatePct") or 0.0)
    pf = trades.get("profitFactor")
    pf = float(pf) if pf else 0.0

    risk_control = max(0.0, 1.0 - min(dd / _DD_CEIL, 1.0))   # low drawdown → high
    consistency = green / max(1, green + red)                 # green-day ratio
    edge = min(pf / 2.0, 1.0) if pf else (wr / 100.0)         # profit factor 2+ → 1

    score = round(100.0 * (0.40 * risk_control + 0.30 * consistency + 0.30 * edge), 1)
    return {"score": score, "riskControl": round(risk_control * 100, 0),
            "consistency": round(consistency * 100, 0), "drawdownPct": round(dd, 1),
            "winRatePct": round(wr, 1)}


async def leaderboard(current_uid: str, limit: int = 20) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for uid in await users_data.list_users():
        try:
            if not await users_data.is_onboarded(uid):
                continue
            tr = await track_record_mod.build(uid)
            if int(tr.get("trades", {}).get("total") or 0) < _MIN_TRADES:
                continue
            s = _score(tr)
            me = uid.upper() == current_uid.upper()
            rows.append({
                "handle": "You" if me else _handle(uid),
                "isMe": me,
                "trades": int(tr["trades"]["total"]),
                **s,
            })
        except Exception as e:  # noqa: BLE001 — one bad user never breaks the board
            log.info("leaderboard_user_skipped", uid=uid, err=str(e)[:80])

    rows.sort(key=lambda r: -r["score"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1

    me_row = next((r for r in rows if r["isMe"]), None)
    return {
        "basis": "Ranked on discipline — risk control, consistency and edge. "
                 "Not on raw returns.",
        "you": me_row,
        "total": len(rows),
        "top": rows[:limit],
    }
