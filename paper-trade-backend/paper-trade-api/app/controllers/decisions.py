"""GET /api/decisions — why each candidate was taken or refused, for one day."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.database import client as db
from app.dependencies.auth import require_profile
from app.exceptions import ValidationError
from app.repositories import users as users_data
from app.services import decision_trace

router = APIRouter(prefix="/api", tags=["decisions"])
IST = timezone(timedelta(hours=5, minutes=30))


@router.get("/decisions")
async def decisions(day: str | None = Query(None, description="YYYY-MM-DD (IST); default today"),
                    uid: str = Depends(require_profile)) -> dict[str, Any]:
    d = day or datetime.now(IST).date().isoformat()
    try:
        datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        raise ValidationError("day must be YYYY-MM-DD")
    user_id = await users_data.ensure_user(uid)
    shadow = await db.query(
        """SELECT option_sym, underlying, side, conviction, regime, nifty_chg, taken, gate,
                  status, exit_reason, win, pnl_pct, news_sources,
                  DATE_FORMAT(created_at + INTERVAL 330 MINUTE, '%H:%i') AS time
           FROM shadow_trades WHERE user_id = :u AND day = :d ORDER BY created_at""",
        {"u": user_id, "d": d})
    sig_rows = await db.query(
        """SELECT symbol, decision, reason_code, reason_text FROM strategy_signals
           WHERE user_id = :u AND fired_at >= :a - INTERVAL 330 MINUTE
             AND fired_at < :b - INTERVAL 330 MINUTE ORDER BY fired_at""",
        {"u": user_id, "a": f"{d} 00:00:00", "b": f"{d} 23:59:59"})
    reasons = {str(r["symbol"]): r for r in sig_rows}           # latest decision wins
    trades = await db.query(
        """SELECT symbol, entry_price, exit_price, pnl, exit_reason, generator, meta_json
           FROM paper_trades WHERE user_id = :u
             AND entry_time >= :a - INTERVAL 330 MINUTE AND entry_time < :b - INTERVAL 330 MINUTE
           ORDER BY entry_time""",
        {"u": user_id, "a": f"{d} 00:00:00", "b": f"{d} 23:59:59"})
    open_pos = await db.query(
        """SELECT symbol, entry_price, ltp, unrealised, generator, meta_json
           FROM paper_positions WHERE user_id = :u AND status = 'OPEN'""", {"u": user_id})
    return {"success": True, "day": d, **decision_trace.build(shadow, reasons, trades, open_pos)}
