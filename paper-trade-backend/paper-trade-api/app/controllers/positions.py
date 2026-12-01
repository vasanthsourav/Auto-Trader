"""/api/positions — open paper positions + today's closed exits + scaling."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Depends

from app.database import client as db
from app.dependencies.auth import require_profile
from app.exceptions import AppError, ValidationError
from app.repositories import users as users_data
from app.services import paper_broker
from app.services.user_context import using_uid

router = APIRouter(prefix="/api", tags=["positions"])

import structlog

log = structlog.get_logger("positions")

IST = ZoneInfo("Asia/Kolkata")


async def _todays_closed(uid: str) -> list[dict[str, Any]]:
    """Today's closed paper_trades flattened into position-shape with qty=0
    so the dashboard's CLOSED tab + count badge work without a second call."""
    user_id = await users_data.ensure_user(uid)
    today_ist = datetime.now(IST).date().isoformat()
    rows = await db.query(
        """SELECT trade_key, symbol, exchange, product, side, qty, lot_size,
                  entry_price, exit_price, pnl, exit_reason,
                  entry_time, exit_time
           FROM paper_trades
           WHERE user_id = :u AND DATE(exit_time) = :d
           ORDER BY exit_time DESC""",
        {"u": user_id, "d": today_ist},
    )
    out = []
    for r in rows:
        et = r.get("entry_time"); xt = r.get("exit_time")
        _lot = int(r["lot_size"]) if r.get("lot_size") else None
        _lots = (int(r["qty"]) // _lot) if _lot else None
        out.append({
            "id": r.get("trade_key"),
            "symbol": r["symbol"],
            "exchange": r.get("exchange", "NFO"),
            "product": r.get("product", "MIS"),
            "side": r["side"],
            # qty=0 is the FE's signal that this card is a CLOSED row
            "qty": 0,
            "openQty": int(r["qty"]),
            # Lot fields (2026-08-04). `lot_size` was missing from the SELECT
            # above, so the CLOSED tab received lotSize=undefined and rendered a
            # bare quantity with no lot context — the same complaint that was
            # already fixed for OPEN positions, surfacing again one table over
            # because the two tabs are fed by DIFFERENT queries.
            #
            # `partiallyBooked` marks a row whose qty is not a whole multiple of
            # the lot: the partial-target rule banks half the position, so a
            # 650-lot HDFCBANK closes as 325. Without this the number looks wrong
            # rather than half-booked.
            "lotSize": _lot,
            "lots": _lots,
            "partiallyBooked": bool(_lot and int(r["qty"]) % _lot != 0),
            "lotFraction": round(int(r["qty"]) / _lot, 3) if _lot else None,
            "entry": float(r["entry_price"]),
            "exitPrice": float(r["exit_price"]),
            "ltp": float(r["exit_price"]),
            "realised": float(r["pnl"]),
            "pnl": float(r["pnl"]),
            "unrealised": 0,
            "exitReason": r.get("exit_reason"),
            "status": "CLOSED",
            "entryTime": et.isoformat() if hasattr(et, "isoformat") else et,
            "exitTime":  xt.isoformat() if hasattr(xt, "isoformat") else xt,
        })
    return out


@router.get("/positions")
async def get_positions(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Open positions + today's closed (qty=0). The monitor's per-second
    tick is the sole writer of `ltp` + `unrealised` on paper_positions, so
    reading here keeps the per-position cards consistent with `/api/pnl`."""
    with using_uid(uid):
        open_list = await paper_broker.get_positions()
        cash = await paper_broker.get_available_cash()
    closed = await _todays_closed(uid)
    # News-flip alerts: counter-direction news on the held underlying.
    # Read-only, surfaces inline on each position card; no auto-exit.
    flip_alerts: list[dict[str, Any]] = []
    try:
        from app.services import news_flip
        with using_uid(uid):
            flip_alerts = await news_flip.detect_for_uid(uid)
    except Exception:  # noqa: BLE001 — non-fatal; positions still serve
        flip_alerts = []
    return {"success": True,
            "positions": open_list + closed,
            "cash": cash,
            "newsFlipAlerts": flip_alerts}


@router.get("/positions/advice")
async def positions_advice(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Per-open-position verdict (HOLD / TRIM / EXIT) with the reasons behind it.

    Deliberately NOT gated on the `managed_ai` add-on, unlike `/positions/explain`.
    63% of closed live positions were exited by hand outside the system; users
    override what they can't see a reason for, so paywalling the reason is the
    one thing guaranteed to keep that happening. This endpoint costs nothing to
    serve — the advisory is fully deterministic, no model call.
    """
    with using_uid(uid):
        open_list = await paper_broker.get_positions()
        # REAL positions too (2026-08-06, user request). This endpoint read the
        # PAPER book only, so live trades — the ones with actual money on them —
        # showed no verdict and no reason. That is backwards: the note above
        # says users override what they cannot see a reason for, and it is real
        # money they override. live_positions already carries `why` (the entry
        # rationale) and the stop/target the monitor is managing to; mapped here
        # into the shape the advisor expects, with `book` marking the origin.
        try:
            from app.live_sleeve import book as _lbook
            for lp in await _lbook.open_live_positions(uid):
                open_list.append({
                    "id": lp.get("id"),
                    "symbol": lp.get("sym") or lp.get("display"),
                    "displaySymbol": lp.get("display") or lp.get("sym"),
                    "side": lp.get("side"),
                    "qty": lp.get("qty"),
                    "exchange": lp.get("exchange"),
                    "entry": lp.get("entry_price"),
                    "ltp": lp.get("ltp") or lp.get("entry_price"),
                    "sl": lp.get("stop_price") or lp.get("sl"),
                    "target": lp.get("target"),
                    "thesis": lp.get("why"),
                    "entryTime": lp.get("opened_at"),
                    "status": lp.get("status") or "OPEN",
                    "generator": "live",
                    "book": "live",
                })
        except Exception as e:  # noqa: BLE001 — never fail the panel on the live read
            log.warning("advice_live_merge_failed", err=str(e)[:120])
        from app.services import position_advice
        items = await position_advice.advise_all(open_list)
        # History is written only when a verdict CHANGES — see persist_changes.
        # Fire-and-forget: a failed write must never fail the panel.
        await position_advice.persist_changes(uid, open_list, items)
    return {"success": True, "advice": items}


@router.get("/positions/research")
async def positions_research(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """AI narrative + news bearing for open positions — enrichment only.

    A SEPARATE endpoint from /positions/advice on purpose. The advice panel
    polls every 3 seconds; wiring a model call into that path would bill the
    user's AI budget several hundred times an hour to regenerate an unchanged
    paragraph. The UI calls this on a slow timer, and the service caches on
    (positionId, verdict) so it only really re-runs when the verdict changes.

    Degrades to an empty list — no AI key, exhausted budget, news outage — and
    the deterministic advisory stands on its own.
    """
    with using_uid(uid):
        open_list = await paper_broker.get_positions()
        from app.services import position_advice, position_research
        adv = await position_advice.advise_all(open_list)
        items = await position_research.research_all(open_list, adv)
    return {"success": True, "research": items}


# AI "why this trade" — cached per position (the entry reason never changes).
_EXPLAIN_CACHE: dict[str, str] = {}

_AI_UPSELL = (
    "See the AI's reasoning behind every trade — which strategy fired and the exact "
    "signal that triggered it — in plain English. It's part of Managed AI (₹99/mo): "
    "add it in Settings → AI & connections, or bring your own AI key for free."
)


@router.post("/positions/explain")
async def explain_position(payload: dict = Body(...),
                           uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Plain-English 'why did the engine open this trade' — gated by the Managed AI
    add-on. Non-subscribers get an upsell note instead of the explanation."""
    from app.services import entitlements
    if not await entitlements.has_addon(uid, "managed_ai"):
        return {"success": True, "ai": False, "upsell": _AI_UPSELL}

    pid = str(payload.get("positionId") or "")
    if not pid:
        return {"success": True, "ai": True, "why": "No position specified."}
    if pid in _EXPLAIN_CACHE:
        return {"success": True, "ai": True, "why": _EXPLAIN_CACHE[pid], "cached": True}

    user_id = await users_data.ensure_user(uid)

    async def _sname(strategy_id: Any) -> str:
        if strategy_id:
            s = await db.query_one("SELECT name FROM strategies WHERE id = :s", {"s": strategy_id})
            if s and s.get("name"):
                return s["name"]
        return "the auto-trader"

    # Spreads live in a separate book (spread_positions) and carry no free-text
    # thesis, so we describe them from their structure (type + underlying + credit).
    if pid.startswith("spread:"):
        sid = pid.split(":", 1)[1]
        row = await db.query_one(
            "SELECT underlying, type, strategy_id, credit, max_profit, max_loss, breakevens "
            "FROM spread_positions WHERE user_id = :u AND (id = :p OR spread_key = :p2) LIMIT 1",
            {"u": user_id, "p": (sid if sid.isdigit() else -1), "p2": sid})
        if not row:
            return {"success": True, "ai": True, "why": "Details for this spread aren't available."}
        sname = await _sname(row.get("strategy_id"))
        typ = {"bull_put": "Bull Put credit spread", "bear_call": "Bear Call credit spread",
               "iron_condor": "Iron Condor"}.get(row.get("type"), str(row.get("type")))
        prompt = (
            "You explain automated PAPER options SPREADS to a retail trader in plain English. "
            "In ONE or TWO short sentences (max 45 words), name the strategy and the market view "
            "this DEFINED-RISK spread expresses — calm, specific, no hype, not advice.\n"
            f"Strategy: {sname}\nSpread: {typ} on {row.get('underlying')}\n"
            f"Credit collected: ₹{row.get('credit')}\nMax profit ₹{row.get('max_profit')} · Max loss ₹{row.get('max_loss')}\n"
            f"Breakevens: {row.get('breakevens')}\n"
            'Return JSON: {"why": "..."}')
        fallback = f"Opened by {sname} — a {typ} on {row.get('underlying')} (defined-risk, ₹{row.get('credit')} credit collected)."
    else:
        row = await db.query_one(
            "SELECT symbol, side, thesis, strategy_id FROM paper_positions "
            "WHERE user_id = :u AND (position_key = :p OR entry_order_id = :p) LIMIT 1",
            {"u": user_id, "p": pid})
        book_kind = "PAPER"
        drivers_txt = ""
        if not row:
            # REAL positions live in their own table (2026-08-06, user request:
            # "I want the reason available in the real trade like the paper
            # trade"). Until now this branch only looked in paper_positions, so
            # a live position id matched nothing and the panel answered
            # "Details for this position aren't available" — for exactly the
            # trades where knowing WHY matters most, because it is real money.
            #
            # Nothing new has to be captured: live_positions already stores
            # `why` (the 500-char rationale) and `drivers_json` (the original
            # evidence — the headlines and scores behind the signal). They were
            # written at entry and simply never read back.
            lrow = await db.query_one(
                "SELECT display, sym, side, why, drivers_json, ord_num "
                "FROM live_positions WHERE user_id = :u "
                "AND (id = :pid_i OR ord_num = :p) LIMIT 1",
                {"u": user_id, "pid_i": (int(pid) if pid.isdigit() else -1), "p": pid})
            if not lrow:
                return {"success": True, "ai": True,
                        "why": "Details for this position aren't available."}
            book_kind = "REAL-MONEY"
            row = {"symbol": lrow.get("display") or lrow.get("sym"),
                   "side": lrow.get("side"),
                   "thesis": lrow.get("why"), "strategy_id": None}
            # Surface the evidence the signal carried, not just the summary.
            try:
                import json as _json
                ds = _json.loads(lrow.get("drivers_json") or "[]")
                heads = [str(d.get("title") or "")[:120] for d in ds
                         if isinstance(d, dict) and d.get("title")][:4]
                if heads:
                    drivers_txt = "Evidence: " + " | ".join(heads)
            except Exception:  # noqa: BLE001 — evidence is a bonus, never a blocker
                drivers_txt = ""
        sname = await _sname(row.get("strategy_id"))
        prompt = (
            f"You explain automated {book_kind} trades to a retail trader in plain English. "
            "In ONE or TWO short sentences (max 40 words), name the strategy and the core "
            "reason it entered — specific, calm, no hype, not financial advice.\n"
            f"Strategy: {sname}\nDirection: {row.get('side')}\nInstrument: {row.get('symbol')}\n"
            f"Signal thesis: {row.get('thesis') or 'n/a'}\n"
            + (drivers_txt + "\n" if drivers_txt else "") +
            'Return JSON: {"why": "..."}')
        fallback = f"Opened by {sname} — {row.get('thesis') or 'signal-based entry'}."

    from app.services import llm
    why = None
    try:
        out = await llm.llm_json(prompt, timeout_s=12)
        if isinstance(out, dict):
            why = (out.get("why") or "").strip() or None
    except Exception:  # noqa: BLE001 — never fail the panel on an LLM hiccup
        why = None
    if not why:  # graceful fallback: strategy + structural summary still answers "why"
        why = fallback
    _EXPLAIN_CACHE[pid] = why
    return {"success": True, "ai": True, "strategy": sname, "why": why}


@router.post("/positions/scale-up")
async def scale_up(payload: dict = Body(...),
                   uid: str = Depends(require_profile)) -> dict[str, Any]:
    symbol = payload.get("symbol")
    add_qty = int(payload.get("addQty") or 0)
    if not symbol or add_qty <= 0:
        raise ValidationError("symbol + addQty required")
    raise AppError("scale-up disabled in phase-1 build", status_code=503)


@router.post("/positions/square-off-all")
async def square_off_all(uid: str = Depends(require_profile)) -> dict[str, Any]:
    with using_uid(uid):
        results = await paper_broker.square_off_all()
    return {"success": True, "results": results}


@router.get("/diag/candles")
async def diag_candles(probes: str = "", uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Read-only candle-source probe, run INSIDE the app process.

    Added 2026-08-05. Out-of-process scripts get 0 bars for every symbol —
    including ones the bounce detector demonstrably fetches fine — so the only
    way to learn which identifiers the chart API actually serves is to ask from
    within the running app, where the session is bound the way production binds
    it. Diagnostic only: no writes, no orders.
    """
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _Z
    from app.services import samco3 as _s3

    ist = _Z("Asia/Kolkata")
    now = _dt.now(ist)
    sd = now.replace(hour=9, minute=15, second=0, microsecond=0).isoformat()
    items = [p for p in (probes or "").split(",") if p.strip()] or [
        "RELIANCE", "NIFTY", "-21", "BANKNIFTY", "-22", "FINNIFTY", "SENSEX",
    ]
    # Sessions are per-async-task ContextVars, so the startup rebind does not
    # reach an HTTP request task. Bind explicitly here, exactly as the scheduler
    # jobs do, or every probe reports "session not bound" and tells us nothing
    # about the chart API.
    row = await db.query_one(
        """SELECT u.samco_uid, s.session_token_encrypted
           FROM samco_sessions s JOIN users u ON u.id=s.user_id
           WHERE u.samco_uid = :u AND s.session_token_encrypted IS NOT NULL
           LIMIT 1""", {"u": uid})
    if row:
        sess = await db.decrypt(row["session_token_encrypted"])
        if sess:
            _s3.set_session(row["samco_uid"], sess)

    out = []
    with using_uid(uid):
        for p in items:
            p = p.strip()
            row: dict[str, Any] = {"probe": p}
            try:
                row["resolved"] = await _s3._ensure_token(p)
            except Exception as e:  # noqa: BLE001
                row["resolved"] = f"ERR {str(e)[:60]}"
            try:
                bars = await _s3.candles(p, start_iso=sd, end_iso=now.isoformat(),
                                         resolution="1MIN")
                row["bars"] = len(bars or [])
                if bars:
                    row["lastClose"] = bars[-1].get("close")
            except Exception as e:  # noqa: BLE001
                row["bars"] = -1
                row["error"] = str(e)[:120]
            out.append(row)
        # Raw GraphQL envelope for the first probe — distinguishes "the API
        # returned an error/empty payload" from "we parsed a good payload
        # wrongly", which the bar count alone cannot.
        raw = None
        try:
            raw = (await _s3.candles(items[0], start_iso=sd, end_iso=now.isoformat()))[:3]
        except Exception as e:  # noqa: BLE001
            raw = {"error": str(e)[:200]}
    return {"success": True, "probes": out, "raw": str(raw)[:600]}


@router.get("/trades/report")
async def trades_report(uid: str = Depends(require_profile),
                        limit: int = 25) -> dict[str, Any]:
    """Why each of today's LIVE trades fired, with the news evidence behind it.

    Added 2026-08-05. The strategy is news-driven — the product thesis is that
    world and domestic news moves Indian stocks and indices and that we react to
    it faster than a human can. So "which headline made us take this trade?" is
    not a debugging question, it is the thing the user is buying.

    Until now the answer was unrecoverable: signals carried a `drivers` array in
    memory, `_why_of()` flattened the first three titles into a 500-char `why`
    string, and the rest was discarded at entry. Positions now persist the full
    driver set (`live_positions.drivers_json`), and this endpoint reads it back
    alongside the scored news for the same underlying.

    Rows opened BEFORE that change have no stored drivers; they are returned with
    `driversAvailable: false` rather than back-filled from a guess.
    """
    from app.repositories import users as _u
    user_id = await _u.ensure_user(uid)
    rows = await db.query(
        """SELECT id, sym, display, side, qty, entry_price, exit_price, pnl,
                  exit_reason, status, why, drivers_json, opened_at, closed_at
           FROM live_positions
           WHERE user_id = :u AND DATE(opened_at) = CURDATE()
           ORDER BY id DESC LIMIT :l""",
        {"u": user_id, "l": max(1, min(int(limit or 25), 100))})

    # One news read for the whole report rather than per trade.
    news_items: list[dict[str, Any]] = []
    try:
        from app.services import news as _news
        feed = await _news.get_feed(12)
        news_items = feed.get("items") or []
    except Exception:  # noqa: BLE001 — the report still stands without live news
        news_items = []

    def _related(underlying: str) -> list[dict[str, Any]]:
        u = (underlying or "").upper()
        if not u:
            return []
        out = []
        for it in news_items:
            title = (it.get("title") or "")
            if (it.get("symbol") or "").upper() == u or u in title.upper():
                out.append({"title": title[:200], "source": it.get("source"),
                            "score": it.get("score"),
                            # Keep the full ISO string — truncating to 19 chars
                            # chopped the timezone off and reintroduced the same
                            # "read UTC as local" bug in the report.
                            "published": str(it.get("published") or "")})
        return out[:5]

    trades = []
    for r in rows:
        drivers, have = [], False
        if r.get("drivers_json"):
            try:
                import json as _j
                drivers = _j.loads(r["drivers_json"]) or []
                have = True
            except Exception:  # noqa: BLE001
                drivers = []
        # Separate news-sourced evidence from price-action evidence: the user
        # needs to see at a glance whether a trade was driven by a headline or
        # by the chart.
        news_drivers = [d for d in drivers
                        if isinstance(d, dict)
                        and str(d.get("source") or "").lower()
                        not in ("bouncedetector", "adoption", "index intelligence", "")]
        pa_drivers = [d for d in drivers if d not in news_drivers]
        trades.append({
            "id": r["id"],
            "symbol": r.get("display") or r.get("sym"),
            "side": r.get("side"), "qty": r.get("qty"),
            "entry": float(r["entry_price"]) if r.get("entry_price") is not None else None,
            "exit": float(r["exit_price"]) if r.get("exit_price") is not None else None,
            "pnl": float(r["pnl"]) if r.get("pnl") is not None else None,
            "status": r.get("status"), "exitReason": r.get("exit_reason"),
            "openedAt": r["opened_at"].isoformat() if r.get("opened_at") else None,
            "closedAt": r["closed_at"].isoformat() if r.get("closed_at") else None,
            "whySummary": r.get("why"),
            "driversAvailable": have,
            "newsDrivers": news_drivers,
            "priceActionDrivers": pa_drivers,
            # Headlines on this underlying now — context for reviewing the trade,
            # explicitly NOT presented as the entry rationale.
            "relatedNewsNow": _related(str(r.get("display") or r.get("sym") or "")),
        })

    news_led = sum(1 for t in trades if t["newsDrivers"])
    return {"success": True,
            "summary": {"trades": len(trades), "newsLed": news_led,
                        "priceActionLed": len(trades) - news_led,
                        "driversMissing": sum(1 for t in trades if not t["driversAvailable"])},
            "trades": trades}
