"""/api/health-agent — the tester/watchdog agent's live report. Aggregates
liveness, streaming, session, execution, subsystem and truth-layer checks into
one "is Green Book working?" answer. Built 2026-07-20 (user request).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies.auth import require_uid
from app.services import health_agent

router = APIRouter(prefix="/api/health-agent", tags=["health-agent"])


@router.get("")
async def report(book: str = "paper", persist: int = 0, heal: int = 0,
                 uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Full health report. `book` selects the execution wallet context; `persist=1`
    stores the snapshot to history; `heal=1` runs the SAFE self-healing hooks and
    returns the actions taken (the scheduled sweep does both automatically)."""
    _book = "live" if (book or "").lower() == "live" else "paper"
    rep = await (health_agent.record(uid, _book) if persist else health_agent.run(uid, _book))
    if heal:
        rep = {**rep, "healActions": await health_agent.heal(uid, rep, _book)}
    return {"success": True, **rep}


@router.get("/history")
async def history(limit: int = 50, uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Recent stored health snapshots (newest first) — the trend + when-it-broke."""
    rows = await health_agent.history(uid, min(max(int(limit), 1), 200))
    return {"success": True, "history": rows, "count": len(rows)}
