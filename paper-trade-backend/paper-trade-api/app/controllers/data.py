"""/api/data/* — admin/dev endpoints for the historical-bar cache."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile
from app.exceptions import ValidationError
from app.services import data_loader

router = APIRouter(prefix="/api/data", tags=["data"])


@router.post("/load")
async def load_bars(payload: dict = Body(...),
                     _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Bulk-load historical OHLCV bars into the cache. Body::

        {
          "symbol":     "RELIANCE",   // upper-cased; NSE assumed
          "timeframe":  "1d",         // 1m | 5m | 15m | 30m | 60m | 1d | 1wk
          "start_date": "2020-01-01",
          "end_date":   "2026-05-13"
        }

    Returns the bar count that ended up in the cache for the requested
    window (existing + newly loaded). Idempotent on (symbol, timeframe, t)
    so re-running is safe.
    """
    symbol = (payload.get("symbol") or "").strip().upper()
    timeframe = (payload.get("timeframe") or "1d").strip()
    start_date = payload.get("start_date")
    end_date = payload.get("end_date")
    if not symbol:
        raise ValidationError("symbol required")
    if not start_date or not end_date:
        raise ValidationError("start_date and end_date required (YYYY-MM-DD)")
    bars = await data_loader.load_yahoo(symbol, timeframe, start_date, end_date)
    inserted = await data_loader.cache_bars(symbol, timeframe, bars)
    return {
        "success": True,
        "symbol": symbol, "timeframe": timeframe,
        "start_date": start_date, "end_date": end_date,
        "bars_fetched": len(bars),
        "bars_cached": inserted,
    }


@router.get("/bars")
async def get_bars(symbol: str, timeframe: str = "1d",
                    start_date: str = "", end_date: str = "",
                    limit: int = 5000,
                    _uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Return cached OHLCV bars for plotting / replay. Window is inclusive."""
    from datetime import datetime, timezone
    from app.database import client as db
    sym = (symbol or "").strip().upper()
    if not sym:
        raise ValidationError("symbol required")
    if not start_date or not end_date:
        raise ValidationError("start_date + end_date required")
    s = datetime.fromisoformat(start_date).replace(tzinfo=timezone.utc)
    e = datetime.fromisoformat(end_date).replace(hour=23, minute=59, second=59,
                                                  tzinfo=timezone.utc)
    rows = await db.query(
        """SELECT t, o, h, l, c, vol FROM candle_history
            WHERE symbol = :sym AND timeframe = :tf
                AND t >= :s AND t <= :e
            ORDER BY t LIMIT :lim""",
        {"sym": sym, "tf": timeframe,
         "s": int(s.timestamp() * 1000), "e": int(e.timestamp() * 1000),
         "lim": int(limit)},
    )
    bars = [{
        "t": int(r["t"]),
        "o": float(r["o"]), "h": float(r["h"]),
        "l": float(r["l"]), "c": float(r["c"]),
        "vol": float(r.get("vol") or 0),
    } for r in rows]
    return {"success": True, "symbol": sym, "timeframe": timeframe,
            "count": len(bars), "bars": bars}


@router.get("/cache-stats")
async def cache_stats(_uid: str = Depends(require_profile)) -> dict[str, Any]:
    from app.database import client as db
    rows = await db.query(
        """SELECT symbol, timeframe, COUNT(*) AS n,
                  MIN(t) AS first_t, MAX(t) AS last_t
            FROM candle_history
            GROUP BY symbol, timeframe
            ORDER BY symbol, timeframe""",
    )
    out = [{
        "symbol": r["symbol"], "timeframe": r["timeframe"],
        "bars": int(r["n"] or 0),
        "first_t": int(r["first_t"] or 0),
        "last_t":  int(r["last_t"]  or 0),
    } for r in rows]
    return {"success": True, "entries": out, "count": len(out)}
