"""
Per-symbol intraday spot-price log. Append-only into `spot_history_points`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.database import client as db


async def record(symbol: str, price: float) -> None:
    await db.execute(
        """INSERT INTO spot_history_points (symbol, observed_at, price_value)
           VALUES (:s, :t, :p)""",
        {"s": symbol, "t": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
         "p": float(price)},
    )


async def fetch(symbol: str, limit: int = 500) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT observed_at, price_value FROM spot_history_points
           WHERE symbol = :s ORDER BY observed_at DESC LIMIT :lim""",
        {"s": symbol, "lim": int(limit)},
    )
    out = []
    for r in rows:
        t = r.get("observed_at")
        out.append({
            "t": t.isoformat() if hasattr(t, "isoformat") else t,
            "price": float(r.get("price_value") or 0),
        })
    return list(reversed(out))
