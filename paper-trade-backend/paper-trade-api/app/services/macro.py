"""
Macro snapshot — Yahoo-Finance-driven global cues (S&P 500, Dow, Nikkei,
DXY, Brent, GIFT-NIFTY). Phase-1 stub returns the most recent persisted
snapshot if any; refresher cron writes to `macro_snapshots`.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("macro")

# Yahoo Finance ticker map.
SYMBOLS = {
    "S&P 500": "^GSPC", "Nasdaq": "^IXIC", "Dow": "^DJI",
    "FTSE 100": "^FTSE", "Nikkei 225": "^N225", "Hang Seng": "^HSI",
    "DXY": "DX-Y.NYB", "Brent": "BZ=F", "Gold": "GC=F",
    "USDINR": "INR=X", "GIFT NIFTY": "^NSEI",
}


async def latest_snapshot() -> dict[str, Any] | None:
    row = await db.query_one(
        """SELECT id, fetched_at, raw_meta FROM macro_snapshots
           ORDER BY fetched_at DESC LIMIT 1""",
    )
    if not row:
        return None
    items = await db.query(
        """SELECT symbol, label, price, change_pct
           FROM macro_items WHERE snapshot_id = :s""",
        {"s": row["id"]},
    )
    fetched = row.get("fetched_at")
    return {
        "fetchedAt": fetched.isoformat() if hasattr(fetched, "isoformat") else fetched,
        "items": [
            {"label": it.get("label"), "ticker": it.get("symbol"),
             "price": float(it.get("price") or 0),
             "changePct": float(it.get("change_pct") or 0)}
            for it in items
        ],
    }


async def refresh_macro() -> dict[str, Any]:
    out: dict[str, Any] = {"items": [], "fetchedAt": datetime.now(timezone.utc).isoformat()}
    base = "https://query1.finance.yahoo.com/v8/finance/chart"
    from app.utils.external_log import make_logged_client
    async with make_logged_client("yahoo-finance", timeout=15.0) as client:
        for label, ticker in SYMBOLS.items():
            try:
                r = await client.get(f"{base}/{ticker}", params={"interval": "1d", "range": "5d"})
                data = r.json()
                result = (data.get("chart", {}).get("result") or [{}])[0]
                meta = result.get("meta", {})
                price = meta.get("regularMarketPrice")
                prev = meta.get("chartPreviousClose")
                if price is None or prev is None:
                    continue
                change_pct = ((price - prev) / prev) * 100 if prev else 0
                out["items"].append({
                    "label": label, "ticker": ticker,
                    "price": price, "prev": prev,
                    "changePct": round(change_pct, 2),
                })
            except Exception as e:
                log.warning("macro_fetch_failed", ticker=ticker, err=str(e))

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO macro_snapshots
             (fetched_at, fetched_count, requested_count, stale, raw_meta)
           VALUES (:t, :fc, :rc, 0, :r)""",
        {"t": now, "fc": len(out["items"]),
         "rc": len(SYMBOLS), "r": json.dumps(out)},
    )
    snap = await db.query_one(
        "SELECT id FROM macro_snapshots WHERE fetched_at = :t ORDER BY id DESC LIMIT 1",
        {"t": now},
    )
    snap_id = snap["id"] if snap else None
    if snap_id:
        for item in out["items"]:
            await db.execute(
                """INSERT INTO macro_items
                     (snapshot_id, symbol, label, price, change_pct, raw_json)
                   VALUES (:s, :sym, :lab, :p, :c, :r)""",
                {"s": snap_id, "sym": item["ticker"], "lab": item["label"],
                 "p": item.get("price"), "c": item.get("changePct"),
                 "r": json.dumps(item)},
            )
    return out
