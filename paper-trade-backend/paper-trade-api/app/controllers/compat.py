"""
Frontend-compat routes. The legacy Node API surface had a wider set of
narrow endpoints than the consolidated /api/summary that the Python port
ships with — adding them here as thin wrappers so the existing dashboard
keeps rendering without frontend changes.
"""

from __future__ import annotations

from typing import Any

from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends

from app.dependencies.auth import require_profile, require_uid
from app.exceptions import ValidationError
from config.config_context import config
from app.services import halts as halts_mod
from app.services import index_intel
from app.services import news as news_mod
from app.services import paper_broker
from app.services.user_context import using_uid
from app.repositories import corpus as corpus_data
from app.database import client as db
from app.repositories import positions as positions_data
from app.repositories import users as users_data

router = APIRouter(prefix="/api", tags=["compat"])


@router.get("/goal")
async def goal(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return await corpus_data.get_goal_progress(uid)


@router.get("/corpus")
async def corpus(uid: str = Depends(require_profile)) -> dict[str, Any]:
    c = await corpus_data.get_corpus(uid) or {}
    return {"success": True, **c}


@router.get("/auto/status")
async def auto_status(_uid: str = Depends(require_profile)) -> dict[str, Any]:
    # Auto-trader is always on during the IST entry window — there is no
    # toggle (per user directive 2026-05-08: "up and ready all the time").
    # 30-s cron sweep + immediate fire on signals-regen are scheduled in
    # app/services/scheduler.py.
    return {"success": True, "enabled": True, "mode": "always_on",
            "lastRunAt": None, "nextRunAt": None}


@router.post("/auto/toggle")
async def auto_toggle(_uid: str = Depends(require_profile)) -> dict[str, Any]:
    # No-op — dashboard's "Arm" button is cosmetic now. Returning success so
    # the UI doesn't show an error; the cron is already running.
    return {"success": True, "enabled": True, "mode": "always_on"}


@router.get("/auto/cooldown")
async def auto_cooldown(_uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, "cooldownSec": 0}


@router.get("/halts")
async def halts(uid: str = Depends(require_profile)) -> dict[str, Any]:
    return {"success": True, **(await halts_mod.all_halts(uid))}


@router.get("/news/feed")
async def news_feed(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    return await news_mod.get_feed()


@router.get("/news/impact")
async def news_impact(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, "items": []}


@router.get("/indices/intel")
async def indices_intel(uid: str = Depends(require_profile)) -> dict[str, Any]:
    with using_uid(uid):
        return {"success": True, **(await index_intel.compute_index_intel())}


@router.get("/pnl")
async def pnl(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Realised + unrealised totals — drives the hero P&L pill + the
    P&L card. Frontend reads `realised`, `unrealised`, `total`.

    Reads `paper_positions.unrealised` directly so the value matches the
    per-position cards (single source of truth — the monitor's per-second
    tick is the sole writer).
    """
    c = await corpus_data.get_corpus(uid) or {}
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT COALESCE(SUM(unrealised), 0) AS u
           FROM paper_positions WHERE user_id = :u AND status = 'OPEN'""",
        {"u": user_id},
    )
    unrealised = float((rows[0] if rows else {}).get("u") or 0)
    realised_today = float(c.get("realised_pnl_today") or 0)
    total = realised_today + unrealised
    return {
        "success": True,
        "realised": round(realised_today, 2),
        "unrealised": round(unrealised, 2),
        "total": round(total, 2),
        "realisedToday": round(realised_today, 2),
        "realisedTotal": float(c.get("realised_pnl_total") or 0),
    }


@router.get("/holdings")
async def holdings(uid: str = Depends(require_profile)) -> dict[str, Any]:
    with using_uid(uid):
        positions = await paper_broker.get_positions()
    return {"success": True, "holdings": positions}


@router.get("/orders")
async def orders(uid: str = Depends(require_profile),
                 limit: int = 100) -> dict[str, Any]:
    rows = await positions_data.get_orders(uid, limit=int(limit))
    return {"success": True, "orders": rows}


@router.get("/trades")
async def trades(uid: str = Depends(require_profile),
                 limit: int = 100) -> dict[str, Any]:
    rows = await positions_data.get_history(uid, limit=int(limit))
    return {"success": True, "trades": rows}


@router.get("/journal")
async def journal(uid: str = Depends(require_profile),
                  limit: int = 50) -> dict[str, Any]:
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT trade_key, symbol, side, qty, entry_price, exit_price,
                  pnl, exit_reason, thesis, narrative, entry_time, exit_time,
                  hold_min, pct_move, created_at
           FROM journal_entries
           WHERE user_id = :u
           ORDER BY created_at DESC
           LIMIT :lim""",
        {"u": user_id, "lim": int(limit)},
    )
    entries = []
    for r in rows:
        et = r.get("entry_time"); xt = r.get("exit_time")
        entries.append({
            "id": r.get("trade_key"),
            "symbol": r["symbol"], "side": r["side"], "qty": int(r["qty"]),
            "entry": float(r["entry_price"]), "exitPrice": float(r["exit_price"]),
            "pnl": float(r["pnl"]),
            "exitReason": r.get("exit_reason"),
            "thesis": r.get("thesis"),
            "narrative": r.get("narrative"),
            "entryTime": et.isoformat() if hasattr(et, "isoformat") else et,
            "exitTime":  xt.isoformat() if hasattr(xt, "isoformat") else xt,
            "holdMin": r.get("hold_min"),
            "pctMove": float(r.get("pct_move") or 0) if r.get("pct_move") is not None else None,
        })
    return {"success": True, "entries": entries}


@router.get("/calendar")
async def calendar_list(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    rows = await db.query(
        """SELECT id, event_key, name, event_time, impact, category, source
           FROM calendar_events
           ORDER BY event_time DESC
           LIMIT 200""",
    )
    events = []
    for r in rows:
        et = r.get("event_time")
        events.append({
            "id": r["id"],
            "key": r.get("event_key"),
            "name": r["name"],
            "datetime": et.isoformat() if hasattr(et, "isoformat") else et,
            "impact": r.get("impact"),
            "category": r.get("category"),
            "source": r.get("source"),
        })
    return {"success": True, "events": events}


@router.post("/calendar")
async def calendar_add(payload: dict = Body(...),
                       _uid: str = Depends(require_uid)) -> dict[str, Any]:
    name = (payload.get("name") or "").strip()
    when = payload.get("datetime") or payload.get("eventTime")
    if not name or not when:
        raise ValidationError("name + datetime required")
    impact = (payload.get("impact") or "High")[:64]
    category = (payload.get("category") or "Macro")[:64]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    # Accept ISO; coerce to MySQL DATETIME (UTC).
    dt = str(when).replace("T", " ").replace("Z", "")[:19]
    await db.execute(
        """INSERT INTO calendar_events
             (event_key, name, event_time, impact, category, source, added_at)
           VALUES (:k, :n, :t, :i, :c, 'user', :ts)""",
        {"k": payload.get("key"), "n": name[:512], "t": dt,
         "i": impact, "c": category, "ts": now},
    )
    return {"success": True}


@router.delete("/calendar/{event_id}")
async def calendar_delete(event_id: int,
                          _uid: str = Depends(require_uid)) -> dict[str, Any]:
    await db.execute("DELETE FROM calendar_events WHERE id = :id", {"id": int(event_id)})
    return {"success": True}


@router.get("/alerts")
async def alerts(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, "alerts": []}


@router.get("/risk")
async def risk(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Risk Exposure panel — gross book size, sector split, type split,
    aggregate greeks, concentration warnings."""
    from app.services import risk as risk_mod
    with using_uid(uid):
        positions = await paper_broker.get_positions()
    corpus = await corpus_data.get_corpus(uid) or {}
    corpus_total = float(corpus.get("current_corpus") or 0)

    gross = 0.0
    by_sector: dict[str, float] = {}
    by_type: dict[str, float] = {"CE": 0.0, "PE": 0.0, "EQ": 0.0}
    for p in positions:
        qty = int(p.get("qty") or 0)
        ltp = float(p.get("ltp") or p.get("entry") or 0)
        notional = qty * ltp
        gross += notional
        sym = p.get("symbol") or ""
        is_index = any(sym.startswith(idx)
                       for idx in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"))
        sector = "INDEX" if is_index else "STOCK"
        by_sector[sector] = by_sector.get(sector, 0.0) + notional
        opt_type = "PE" if sym.endswith("PE") else "CE" if sym.endswith("CE") else "EQ"
        by_type[opt_type] += notional

    pct_of_corpus = (gross / corpus_total * 100) if corpus_total > 0 else 0
    warnings: list[dict[str, Any]] = []
    if pct_of_corpus > 200:
        warnings.append({"severity": "high",
                         "text": f"Gross exposure {pct_of_corpus:.0f}% of corpus — over-leveraged"})
    elif pct_of_corpus > 150:
        warnings.append({"severity": "med",
                         "text": f"Gross exposure {pct_of_corpus:.0f}% of corpus — heavy leverage"})
    # Warn when at the configured concurrent-position cap. `<= 0` means
    # the cap is disabled (per entry.py convention) so we skip the
    # warning entirely — no point flagging "at the cap" when there is
    # no cap.
    pos_cap = int(getattr(config.trading, "max_concurrent_positions", 0) or 0)
    if pos_cap > 0 and len(positions) >= pos_cap:
        warnings.append({"severity": "low",
                         "text": f"{len(positions)} concurrent positions — at the cap"})
    # Same-side concentration check.
    if by_type["PE"] > 0 and by_type["CE"] == 0 and len(positions) >= 3:
        warnings.append({"severity": "med",
                         "text": "All positions on the PE side — directional bias unhedged"})
    elif by_type["CE"] > 0 and by_type["PE"] == 0 and len(positions) >= 3:
        warnings.append({"severity": "med",
                         "text": "All positions on the CE side — directional bias unhedged"})

    return {
        "success": True,
        "positionCount": len(positions),
        "gross": round(gross, 2),
        "grossPctOfCorpus": round(pct_of_corpus, 2),
        "bySector": {k: round(v, 2) for k, v in by_sector.items()},
        "byType": {k: round(v, 2) for k, v in by_type.items()},
        "aggregateGreeks": {"delta": 0, "theta": 0},  # greek calc lands later
        "warnings": warnings,
        "dailyFloor": await risk_mod.daily_floor(uid),
        "costCap": await risk_mod.cost_cap(uid),
    }


@router.get("/settings")
async def settings(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, "settings": {}}


@router.get("/audit")
async def audit(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, "events": []}


@router.get("/spot-history")
async def spot_history_route(symbol: str = "NIFTY",
                             limit: int = 200,
                             _uid: str = Depends(require_uid)) -> dict[str, Any]:
    from app.services import spot_history
    return {"success": True, "points": await spot_history.fetch(symbol, limit=int(limit))}


@router.get("/candles")
async def candles_route(symbol: str, resolution: str = "5MIN", mins: int = 120,
                        uid: str = Depends(require_uid)) -> dict[str, Any]:
    """Thin OHLCV feed for standalone strategy components (the agentic-bounce-news
    plugin). Wraps samco3.candles so a portable HTTP consumer pulls the SAME bars
    bounce_detector uses — without embedding the broker session (2026-07-28)."""
    from datetime import datetime, timedelta, timezone
    from app.services import samco3, samco_auth
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=int(mins))
    def _iso(d): return d.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    own = await samco_auth.get_token_for(uid)
    if not own:
        return {"success": False, "symbol": symbol, "error": "no Samco session for uid", "candles": []}
    prev = samco3.current_session()
    samco3.set_session(uid, own)
    try:
        bars = await samco3.candles(symbol, start_iso=_iso(start), end_iso=_iso(end),
                                    resolution=resolution)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "symbol": symbol, "error": str(e)[:160], "candles": []}
    finally:
        samco3.set_session(*prev)
    return {"success": True, "symbol": symbol, "resolution": resolution, "candles": bars}


@router.get("/market-context")
async def market_context(_uid: str = Depends(require_uid)) -> dict[str, Any]:
    return {"success": True, "context": {}}


@router.post("/squareoff-all")
async def squareoff_all_route(uid: str = Depends(require_profile)) -> dict[str, Any]:
    with using_uid(uid):
        return {"success": True, "results": await paper_broker.square_off_all()}


@router.get("/history/csv")
async def history_csv(uid: str = Depends(require_profile)):
    """Stream the closed-trade history as CSV — `Download CSV` button."""
    import csv
    import io
    from fastapi.responses import StreamingResponse

    rows = await positions_data.get_history(uid, limit=10_000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["symbol", "side", "qty", "entry", "exit",
                "pnl", "exit_reason", "entry_time", "exit_time"])
    for t in rows:
        w.writerow([
            t.get("symbol"), t.get("side"), t.get("qty"),
            t.get("entry"), t.get("exitPrice"),
            t.get("pnl"), t.get("exitReason"),
            t.get("entryTime"), t.get("exitTime"),
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="paper-trades.csv"'},
    )
