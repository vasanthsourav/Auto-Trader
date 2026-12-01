"""/api/admin/accounts — every account's live state on one screen (2026-08-04).

Operator view for running several real-money accounts at once. The engine is
already multi-account (the scheduler loops `list_users()` in eight places and
Samco sessions are bound per async task via ContextVar), so nothing here starts
or drives trading — it only REPORTS what each account's gates currently say.

Why it exists: an account can look enabled and not be. There are two enable
flags — `live_trade_toggle.enabled` (feeds the UI) and `live_settings.enabled`
(the one that actually gates a real order) — and they routinely disagree. On top
of that, `authorised()` needs a connected BROKER TOKEN, which is different from
having a Samco session. On 2026-08-04, AB10001 had a session + token but the
sleeve switched off, while AB10002 had a session, the sleeve on, and no token.
Both looked "logged in and live". Neither could trade. This page makes the
actual blocking reason visible per account instead of per-login guesswork.

SECURITY. This returns other users' funds and P&L, so it is gated by
ITB_ADMIN_TOKEN — the same second-secret pattern as the manual plan grants in
account.py — ON TOP of the normal service auth. With no token configured the
endpoint refuses outright rather than defaulting open.
"""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from fastapi import APIRouter, Body, Depends, Query

from app.dependencies.auth import require_profile
from app.exceptions import ValidationError
from app.database import client as db
from app.repositories import users as users_data

router = APIRouter(prefix="/api/admin", tags=["admin"])
log = structlog.get_logger("admin")

ADMIN_TOKEN = os.getenv("ITB_ADMIN_TOKEN", "")


async def _snapshot(uid: str) -> dict[str, Any]:
    """One account's live picture. Never raises — a single bad account must not
    blank the whole board, so failures are reported in-row."""
    row: dict[str, Any] = {"uid": uid}
    try:
        from app.live_execution import toggle as live_toggle
        from app.live_execution import broker_token
        from app.live_sleeve import settings as live_settings, book as live_book
        from app.services import samco_auth

        s = await live_settings.get(uid)
        row["sleeveEnabled"] = bool(s.get("enabled"))
        row["segments"] = {
            "index": bool(s.get("enableIndexOptions")),
            "stock": bool(s.get("enableStockOptions")),
            "mcx": bool(s.get("enableMcx")),
        }
        row["caps"] = {
            "pooled": s.get("maxOrdersPerDay"),
            "index": s.get("maxIndexTradesPerDay"),
            "stock": s.get("maxStockTradesPerDay"),
            "mcx": s.get("maxMcxTradesPerDay"),
        }
        row["dayLossCapInr"] = s.get("dayLossCapInr")
        row["hasSession"] = bool(await samco_auth.get_token_for(uid))
        row["brokerConnected"] = bool(await broker_token.is_connected(uid))
        row["authorised"] = bool(await live_toggle.authorised(uid))
        try:
            row["usedToday"] = await live_book.segment_orders_today(uid)
        except Exception:  # noqa: BLE001
            row["usedToday"] = None
        try:
            row["openPositions"] = len(await live_book.open_live_positions(uid))
        except Exception:  # noqa: BLE001
            row["openPositions"] = None
    except Exception as e:  # noqa: BLE001
        row["error"] = str(e)[:160]
    return row


async def _preflight(uid: str) -> dict[str, Any]:
    """The single authoritative answer to 'can this account fire right now'.
    Hits the broker for funds, so it is optional (see `deep`)."""
    try:
        from app.live_sleeve import trader as live_trader
        p = await live_trader.preflight(uid)
        return {"ok": bool(p.get("ok")), "reason": p.get("reason"),
                "funds": p.get("funds"), "dayPnl": p.get("dayPnl")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"preflight failed: {str(e)[:120]}"}


@router.get("/accounts")
async def accounts(
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
    deep: bool = Query(True, description="Include preflight (hits the broker)"),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")

    uids = await users_data.list_users()
    rows = await asyncio.gather(*(_snapshot(u) for u in uids))

    if deep:
        # Only for accounts that could plausibly fire — a preflight on an
        # unauthorised account costs a broker round-trip to learn nothing.
        targets = [r for r in rows if r.get("hasSession") and r.get("sleeveEnabled")]
        pres = await asyncio.gather(*(_preflight(r["uid"]) for r in targets))
        for r, p in zip(targets, pres):
            r["preflight"] = p

    # The ONE blocking reason per account, in the order the ORDER PATH actually
    # checks them.
    #
    # CORRECTED 2026-08-04. The first version blocked on `authorised()` /
    # brokerConnected, which was simply wrong: AB10002 placed and FILLED a real
    # MCX order (ord_num 260803000056046, CRUDEOILM 7600 PE @ ₹398.55) with no
    # broker token at all. Neither execute.py nor trader.py ever consults
    # authorised(), broker_token or the allowlist — grep returns nothing.
    #
    # Real orders go through samco3.place_order → the broker order API, which authenticates
    # with {userid, sessionId} — the SAME market-data session as quotes (proven
    # by the 2026-07-08 auth probe: sessId→200, jSessId and jKey both →401). So
    # a fresh Samco session is the ONLY credential a real order needs.
    #
    # `live_broker_tokens` belongs to app/live_execution/, a separate REST
    # Trade-API client the sleeve does not use, and authorised() gates the UI
    # toggle rather than placement. Both are reported below as context, never as
    # blockers — calling them blockers made a working account look broken.
    for r in rows:
        if r.get("error"):
            r["blocker"] = "snapshot failed"
        elif not r.get("hasSession"):
            r["blocker"] = "no Samco session — log in (the only credential needed)"
        elif not r.get("sleeveEnabled"):
            r["blocker"] = "live sleeve OFF (kill switch)"
        elif r.get("preflight") and not r["preflight"].get("ok"):
            r["blocker"] = r["preflight"].get("reason")
        else:
            r["blocker"] = None            # clear to trade
        # Context, not gates — see the note above.
        r["note"] = None if r.get("brokerConnected") else (
            "no broker token (only needed for the unused live_execution "
            "REST path — does NOT block the broker order API placement)")
    rows.sort(key=lambda r: (r.get("blocker") is None, r["uid"]))
    return {"success": True, "accounts": rows,
            "readyCount": sum(1 for r in rows if r.get("blocker") is None)}


# ── Operator actions on ANOTHER account ─────────────────────────────────
#
# The existing live-sleeve routes act on the SIGNED-IN uid (require_uid), which
# is right for a normal user and useless for an operator running several
# accounts from one screen. These are the same underlying calls with an explicit
# target uid, behind the admin token.
#
# Everything routes through trader.exit_position / exit_all / place_manual, so
# every RISK gate still applies exactly as it would from the account's own UI —
# preflight (kill switch, master switch, session, daily order cap,
# consecutive-loss breaker, funds), the segment kill switch, strict
# one-position-per-contract, the trading window and the margin/sizing cap.
# Nothing here is a bypass; it only changes WHO can press the button.


def _require_admin(token: str) -> None:
    if not ADMIN_TOKEN or token != ADMIN_TOKEN:
        raise ValidationError("admin token required")


@router.get("/positions")
async def admin_positions(
    target: str = Query(..., description="account uid"),
    adminToken: str = Query(""),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """Open real positions for ONE account, with live P&L. The board shows a
    count; this is the detail behind it."""
    _require_admin(adminToken)
    from app.live_sleeve import trader as live_trader
    try:
        # dashboard(), NOT status(). status() returns readiness only — circuit,
        # ordersToday, funds, sessionHealth — and has no `positions` key at all,
        # so reading it here silently produced an empty list while the board's
        # own count (from live_positions) said 1. dashboard() is what the live
        # page itself renders: positions enriched with ltp, pnl, sl, target.
        d = await live_trader.dashboard(target)
        positions = d.get("positions") or []
        # HOLD/SELL advice + support/resistance per open position (2026-08-11
        # user request, wired to the admin panel 2026-08-12). The advice engine
        # already runs on the user's own panel; the admin view showed bare
        # rows, so "why are we still holding this?" needed a login switch.
        # Dashboard rows are broker-shaped — map to the advisor's field names
        # and join results back by sym. Best-effort: advice failure must never
        # hide the positions themselves.
        advice_by_sym: dict[str, Any] = {}
        try:
            from app.services import position_advice as _advice
            from app.services.user_context import using_uid
            _adv_in = []
            for p in positions:
                _adv_in.append({
                    "id": p.get("sym") or p.get("display"),
                    "symbol": p.get("display") or p.get("sym"),
                    "displaySymbol": p.get("display") or p.get("sym"),
                    "side": p.get("side") or "BUY",
                    "qty": abs(int(p.get("qty") or 0)) or 1,
                    "entry": p.get("entry") or p.get("entry_price") or p.get("avgPrice"),
                    "ltp": p.get("ltp"),
                    "sl": p.get("sl"),
                    "target": p.get("target"),
                    "trailActive": bool(p.get("trailActive") or p.get("trail_active")),
                    "trailSL": p.get("trailSL") or p.get("stop_price") or p.get("stopPrice"),
                    "generator": p.get("generator"),
                    "convictionPct": p.get("convictionPct") or p.get("conviction_pct"),
                    "thesis": p.get("why") or p.get("thesis"),
                    "entryTime": p.get("opened_at") or p.get("openedAt"),
                    "exchange": p.get("exchange"),
                    "status": "OPEN",
                })
            # BIND the target's Samco session, not just the uid context —
            # using_uid alone leaves samco3 unbound (dashboard() restores its
            # own binding before returning), and then every stock-underlying
            # S/R quote dies with "session not bound" while index S/R quietly
            # works via spot tokens. Same _bind_own/_restore discipline as the
            # exit monitor.
            from app.services import samco_auth as _sa
            _own = await _sa.get_token_for(target)
            _prev = live_trader._bind_own(target, _own) if _own else None
            try:
                with using_uid(target):
                    for a in await _advice.advise_all(_adv_in):
                        advice_by_sym[str(a.get("positionId"))] = a
            finally:
                if _prev is not None:
                    live_trader._restore(_prev)
        except Exception as e:  # noqa: BLE001
            log.info("admin_positions_advice_failed", uid=target, err=str(e)[:110])
        for p in positions:
            p["advice"] = advice_by_sym.get(str(p.get("sym") or p.get("display")))
        # SELECTION EVIDENCE for the ⓘ panel (2026-08-12, user request): the
        # thesis, generator, conviction and the FULL driver list (every news
        # headline with source/score/time) persisted at entry. This is why the
        # drivers were stored at all — "which news made us take this?" must be
        # answerable from the panel, not the database.
        try:
            import json as _json
            _rows = await db.query(
                "SELECT p.sym, p.why, p.generator, p.conviction_pct, p.drivers_json, "
                "       p.opened_at "
                "FROM live_positions p JOIN users u ON u.id=p.user_id "
                "WHERE u.samco_uid=:t AND p.status='OPEN'", {"t": target})
            _by_sym = {r["sym"]: r for r in _rows}
            for p in positions:
                r = _by_sym.get(p.get("sym"))
                if not r:
                    continue
                p.setdefault("why", r.get("why"))
                p.setdefault("generator", r.get("generator"))
                p.setdefault("convictionPct",
                             float(r["conviction_pct"]) if r.get("conviction_pct") is not None else None)
                p.setdefault("openedAt",
                             r["opened_at"].isoformat() if r.get("opened_at") else None)
                try:
                    p.setdefault("drivers", _json.loads(r["drivers_json"]) if r.get("drivers_json") else None)
                except Exception:  # noqa: BLE001
                    p.setdefault("drivers", None)
        except Exception as e:  # noqa: BLE001 — evidence is optional, rows are not
            log.info("admin_positions_evidence_failed", uid=target, err=str(e)[:110])
        return {"success": True, "uid": target,
                "positions": positions,
                "dayPnlInr": d.get("dayPnlInr"),
                "totalPnlInr": d.get("totalPnlInr"),
                "connected": d.get("connected", True),
                "reason": d.get("reason")}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "uid": target, "positions": [],
                "error": str(e)[:200]}


@router.get("/signal-why")
async def admin_signal_why(
    target: str = Query(..., description="account uid"),
    symbol: str = Query(..., description="underlying, e.g. RELIANCE"),
    adminToken: str = Query(""),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """Why is (or isn't) `symbol` in this account's live signal list?
    (2026-08-12, user request: everyone watches their own favourites, and a
    list that only shows what DID fire cannot answer "what happened to mine".)

    Walks the ACTUAL generation chain rather than guessing, and reports the
    first thing that stopped it: not an F&O name → not scanned this tier →
    no intraday bars → no bounce pattern → pattern found but out-ranked. Every
    step is read-only; this never places or cancels anything.
    """
    _require_admin(adminToken)
    sym = (symbol or "").strip().upper()
    if not sym:
        raise ValidationError("symbol required")
    out: dict[str, Any] = {"success": True, "uid": target, "symbol": sym,
                           "present": False, "steps": []}

    def _step(name: str, ok: bool, detail: str) -> None:
        out["steps"].append({"step": name, "ok": ok, "detail": detail})

    from app.services import signals as signals_mod
    from app.services.user_context import using_uid

    # 1. Already live? Then there is nothing to explain — show it.
    try:
        with using_uid(target):
            payload = await signals_mod.get_signals(target)
        hit = next((s for s in (payload.get("signals") or [])
                    if str(s.get("symbol") or "").upper() == sym), None)
        if hit:
            out.update(present=True, signal={
                "optionSymbol": hit.get("optionSymbol") or hit.get("futureSymbol"),
                "side": hit.get("side"), "convictionPct": hit.get("convictionPct"),
                "generator": hit.get("generator"), "estPremium": hit.get("estPremium"),
                "tradeCost": hit.get("tradeCost"), "stale": bool(hit.get("stale")),
                "staleReasons": hit.get("staleReasons") or hit.get("reasons"),
            })
            _step("in the live list", True,
                  f"{sym} {hit.get('side')} at {hit.get('convictionPct')}% conviction"
                  + (" — flagged STALE, so it will not fire" if hit.get("stale") else ""))
            return out
    except Exception as e:  # noqa: BLE001
        _step("read signal cache", False, str(e)[:140])

    # 2. Is it even an F&O underlying we can trade options on?
    from app.services.fno_universe_seed import (scrip_stock_option_underlyings,
                                                tier_1_symbols, tier_2_symbols)
    _idx = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY"}
    live_u = scrip_stock_option_underlyings() or set()
    if sym in _idx:
        _step("F&O universe", True, "index — handled by the index generators")
    elif sym in live_u:
        _step("F&O universe", True, "stock options are listed in today's ScripMaster")
    else:
        _step("F&O universe", False,
              f"{sym} has no NFO stock options in today's ScripMaster — it cannot be "
              f"traded by this system at all (cash-only or not in F&O)")
        return out

    # 3. Which sweep does it belong to? tier-1 rescans every 5 min, tier-2 every 15.
    t1, t2 = set(tier_1_symbols()), set(tier_2_symbols())
    if sym in t1:
        _step("scan tier", True, "tier-1 — rescanned every 5 minutes")
    elif sym in t2:
        _step("scan tier", True, "tier-2 — rescanned every 15 minutes, so it can lag")
    else:
        _step("scan tier", False, "not in either scan tier — never swept")
        return out

    # 4. The bounce detector, re-run live for this one symbol.
    from app.services import samco_auth
    from app.live_sleeve import trader as live_trader
    own = await samco_auth.get_token_for(target)
    if not own:
        _step("bounce detector", False, "no Samco session — cannot fetch bars")
        return out
    prev = live_trader._bind_own(target, own)
    try:
        from app.services import bounce_detector as bd
        bars = await bd._fetch_candles(sym, "NSE")
        if len(bars) < 4:
            _step("intraday bars", False,
                  f"only {len(bars)} 1-min bars available — the detector needs 4+ "
                  f"(thin trade, or the chart feed is not serving this name)")
            return out
        c5 = bd._resample_to_5m(bars)
        if len(c5) < 4:
            _step("intraday bars", False,
                  f"{len(bars)} 1-min bars → only {len(c5)} complete 5-min candles; "
                  f"the detector needs 4 (about 20 minutes of session)")
            return out
        _step("intraday bars", True, f"{len(bars)} 1-min → {len(c5)} 5-min candles")
        pat = bd._detect_bounce(c5)
        if not pat:
            _hi = max(c["high"] for c in c5); _lo = min(c["low"] for c in c5)
            _ltp = c5[-1]["close"]
            _step("bounce pattern", False,
                  f"no reversal pattern right now — {sym} is {_ltp:.2f}, "
                  f"{((_hi - _ltp) / _hi * 100):.2f}% off the day high {_hi:.2f} and "
                  f"{((_ltp - _lo) / _lo * 100):.2f}% off the low {_lo:.2f}. The detector "
                  f"needs a drawdown/rally that then REVERSES (two closes turning back), "
                  f"not just a move.")
            return out
        _step("bounce pattern", True,
              f"{pat.get('type')} → {pat.get('side')} at strength {pat.get('strength'):.1f}")
    except Exception as e:  # noqa: BLE001
        _step("bounce detector", False, str(e)[:160])
        return out
    finally:
        live_trader._restore(prev)

    # 5. A pattern exists but the symbol is not in the list → it lost the cut.
    _step("made the list", False,
          "a pattern was detected, but it is not in the cached list — either the "
          "cache predates it (wait for the next sweep) or it ranked below the top 30 "
          "candidates this cycle")
    return out


@router.get("/silence")
async def admin_silence(
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """What is NOT working, and FOR HOW LONG — the silent-failure board.

    Every serious incident this week was invisible rather than loud, and each
    was invisible for the same reason: the portal showed current STATE but never
    DURATION, so nothing distinguished "off for a minute" from "off for weeks".

      * AB10003's whole FNO strategy sat auto-paused for THREE WEEKS. A paused
        strategy emits no signals and no refusals, so the account simply went
        quiet and the sweep printed "0rej" every tick.
      * AB10002's live sleeve was found off 26 hours after someone flipped it.
      * On 13-Aug the samco3 circuit tripped three times before 09:45, two
        signal cycles returned zero, and the first 30 minutes of the session
        produced nothing at all.

    None of those would survive a screen that says "quiet for 3 weeks". So this
    endpoint answers one question per account — is anything stopping this
    account trading, and since when — and one per system-wide dependency.

    Read-only, no broker calls, so it is cheap enough to poll continuously.
    """
    _require_admin(adminToken)
    from datetime import datetime as _dt
    now_ist = _dt.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)

    def _age(ts: Any) -> dict[str, Any] | None:
        """Humanised age. The whole point of this board, so it is never None
        when a timestamp exists."""
        if ts is None:
            return None
        if isinstance(ts, str):
            try:
                ts = _dt.fromisoformat(ts.replace("Z", ""))
            except ValueError:
                return None
        secs = (now_ist - ts).total_seconds()
        if secs < 0:
            secs = 0.0
        if secs < 3600:
            label = f"{int(secs // 60)}m"
        elif secs < 86400:
            label = f"{secs / 3600:.1f}h"
        else:
            label = f"{secs / 86400:.1f}d"
        return {"seconds": round(secs), "label": label}

    items: list[dict[str, Any]] = []

    # ── per account ────────────────────────────────────────────────────────
    from app.live_sleeve import settings as _lset
    for u in await users_data.list_users():
        if not await users_data.is_onboarded(u):
            continue
        user_id = await users_data.ensure_user(u)

        s = await _lset.get(u)
        if not s.get("enabled"):
            # When did it go off? The audit row is authoritative; the settings
            # row's updated_at is the fallback for toggles that predate auditing.
            a = await db.query_one(
                "SELECT ts FROM audit_log WHERE action='live_sleeve.toggled' "
                "AND user_id=:u ORDER BY id DESC LIMIT 1", {"u": user_id})
            f = await db.query_one(
                "SELECT updated_at FROM live_settings WHERE user_id=:u", {"u": user_id})
            since = (a or {}).get("ts") or (f or {}).get("updated_at")
            items.append({"scope": u, "severity": "blocking",
                          "what": "live sleeve OFF (kill switch)",
                          "detail": "no real entries can be placed on this account",
                          "since": str(since) if since else None, "age": _age(since)})

        # A paused strategy is the quietest failure in the system: it produces
        # no signals AND no refusals, so every other panel reads "normal".
        for st in await db.query(
                "SELECT name, segment, status, paused_at FROM strategies "
                "WHERE user_id=:u AND status IN ('paused','stopped')", {"u": user_id}):
            items.append({"scope": u, "severity": "blocking",
                          "what": f"strategy {st['status']}: {st['name']} ({st['segment']})",
                          "detail": "emits no signals and no refusals — invisible everywhere else",
                          "since": str(st.get("paused_at")) if st.get("paused_at") else None,
                          "age": _age(st.get("paused_at"))})

        # Silence itself, measured. An account with signals but no orders for
        # hours is either correctly selective or quietly broken, and the
        # refusal count is what tells the two apart.
        last_entry = await db.query_one(
            "SELECT MAX(placed_at) t FROM live_orders WHERE user_id=:u AND ok=1 "
            "AND DATE(placed_at)=CURDATE() AND (strategy IS NULL OR strategy NOT LIKE 'exit:%')",
            {"u": user_id})
        refusals = await db.query_one(
            "SELECT COUNT(*) n FROM live_refusals WHERE uid=:x AND DATE(ts)=CURDATE()",
            {"x": u})
        items.append({"scope": u, "severity": "info",
                      "what": "last real entry today",
                      "detail": (f"{(refusals or {}).get('n', 0)} gate refusals today"
                                 " — refusals with no entries means the gates are"
                                 " doing the deciding"),
                      "since": str((last_entry or {}).get("t")) if (last_entry or {}).get("t") else None,
                      "age": _age((last_entry or {}).get("t"))})

    # ── system-wide ────────────────────────────────────────────────────────
    try:
        from app.services.grpc import stream as _stream
        st = _stream.stats()
        age_s = st.get("lastUpdateAgeS")
        stale = (not st.get("running")) or age_s is None or age_s > (st.get("staleAfterS") or 5)
        items.append({"scope": "feed", "severity": "blocking" if stale else "ok",
                      "what": "arya tick stream " + ("NOT streaming" if stale else "live"),
                      "detail": (f"running={st.get('running')} updates={st.get('updates')} "
                                 f"errors={st.get('errors')} — prices fall back to slower "
                                 f"RPC polling when this is down"),
                      "since": None,
                      "age": {"seconds": round(age_s), "label": f"{age_s:.0f}s"} if age_s else None})
    except Exception as e:  # noqa: BLE001
        log.info("silence_stream_read_failed", err=str(e)[:110])

    # Signal generation: a cache that stops refreshing is the failure that cost
    # 30 minutes of the 13-Aug session, and nothing surfaced it at the time.
    for row in await db.query(
            "SELECT u.samco_uid AS uid, c.generated_at FROM signals_cache c "
            "JOIN users u ON u.id=c.user_id", {}):
        # generated_at is stamped in UTC by the scan; the board works in IST.
        _gen = row.get("generated_at")
        if _gen is not None and not isinstance(_gen, str):
            _gen = _gen + timedelta(hours=5, minutes=30)
        age = _age(_gen)
        if age and age["seconds"] > 900:
            items.append({"scope": row["uid"], "severity": "blocking",
                          "what": "signal cache is stale",
                          "detail": "the 5-minute scan has not refreshed this account —"
                                    " check the samco3 circuit breaker",
                          "since": str(_gen), "age": age})

    order = {"blocking": 0, "info": 1, "ok": 2}
    items.sort(key=lambda i: (order.get(i["severity"], 9),
                              -((i.get("age") or {}).get("seconds") or 0)))
    return {"success": True, "asOf": now_ist.isoformat(timespec="seconds"),
            "blocking": sum(1 for i in items if i["severity"] == "blocking"),
            "items": items}


@router.get("/chart")
async def admin_chart(
    target: str = Query(..., description="account uid"),
    sym: str = Query(..., description="position token, e.g. 124365_NFO"),
    adminToken: str = Query(""),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """Today's 1-min closes for an open position's CONTRACT (2026-08-12, user
    request: a chart next to each open position). The premium series is what
    entry/SL/target live on, so levels and price share one axis. Falls back to
    5-min bars when 1-min history is thin (fresh contracts). Requires the
    target's own session — chart API is session-bearing."""
    _require_admin(adminToken)
    from app.services import samco3, samco_auth
    from app.live_sleeve import trader as live_trader
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    ist = ZoneInfo("Asia/Kolkata")
    now = datetime.now(ist)
    sd = now.replace(hour=9, minute=0, second=0, microsecond=0)
    own = await samco_auth.get_token_for(target)
    if not own:
        return {"success": False, "sym": sym, "bars": [], "error": "no session"}
    prev = live_trader._bind_own(target, own)
    try:
        bars = await samco3.candles(
            sym, start_iso=sd.strftime("%Y-%m-%dT%H:%M:%S"),
            end_iso=now.strftime("%Y-%m-%dT%H:%M:%S"), resolution="1MIN")
        res = "1MIN"
        if len(bars) < 5:
            bars = await samco3.candles(
                sym, start_iso=(sd - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S"),
                end_iso=now.strftime("%Y-%m-%dT%H:%M:%S"), resolution="5MIN")
            res = "5MIN"
        out = [{"t": b["t"], "c": b["close"], "h": b["high"], "l": b["low"]}
               for b in bars if b.get("close")]
        return {"success": True, "sym": sym, "resolution": res, "bars": out}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "sym": sym, "bars": [], "error": str(e)[:160]}
    finally:
        live_trader._restore(prev)


@router.get("/ticks")
async def admin_ticks(
    target: str = Query(..., description="account uid"),
    adminToken: str = Query(""),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """PRICES ONLY for one account — the 1s poll behind the admin board.

    Deliberately not /positions: dashboard() costs ~1.6s because it asks Samco
    for positions and funds, and polling THAT faster just queues requests (it is
    what made the live page hang when its poll was dropped to 1s). trader.ticks()
    asks the broker for nothing — open rows come from our own book and prices
    from arya in one batched RPC, ~70ms measured here — so it sustains a 1s
    cadence comfortably.

    Structure (sl, target, trailArmsAt, qty) comes from the slower /positions
    poll because it does not move tick to tick; this only refreshes ltp, pnl and
    the effective stop. Entry/qty are the TRACKED values the exit monitor
    evaluates stops against, so what the operator watches is what will fire.
    """
    _require_admin(adminToken)
    from app.live_sleeve import trader as live_trader
    try:
        d = await live_trader.ticks(target)
        return {"success": True, "uid": target,
                "ticks": d.get("ticks") or [], "stream": d.get("stream"),
                # Header + rows in ONE payload so the card cannot drift between
                # polls — see live_sleeve/trader.ticks().
                "dayPnlInr": d.get("dayPnlInr"),
                "dayRealised": d.get("dayRealised"),
                "snapAgeS": d.get("snapAgeS")}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "uid": target, "ticks": [], "error": str(e)[:200]}


@router.post("/position/exit")
async def admin_exit_position(payload: dict = Body(...),
                              uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Square off ONE position on `target`. REAL money.

    Never gated on the sleeve enable flag — trader.exit_position is explicit
    that an open position must always be closable, which is the behaviour an
    operator needs most when something is wrong."""
    _require_admin(str(payload.get("adminToken") or ""))
    target = str(payload.get("target") or "").strip()
    sym = str(payload.get("sym") or "").strip()
    if not target or not sym:
        raise ValidationError("target and sym required")
    from app.live_sleeve import trader as live_trader
    return {"success": True, "uid": target,
            **(await live_trader.exit_position(target, sym))}


# Fields an operator may change from the portal. An explicit allowlist, not a
# passthrough: live_settings.update() writes whatever keys it recognises, so
# forwarding a raw body would let a typo or a stale client field silently alter
# risk. Anything not listed here is ignored.
_EDITABLE = {
    "goalTargetInr", "dayLossCapInr", "dayProfitLockInr", "perTradeRiskInr",
    "maxOrdersPerDay", "maxConsecutiveLosses", "fixedLots",
    "maxIndexTradesPerDay", "maxStockTradesPerDay", "maxMcxTradesPerDay",
    "enableIndexOptions", "enableStockOptions", "enableMcx",
    "slPct", "targetPct", "trailActivatePct", "trailBufferPct", "trailFloorPct",
    "indexThreshold", "stockThreshold", "mcxThreshold",
    "requireApproval", "fundSegment",
}


@router.get("/settings")
async def admin_get_settings(
    target: str = Query(..., description="account uid"),
    adminToken: str = Query(""),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """One account's live settings, for the portal's editor."""
    _require_admin(adminToken)
    from app.live_sleeve import settings as live_settings
    return {"success": True, "uid": target,
            "settings": await live_settings.get(target),
            "editable": sorted(_EDITABLE)}


@router.post("/settings")
async def admin_set_settings(payload: dict = Body(...),
                             uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Edit another account's live settings — goal, caps, risk, thresholds.

    NOT the sleeve kill switch: that lives on /sleeve, which additionally refuses
    to stop an account holding open positions without confirmation. Keeping them
    apart means a routine settings save can never turn trading on or off as a
    side effect of a stale field in the form.
    """
    _require_admin(str(payload.get("adminToken") or ""))
    target = str(payload.get("target") or "").strip()
    patch = payload.get("settings")
    if not target or not isinstance(patch, dict):
        raise ValidationError("target and settings required")
    clean = {k: v for k, v in patch.items() if k in _EDITABLE}
    ignored = sorted(set(patch) - set(clean))
    if not clean:
        raise ValidationError(f"no editable fields sent (ignored: {ignored})")
    from app.live_sleeve import settings as live_settings
    await live_settings.update(target, clean)
    return {"success": True, "uid": target,
            "changed": sorted(clean), "ignored": ignored,
            "settings": await live_settings.get(target)}


@router.post("/sleeve")
async def admin_set_sleeve(payload: dict = Body(...),
                           uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Turn an account's LIVE sleeve on or off — the real-money kill switch.

    `live_settings.enabled` is the flag the ORDER PATH checks (preflight), not
    `live_trade_toggle.enabled`, which only feeds the UI and routinely disagrees
    with it. Writing the wrong one leaves an account that looks stopped and
    still trades, so this deliberately writes the one that bites.

    Turning OFF stops the engine placing ANY real order on that account — new
    entries AND every automatic exit: SL, target, trail, ladder, partial book,
    the pre-open stale sweep and the 15:10 EOD square-off (2026-08-24 directive;
    until then OFF blocked entries only and left exits running). The operator's
    own actions still work — manual Exit, Exit-all and SL/target edits — so
    there is always a way to get flat.

    BE CLEAR ABOUT THE COST: an open position on an OFF account has NO stop loss
    and will CARRY OVERNIGHT unless closed by hand. Refuses to switch OFF while
    positions are open unless `force`, so the switch cannot quietly strand
    exposure the operator thinks is covered by the auto-exit machinery."""
    _require_admin(str(payload.get("adminToken") or ""))
    target = str(payload.get("target") or "").strip()
    if not target:
        raise ValidationError("target required")
    if "enabled" not in payload:
        raise ValidationError("enabled (true/false) required")
    want = bool(payload.get("enabled"))

    from app.live_sleeve import settings as live_settings, trader as live_trader
    open_n = None
    if not want and not payload.get("force"):
        try:
            d = await live_trader.dashboard(target)
            open_n = len(d.get("positions") or [])
        except Exception:  # noqa: BLE001 — a read failure must not block a STOP
            open_n = None
        if open_n:
            return {"success": False, "uid": target, "openPositions": open_n,
                    "reason": (f"{open_n} position(s) still open — with the sleeve "
                               f"OFF the engine will NOT stop them out, trail them "
                               f"or square them off at 15:10, and they will carry "
                               f"overnight unless you close them by hand. Manual "
                               f"Exit / Exit-all still work. Send force=true to "
                               f"confirm.")}
    await live_settings.update(target, {"enabled": want})
    s2 = await live_settings.get(target)
    # AUDIT THE REAL-MONEY KILL SWITCH (2026-08-12). Every strategy pause and
    # allocation change is audited, but the single most consequential switch in
    # the system was not: on 12-Aug AB10002's sleeve was found OFF since ~10:18,
    # which silently stopped ALL real trading on that account, and there was no
    # record of who turned it off, when, or why — the only evidence was an
    # `updated_at` timestamp on the settings row. A kill switch with no trail is
    # a kill switch nobody can reason about after the fact.
    # Also logged at WARNING so it lands in the ops log alongside LIVE_* events.
    try:
        user_id = await users_data.ensure_user(target)
        from app.repositories import audit as _audit
        await _audit.write(
            action="live_sleeve.toggled", user_id=user_id,
            target_type="account", target_id=user_id,
            details={"uid": target, "to": "on" if want else "off",
                     "by": uid, "forced": bool(payload.get("force")),
                     "openPositions": open_n},
        )
    except Exception as e:  # noqa: BLE001 — never fail the switch on an audit write
        log.warning("sleeve_toggle_audit_failed", uid=target, err=str(e)[:120])
    log.warning("LIVE_SLEEVE_TOGGLED", uid=target, to="ON" if want else "OFF",
                by=uid, forced=bool(payload.get("force")), open_positions=open_n)
    return {"success": True, "uid": target, "enabled": bool(s2.get("enabled")),
            "openPositions": open_n}


@router.post("/position/protect")
async def admin_protect(payload: dict = Body(...),
                        uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Edit a REAL open position's SL, target and/or trail on `target` account.

    Only the fields sent are changed, so an operator can move the stop without
    touching the target. book.set_protect writes the tracked values the exit
    monitor evaluates against, and it reads them on its next tick — so a new
    stop takes effect within a second, without restarting anything.

    No confirm flag: tightening a stop is a protective act, and putting friction
    in front of it is the wrong trade-off when a position is moving against you.
    The values are still validated (must be positive) and the account is still
    behind the admin token."""
    _require_admin(str(payload.get("adminToken") or ""))
    target = str(payload.get("target") or "").strip()
    sym = str(payload.get("sym") or "").strip()
    if not target or not sym:
        raise ValidationError("target and sym required")

    def _num(v: Any) -> float | None:
        if v in (None, ""):
            return None
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None

    sl, tgt = _num(payload.get("sl")), _num(payload.get("target_price"))
    trail = _num(payload.get("trail_pct"))
    arm = _num(payload.get("trail_arm_price"))
    if trail is not None and trail > 90:
        raise ValidationError("trail_pct must be a percent (0-90)")
    if sl is None and tgt is None and trail is None and arm is None:
        raise ValidationError(
            "send sl, target_price, trail_pct and/or trail_arm_price")
    from app.live_sleeve import book as live_book
    res = await live_book.set_protect(target, sym, sl=sl, target=tgt,
                                      trail_pct=trail, trail_arm_price=arm)
    return {"success": bool(res.get("ok")), "uid": target, **res}


@router.post("/position/exit-all")
async def admin_exit_all(payload: dict = Body(...),
                         uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Flatten EVERY open position on `target`. REAL money, irreversible.

    Requires confirm=true in the body on top of the admin token — a stray click
    on a row should never be able to liquidate an account."""
    _require_admin(str(payload.get("adminToken") or ""))
    target = str(payload.get("target") or "").strip()
    if not target:
        raise ValidationError("target required")
    if payload.get("confirm") is not True:
        raise ValidationError("confirm=true required to flatten an account")
    from app.live_sleeve import trader as live_trader
    return {"success": True, "uid": target, **(await live_trader.exit_all(target))}


@router.get("/signals")
async def admin_signals(
    target: str = Query(..., description="account uid"),
    adminToken: str = Query(""),
    uid: str = Depends(require_profile),
) -> dict[str, Any]:
    """Live signals for ONE account — the pick-list the operator buys from.

    Returned per-account because signals depend on that user's segment switches
    and thresholds; buying account B off account A's list would place a contract
    B's own engine never proposed."""
    _require_admin(adminToken)
    from app.services import signals as signals_mod
    from app.services.user_context import using_uid
    try:
        with using_uid(target):
            payload = await signals_mod.get_signals(target)
        out = []
        for s_ in (payload.get("signals") or []):
            out.append({
                "id": s_.get("id"),
                "optionSymbol": s_.get("optionSymbol") or s_.get("futureSymbol"),
                "symbol": s_.get("symbol"),
                "side": s_.get("side"),
                "segment": s_.get("segment"),
                "convictionPct": s_.get("convictionPct"),
                "estPremium": s_.get("estPremium") or s_.get("entry"),
                "lotSize": s_.get("lotSize"),
                "tradeCost": s_.get("tradeCost"),
                "generator": s_.get("generator"),
                "_instrument": s_.get("instrumentType"),
                "_exchange": s_.get("exchange"),
            })
        # LIVE RE-PRICE (2026-08-12, user request). The cache's estPremium is
        # as-of signal GENERATION — up to 5-15 min stale — while the operator
        # screen polls every second precisely to watch premium and trade cost
        # move. One batched multi_quote per poll; any failure leaves the cached
        # figures in place (a stale price beats no list). Same token-resolution
        # rules as the paper monitor tick: MCX futures resolve to the ACTIVE
        # contract, token-form ids pass through, everything else via the cached
        # option-token resolver.
        # MUST bind the account's samco3 SESSION (2026-09-10). It did not, and
        # the whole block raised "samco3 session not bound — call set_session(uid,
        # sid) first" on EVERY poll, for every account: the re-price had never
        # worked and the panel silently served generation-time prices while the
        # UI claimed "live-priced every second". Nothing failed loudly because
        # the except below treats a stale price as an acceptable answer.
        #
        # `using_uid` alone is NOT enough and was the first attempted fix: it
        # sets the app-level uid ContextVar, while samco3 keeps its session in
        # its OWN ContextVars that only set_session() writes. Both are needed —
        # same shape signal_queue.py uses. The previous session is saved and
        # restored because these are task-local: this is an HTTP request task,
        # and leaving another account's session bound is exactly the class of
        # bug the task-local design exists to prevent.
        try:
            from app.services import samco3 as _s3
            from app.services import samco_auth as _sauth
            _prev_sess = _s3.current_session()
            _sid = await _sauth.get_token_for(target)
            if not _sid:
                raise RuntimeError(f"no stored session for {target}")
            _s3.set_session(target, _sid, await _sauth.get_order_token_for(target))
            try:
                with using_uid(target):
                    import re as _re
                    tok_of: dict[int, str] = {}
                    for i, row in enumerate(out):
                        osym = row.get("optionSymbol") or ""
                        try:
                            if (row.pop("_instrument", None) == "future"
                                    and (row.get("_exchange") or "").upper() == "MCX"):
                                from app.services import commodity_signals as _cs
                                tok = (await _cs._active_future_token(osym)
                                       or await _s3._ensure_token(osym))
                            elif _re.match(r"^-?\d+_[A-Z]{2,4}$", osym):
                                tok = osym
                            else:
                                tok = await _s3.resolve_option_token(osym)
                        except Exception:  # noqa: BLE001
                            tok = None
                        row.pop("_exchange", None)
                        if tok:
                            tok_of[i] = tok
                    if tok_of:
                        quotes = {str(q.get("token") or ""): q
                                  for q in await _s3.multi_quote(sorted(set(tok_of.values())))}
                        for i, tok in tok_of.items():
                            ltp = float((quotes.get(tok) or {}).get("ltp") or 0)
                            if ltp > 0:
                                out[i]["estPremium"] = round(ltp, 2)
                                lot = float(out[i].get("lotSize") or 0)
                                if lot > 0:
                                    out[i]["tradeCost"] = round(ltp * lot, 2)
                                out[i]["livePriced"] = True
            finally:
                # Restore whatever this task had bound before, so a re-price can
                # never leave another account's session on the request task.
                _s3.set_session(*_prev_sess)
        except Exception as e:  # noqa: BLE001 — cached prices are still a valid answer
            log.info("admin_signals_reprice_failed", uid=target, err=str(e)[:110])
        for row in out:
            row.pop("_instrument", None)
            row.pop("_exchange", None)
        return {"success": True, "uid": target, "signals": out}
    except Exception as e:  # noqa: BLE001
        return {"success": False, "uid": target, "signals": [], "error": str(e)[:200]}


@router.post("/order")
async def admin_place_order(payload: dict = Body(...),
                            uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Place a manual REAL entry on `target`, by SIGNAL ID.

    Takes an id, not a candidate dict, and re-reads the signal from that
    account's live cache — the same discipline as /api/signals/buy. An operator
    screen polls on a timer, so the card on display can easily be seconds stale;
    the strike, expiry and price that reach the broker must be the ones the
    engine currently believes, not the ones that were rendered. An id that is no
    longer live is refused rather than guessed at.

    Uses trader.place_manual, so it behaves exactly like the account's own BUY
    button: ADVISORY filters (LLM judge, conviction threshold, staleness) are
    skipped because the operator is making the call, while every RISK gate still
    runs. confirm=true is required — this opens real exposure on an account that
    is not the signed-in one.
    """
    _require_admin(str(payload.get("adminToken") or ""))
    target = str(payload.get("target") or "").strip()
    signal_id = str(payload.get("signalId") or "").strip()
    if not target or not signal_id:
        raise ValidationError("target and signalId required")
    if payload.get("confirm") is not True:
        raise ValidationError("confirm=true required to place a real order")
    lots = payload.get("lots")

    from app.services import signals as signals_mod
    from app.services.user_context import using_uid
    from app.live_sleeve import trader as live_trader
    with using_uid(target):
        live = await signals_mod.get_signals(target)
        sig = next((s_ for s_ in (live.get("signals") or [])
                    if str(s_.get("id")) == signal_id), None)
        if not sig:
            return {"success": False, "uid": target,
                    "reason": "signal no longer live — refresh and try again"}
        res = await live_trader.place_manual(
            target, dict(sig),
            lots=int(lots) if lots else None,
            strategy="admin:manual")
    return {"success": bool(res.get("ok")), "uid": target, **res}


def _score(r: dict[str, Any]) -> dict[str, Any]:
    """Turn a raw win/loss aggregate into the verdict columns.

    `edge` is the whole point: win% on its own is not a measure of
    profitability, and treating it as one is what produced a 71.3%-win day
    that lost Rs 38,727. breakeven is the win% the observed R:R demands, so
    edge = win% - breakeven is positive exactly when the book makes money.
    """
    n = int(r.get("n") or 0)
    w = int(r.get("w") or 0)
    aw, al = r.get("aw"), r.get("al")
    win_pct = round(w / n * 100, 2) if n else 0.0
    rr = be = edge = None
    if n and aw and al:
        rr = round(abs(float(aw) / float(al)), 3)
        be = round(100.0 / (1.0 + rr), 2)
        edge = round(win_pct - be, 2)
    b = r.get("b")
    return {"bucket": str(b) if b is not None else None,
            "trades": n, "wins": w, "losses": n - w, "winPct": win_pct,
            "avgWin": float(aw) if aw else 0.0,
            "avgLoss": float(al) if al else 0.0,
            "rr": rr, "breakevenPct": be, "edge": edge,
            "net": float(r.get("net") or 0)}


@router.get("/paper-positions")
async def admin_paper_positions(
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
    uid: str = Depends(require_profile),
    target: str = Query("", description="samco uid; blank = every account"),
) -> dict[str, Any]:
    """Open PAPER positions, for every account, priced live.

    The portal could show what each account holds in REAL money but nothing
    about its paper book, even though paper is where nearly all the activity is
    — 60 closed trades on 14-Aug against 7 real ones — and where the strategy is
    actually being measured. An operator could see the engine's signals and its
    real fills, but not the positions in between.

    Live-priced in ONE batched multi_quote for the whole set rather than per
    row: the paper book runs several times the position count of the live one,
    so a per-row quote would be the slowest call in the portal.

    Read-only. Paper exits belong to the monitor; there is no close button here,
    deliberately — an operator reaching for one on the paper book is almost
    always looking at the real book by mistake.

    THE TABLE MATTERS. Open positions are `paper_positions.status='OPEN'`;
    `paper_trades` is the close-time log and holds no open rows at all. Reading
    the wrong one is how this endpoint reported zero open positions for its
    entire life — see the note above the query.
    """
    _require_admin(adminToken)

    # OPEN POSITIONS LIVE IN `paper_positions`, NOT `paper_trades` (fixed
    # 2026-08-31). This query used to read
    #
    #     FROM paper_trades pt WHERE pt.exit_time IS NULL
    #
    # and therefore returned ZERO open positions every time it has ever run.
    # `paper_trades` is the CLOSE-TIME LOG: a row is written when a trade exits,
    # with `exit_time` already set, so "exit_time IS NULL" is not a filter for
    # open trades — it is a filter that can never match. The panel showed
    # "OPEN 0 / CLOSED 6" for an account holding nine live positions, and the
    # card's own copy ("open is often zero between entries") made the permanent
    # zero read as a quiet session instead of a bug.
    #
    # `paper_positions.status = 'OPEN'` is the open-position truth — the same
    # source the user's own dashboard renders through
    # `repositories.positions.list_open`. The LEFT JOIN below is copied from
    # that function deliberately: sl / target / peak_ltp / trail_active do not
    # exist on `paper_positions` and are only knowable from the live monitor row.
    where = "p.status = 'OPEN'"
    params: dict[str, Any] = {}
    if target:
        where += " AND u.samco_uid = :t"
        params["t"] = target

    rows = await db.query(
        f"""SELECT u.samco_uid AS uid, p.id, p.symbol, p.exchange, p.side,
                   p.qty, p.lot_size, p.entry_price,
                   m.sl AS sl, m.target AS target,
                   m.peak_ltp AS peak_ltp, m.trail_active AS trail_active,
                   p.generator, p.conviction_pct,
                   p.thesis, p.underlying,
                   -- the monitor's own marks: the fallback that keeps LTP/P&L
                   -- populated when the admin request cannot reach the broker
                   p.ltp AS stored_ltp, p.unrealised AS stored_unrealised,
                   CONVERT_TZ(p.updated_at,'+00:00','+05:30') AS ltp_ist,
                   CONVERT_TZ(p.entry_time,'+00:00','+05:30') AS entry_ist
              FROM paper_positions p
              JOIN users u ON u.id = p.user_id
              LEFT JOIN active_trade_monitors m
                ON m.id = (SELECT MAX(m2.id) FROM active_trade_monitors m2
                            WHERE m2.user_id = p.user_id
                              AND m2.symbol = p.symbol
                              AND m2.status = 'OPEN')
             WHERE {where}
             ORDER BY u.samco_uid, p.entry_time DESC""", params)

    out: list[dict[str, Any]] = []
    for r in rows:
        entry = float(r["entry_price"] or 0)
        out.append({
            "uid": r["uid"], "id": int(r["id"]),
            "symbol": r["symbol"], "exchange": r["exchange"],
            "side": r["side"], "qty": int(r["qty"] or 0),
            "lotSize": int(r["lot_size"] or 0) or None,
            "entry": round(entry, 2),
            "sl": float(r["sl"]) if r["sl"] is not None else None,
            "target": float(r["target"]) if r["target"] is not None else None,
            "peak": float(r["peak_ltp"]) if r["peak_ltp"] is not None else None,
            "trailActive": bool(r["trail_active"]),
            "generator": r["generator"], "convictionPct": r["conviction_pct"],
            "thesis": r["thesis"], "underlying": r["underlying"],
            "entryTime": str(r["entry_ist"]) if r["entry_ist"] else None,
            # SEED FROM THE STORED PRICE, NEVER FROM None (fixed 2026-09-02).
            #
            # These used to start as None and were filled ONLY by the live
            # requote below. That requote runs inside an ADMIN request, which
            # carries no bound Samco session, so it raised
            # `samco3 session not bound` on every call, the except swallowed it,
            # and the portal rendered "—" in LTP and P&L for every row while the
            # panel's own header still showed the position count. A price the
            # database already had, refreshed seconds earlier by the monitor,
            # was being thrown away.
            #
            # `paper_positions.ltp` / `.unrealised` are maintained by
            # `paper_broker.refresh_ltps()` on the monitor loop and are the same
            # numbers the user's own dashboard renders. So they are the BASE and
            # the requote is an optional upgrade: if the live call works we
            # overwrite with fresher marks, and if it fails the column still
            # shows a real price. The panel can no longer go blank while a price
            # exists anywhere in the system.
            "ltp": (round(float(r["stored_ltp"]), 2)
                    if r.get("stored_ltp") is not None and float(r["stored_ltp"]) > 0
                    else None),
            "pnl": (round(float(r["stored_unrealised"]), 2)
                    if r.get("stored_unrealised") is not None else None),
            "livePriced": False,
            "ltpSource": ("stored" if r.get("stored_ltp") is not None
                          and float(r["stored_ltp"] or 0) > 0 else "none"),
            "ltpAsOf": str(r["ltp_ist"]) if r.get("ltp_ist") else None,
        })

    # One batched quote for every open contract across all accounts — an UPGRADE
    # over the stored marks above, never a prerequisite for them.
    try:
        from app.services import samco3 as _s3
        toks = sorted({str(x["symbol"]) for x in out if x.get("symbol")})
        if toks:
            quotes = {str(q.get("token") or q.get("sym") or ""): q
                      for q in await _s3.multi_quote(toks)}
            for x in out:
                q = quotes.get(str(x["symbol"])) or {}
                ltp = float(q.get("ltp") or 0)
                if ltp > 0:
                    x["ltp"] = round(ltp, 2)
                    sign = -1 if (x["side"] or "BUY").upper() == "SELL" else 1
                    x["pnl"] = round((ltp - x["entry"]) * x["qty"] * sign, 2)
                    x["livePriced"] = True
                    x["ltpSource"] = "live"
    except Exception as e:  # noqa: BLE001 — stored marks already answer the question
        log.info("admin_paper_positions_reprice_failed", err=str(e)[:120],
                 detail="falling back to stored paper_positions.ltp — rows stay priced")

    by_uid: dict[str, dict[str, Any]] = {}
    for x in out:
        acc = by_uid.setdefault(x["uid"], {"uid": x["uid"], "positions": [],
                                           "openMtm": 0.0, "priced": 0})
        acc["positions"].append(x)
        if x["pnl"] is not None:
            acc["openMtm"] = round(acc["openMtm"] + x["pnl"], 2)
            acc["priced"] += 1

    # Today's realised paper P&L per account, so the card reads like the live
    # one: realised + open, both for the same book.
    realised = await db.query(
        """SELECT u.samco_uid AS uid, COUNT(*) n, ROUND(SUM(pt.pnl),2) net
             FROM paper_trades pt JOIN users u ON u.id = pt.user_id
            WHERE pt.exit_time IS NOT NULL
              AND DATE(CONVERT_TZ(pt.exit_time,'+00:00','+05:30')) = CURDATE()
            GROUP BY u.samco_uid""", {})
    for r in realised:
        acc = by_uid.setdefault(r["uid"], {"uid": r["uid"], "positions": [],
                                           "openMtm": 0.0, "priced": 0})
        acc["closedToday"] = int(r["n"] or 0)
        acc["realisedToday"] = float(r["net"] or 0)

    # Today's CLOSED paper trades, per account. Without them the tab is empty
    # for most of the session — the paper book turns over fast and is usually
    # flat between entries (0 open against 60 closed on 14-Aug), so "what is
    # open" alone would answer almost nothing.
    closed_rows = await db.query(
        f"""SELECT u.samco_uid AS uid, pt.symbol, pt.exchange, pt.side, pt.qty,
                   pt.entry_price, pt.exit_price, pt.exit_reason, pt.pnl,
                   pt.generator, pt.conviction_pct,
                   pt.excluded_from_learning AS excluded,
                   CONVERT_TZ(pt.entry_time,'+00:00','+05:30') AS entry_ist,
                   CONVERT_TZ(pt.exit_time,'+00:00','+05:30')  AS exit_ist
              FROM paper_trades pt JOIN users u ON u.id = pt.user_id
             WHERE pt.exit_time IS NOT NULL
               AND DATE(CONVERT_TZ(pt.exit_time,'+00:00','+05:30')) = CURDATE()
               {"AND u.samco_uid = :t" if target else ""}
             ORDER BY pt.exit_time DESC""", params)
    for r in closed_rows:
        acc = by_uid.setdefault(r["uid"], {"uid": r["uid"], "positions": [],
                                           "openMtm": 0.0, "priced": 0})
        acc.setdefault("closed", []).append({
            "symbol": r["symbol"], "exchange": r["exchange"], "side": r["side"],
            "qty": int(r["qty"] or 0),
            "entry": float(r["entry_price"] or 0),
            "exit": float(r["exit_price"] or 0),
            "exitReason": r["exit_reason"],
            "pnl": float(r["pnl"] or 0),
            "generator": r["generator"], "convictionPct": r["conviction_pct"],
            "excluded": bool(r["excluded"]),
            "entryTime": str(r["entry_ist"]) if r["entry_ist"] else None,
            "exitTime": str(r["exit_ist"]) if r["exit_ist"] else None,
        })

    for acc in by_uid.values():
        acc.setdefault("closedToday", 0)
        acc.setdefault("realisedToday", 0.0)
        acc.setdefault("closed", [])
        acc["dayTotal"] = round(acc["realisedToday"] + acc["openMtm"], 2)
        # The three numbers that decide profitability, for THIS account today.
        # Win rate alone has repeatedly pointed the wrong way on this book.
        cl = acc["closed"]
        wins = [c["pnl"] for c in cl if c["pnl"] > 0]
        loss = [c["pnl"] for c in cl if c["pnl"] <= 0]
        aw = sum(wins) / len(wins) if wins else 0.0
        al = sum(loss) / len(loss) if loss else 0.0
        rr = round(abs(aw / al), 3) if al else None
        win_pct = round(len(wins) / len(cl) * 100, 1) if cl else None
        be = round(100 / (1 + rr), 1) if rr else None
        acc["stats"] = {
            "winPct": win_pct, "avgWin": round(aw, 2), "avgLoss": round(al, 2),
            "rr": rr, "breakevenPct": be,
            "edge": round(win_pct - be, 2) if (win_pct is not None and be) else None,
            "best": round(max((c["pnl"] for c in cl), default=0), 2),
            "worst": round(min((c["pnl"] for c in cl), default=0), 2),
        }

    return {"success": True,
            "accounts": sorted(by_uid.values(), key=lambda a: a["uid"]),
            "openTotal": len(out)}


@router.get("/pnl-calendar")
async def admin_pnl_calendar(
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
    uid: str = Depends(require_profile),
    target: str = Query("", description="samco uid; blank = all accounts combined"),
    book: str = Query("paper", description="paper | live | both"),
    days: int = Query(180, ge=7, le=800),
) -> dict[str, Any]:
    """Daily P&L per calendar day, for the admin calendar.

    Shaped to feed the SAME `PTCalendar` the user already reads on their own
    dashboard (date / pnl / trades / wins / losses / winRate), so the admin view
    is the familiar grid rather than a second thing to learn.

    THE TWO BOOKS ARE NEVER SUMMED unless explicitly asked for, and even then
    they are summed here rather than upstream, because they answer different
    questions and live in different time bases: `paper_trades` stamps UTC from
    Python, `live_positions` stamps IST from MySQL NOW(). Both are converted to
    IST so a "day" means the same thing on both sides — without that, trades
    after 18:30 IST land on the wrong calendar square for paper only, which is
    exactly the kind of error a calendar makes invisible.

    Quarantined rows are INCLUDED: this is a P&L view, and the money moved. The
    learning aggregates exclude them; a calendar that quietly disagreed with the
    account's own P&L would be worse than one that shows an ugly day.
    """
    _require_admin(adminToken)
    b = (book or "paper").lower()
    if b not in ("paper", "live", "both"):
        raise ValidationError("book must be paper, live or both")

    params: dict[str, Any] = {}
    acct_p = ""
    acct_l = ""
    if target:
        params["t"] = target
        acct_p = " AND u.samco_uid = :t"
        acct_l = " AND u.samco_uid = :t"

    agg: dict[str, dict[str, float]] = {}

    def _add(d: str, pnl: float, win: bool) -> None:
        c = agg.setdefault(d, {"pnl": 0.0, "trades": 0, "wins": 0, "losses": 0})
        c["pnl"] += pnl
        c["trades"] += 1
        if win:
            c["wins"] += 1
        else:
            c["losses"] += 1

    if b in ("paper", "both"):
        for r in await db.query(
            f"""SELECT DATE(CONVERT_TZ(pt.exit_time,'+00:00','+05:30')) d,
                       pt.pnl
                  FROM paper_trades pt JOIN users u ON u.id = pt.user_id
                 WHERE pt.exit_time IS NOT NULL
                   AND CONVERT_TZ(pt.exit_time,'+00:00','+05:30')
                       >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
                   {acct_p}""", params):
            _add(str(r["d"]), float(r["pnl"] or 0), float(r["pnl"] or 0) > 0)

    if b in ("live", "both"):
        # REAL MONEY COMES FROM THE BROKER'S OWN DAY FIGURE (2026-08-18,
        # operator directive: "for the real trade P&L should be based on the
        # samco app at the end of the market").
        #
        # `live_day_truth` stores the broker's daysPnL once per session — the
        # exact number the Samco app shows, net of charges. Summing our own
        # closed rows instead gave a different answer on every single day:
        # AB10001 read -Rs 58,223 from 308 rows against the broker's -Rs 15,761
        # over 30 days, and 17-Aug showed -Rs 7,425 where the app said -Rs 399.
        # Our per-trade rows are GROSS, estimate charges, and have carried
        # duplicate rows from the adoption race — three reasons they can never
        # reconcile to the app.
        #
        # Trade COUNTS still come from our own rows: the truth table records a
        # day's money, not its activity.
        truth_days: set[str] = set()
        for r in await db.query(
            f"""SELECT d.day AS d, d.pnl_inr AS pnl
                  FROM live_day_truth d JOIN users u ON u.id = d.user_id
                 WHERE d.day >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
                   {acct_l}""", params):
            day = str(r["d"])
            truth_days.add(day)
            c = agg.setdefault(day, {"pnl": 0.0, "trades": 0, "wins": 0, "losses": 0})
            c["pnl"] += float(r["pnl"] or 0)
            c["truth"] = 1.0

        for r in await db.query(
            f"""SELECT DATE(lp.closed_at) d, lp.pnl
                  FROM live_positions lp JOIN users u ON u.id = lp.user_id
                 WHERE lp.status = 'CLOSED' AND lp.closed_at IS NOT NULL
                   AND lp.closed_at >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
                   {acct_l}""", params):
            day = str(r["d"])
            pnl = float(r["pnl"] or 0)
            if day in truth_days:
                # The broker already gave this day's money — count the trade,
                # do not add our own figure on top of it.
                c = agg.setdefault(day, {"pnl": 0.0, "trades": 0, "wins": 0, "losses": 0})
                c["trades"] += 1
                if pnl > 0:
                    c["wins"] += 1
                else:
                    c["losses"] += 1
            else:
                # No broker row for this day (it predates day-truth recording,
                # or the snapshot was missed). Fall back to our own book and
                # mark it, so a gap can never silently read as a real zero.
                _add(day, pnl, pnl > 0)

    daily = []
    for d in sorted(agg):
        c = agg[d]
        n = int(c["trades"])
        daily.append({
            "date": d, "pnl": round(c["pnl"], 2), "trades": n,
            "wins": int(c["wins"]), "losses": int(c["losses"]),
            "winRate": round(c["wins"] / n * 100, 1) if n else 0.0,
            # True when the money came from the broker's own day figure.
            "brokerTruth": bool(c.get("truth")),
        })

    wins = [x for x in daily if x["pnl"] > 0]
    losses = [x for x in daily if x["pnl"] < 0]
    tot = sum(x["pnl"] for x in daily)
    best = max(daily, key=lambda x: x["pnl"]) if daily else None
    worst = min(daily, key=lambda x: x["pnl"]) if daily else None
    return {
        "success": True, "book": b, "account": target or "all", "days": days,
        "daily": daily,
        "summary": {
            "net": round(tot, 2),
            "tradingDays": len(daily),
            "greenDays": len(wins), "redDays": len(losses),
            "dayWinPct": round(len(wins) / len(daily) * 100, 1) if daily else None,
            "avgDay": round(tot / len(daily), 2) if daily else 0.0,
            "bestDay": best, "worstDay": worst,
            "trades": sum(x["trades"] for x in daily),
        },
    }


@router.get("/stream-health")
async def admin_stream_health(
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
    uid: str = Depends(require_profile),
    limit: int = Query(120, ge=1, le=1000),
) -> dict[str, Any]:
    """Was the price feed streaming — now, and for the whole session?

    A point-in-time green dot cannot answer the second half, which is the half
    that matters: the failure being guarded against is a feed that stalls
    mid-session while every screen keeps showing its last values. So this
    returns the recorded probe history alongside the live reading, and a
    coverage percentage for today's market hours.

    `moved` is the column to read. A connected stream carrying identical prices
    is indistinguishable from a dead one to the operator watching it.
    """
    _require_admin(adminToken)
    from app.services import stream_health
    live = await stream_health.probe()          # authoritative: in-process
    return {"success": True, "live": live,
            "session": await stream_health.session_summary(),
            "history": await stream_health.recent(limit)}


@router.get("/win-ratio")
async def admin_win_ratio(
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
    uid: str = Depends(require_profile),
    account: str = Query("", description="samco uid; blank = all accounts"),
    generator: str = Query("", description="blank = all generators"),
    days: int = Query(90, ge=7, le=400),
) -> dict[str, Any]:
    """Win ratio and EDGE by day, week and month — "where do we stand".

    WIN RATIO ALONE CANNOT ANSWER THAT, and the panel would mislead if it
    showed only win%. This book has repeatedly run a 70%+ win rate while losing
    money: on 13-Aug it won 71.3% of 150 trades and lost Rs 38,727, because a
    win paid Rs 338 and a loss cost Rs 1,743. So every row here carries the
    three numbers that decide profitability together:

        R:R        avg win / avg loss
        breakeven  the win% this R:R REQUIRES, = 100/(1+R:R)
        edge       win% - breakeven%, the only column that is a verdict

    A green win% next to a negative edge is the single most important thing
    this panel can show, because that combination is what every losing week
    here has looked like.

    Paper and real are reported side by side but never summed: they answer
    different questions (paper measures the strategy, live measures the money)
    and they live in different time bases — paper_trades stamps UTC from
    Python, live_positions stamps IST from MySQL NOW(). Both are converted to
    IST here so the buckets line up.

    Quarantined rows (`excluded_from_learning`) are omitted, for the same
    reason the learning agent omits them: they record a defect, not an outcome.
    """
    _require_admin(adminToken)

    acct_p: dict[str, Any] = {}
    paper_where, live_where = "", ""
    if account:
        acct_p["acct"] = account
        paper_where += " AND u.samco_uid = :acct"
        live_where += " AND u.samco_uid = :acct"
    if generator:
        acct_p["gen"] = generator
        paper_where += " AND pt.generator = :gen"
        live_where += " AND lp.generator = :gen"

    # IST is the trading day. Paper stores UTC, live stores IST already.
    P_IST = "CONVERT_TZ(pt.exit_time,'+00:00','+05:30')"
    L_IST = "lp.closed_at"

    def _bucket(col: str, grain: str) -> str:
        if grain == "day":
            return f"DATE({col})"
        if grain == "week":
            return f"DATE(DATE_SUB({col}, INTERVAL WEEKDAY({col}) DAY))"
        return f"DATE_FORMAT({col},'%Y-%m-01')"

    async def _series(book: str, grain: str) -> list[dict[str, Any]]:
        if book == "paper":
            sql = f"""
                SELECT {_bucket(P_IST, grain)} b, COUNT(*) n, SUM(pt.pnl>0) w,
                       ROUND(AVG(CASE WHEN pt.pnl>0 THEN pt.pnl END),2) aw,
                       ROUND(AVG(CASE WHEN pt.pnl<0 THEN pt.pnl END),2) al,
                       ROUND(SUM(pt.pnl),2) net
                FROM paper_trades pt JOIN users u ON u.id = pt.user_id
                WHERE pt.exit_time IS NOT NULL
                  AND pt.excluded_from_learning = 0
                  AND {P_IST} >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
                  {paper_where}
                GROUP BY b ORDER BY b DESC"""
        else:
            sql = f"""
                SELECT {_bucket(L_IST, grain)} b, COUNT(*) n, SUM(lp.pnl>0) w,
                       ROUND(AVG(CASE WHEN lp.pnl>0 THEN lp.pnl END),2) aw,
                       ROUND(AVG(CASE WHEN lp.pnl<0 THEN lp.pnl END),2) al,
                       ROUND(SUM(lp.pnl),2) net
                FROM live_positions lp JOIN users u ON u.id = lp.user_id
                WHERE lp.status = 'CLOSED' AND lp.closed_at IS NOT NULL
                  AND {L_IST} >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
                  {live_where}
                GROUP BY b ORDER BY b DESC"""
        rows = await db.query(sql, dict(acct_p))
        return [_score(r) for r in rows]

    out: dict[str, Any] = {"success": True, "days": days,
                           "account": account or "all",
                           "generator": generator or "all"}
    for grain in ("day", "week", "month"):
        out[grain] = {"paper": await _series("paper", grain),
                      "live": await _series("live", grain)}

    # Per-generator standing, over the whole window — which engines earn.
    gen_rows = await db.query(f"""
        SELECT COALESCE(pt.generator,'(none)') g, COUNT(*) n, SUM(pt.pnl>0) w,
               ROUND(AVG(CASE WHEN pt.pnl>0 THEN pt.pnl END),2) aw,
               ROUND(AVG(CASE WHEN pt.pnl<0 THEN pt.pnl END),2) al,
               ROUND(SUM(pt.pnl),2) net
        FROM paper_trades pt JOIN users u ON u.id = pt.user_id
        WHERE pt.exit_time IS NOT NULL AND pt.excluded_from_learning = 0
          AND {P_IST} >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY) {paper_where}
        GROUP BY g ORDER BY net DESC""", dict(acct_p))
    out["byGenerator"] = [dict(_score(r), generator=r["g"]) for r in gen_rows]

    # ── shapes for the charts ────────────────────────────────────────────
    # WHERE trades end up (exit reason) and WHEN they are taken (hour of day).
    # Both are signed magnitudes, so both are read against a zero baseline
    # rather than as a share of a whole — a losing bucket is not "a slice of
    # the losses", it is a negative number, and a part-to-whole form would
    # hide the sign.
    out["byExitReason"] = [
        dict(_score(r), reason=r["b"] or "—")
        for r in await db.query(f"""
            SELECT pt.exit_reason b, COUNT(*) n, SUM(pt.pnl>0) w,
                   ROUND(AVG(CASE WHEN pt.pnl>0 THEN pt.pnl END),2) aw,
                   ROUND(AVG(CASE WHEN pt.pnl<0 THEN pt.pnl END),2) al,
                   ROUND(SUM(pt.pnl),2) net
              FROM paper_trades pt JOIN users u ON u.id = pt.user_id
             WHERE pt.exit_time IS NOT NULL AND pt.excluded_from_learning = 0
               AND {P_IST} >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
               {paper_where}
             GROUP BY pt.exit_reason ORDER BY net""", dict(acct_p))]

    # Hour of day is CYCLICAL, which is the one shape a radial layout reads
    # better than a bar: 09:00 sits next to 15:00 on a clock the way it does
    # in a session, and the eye reads "mornings bleed, afternoons don't"
    # without tracking an axis.
    out["byHour"] = [
        dict(_score(r), hour=int(r["b"]))
        for r in await db.query(f"""
            SELECT HOUR({P_IST}) b, COUNT(*) n, SUM(pt.pnl>0) w,
                   ROUND(AVG(CASE WHEN pt.pnl>0 THEN pt.pnl END),2) aw,
                   ROUND(AVG(CASE WHEN pt.pnl<0 THEN pt.pnl END),2) al,
                   ROUND(SUM(pt.pnl),2) net
              FROM paper_trades pt JOIN users u ON u.id = pt.user_id
             WHERE pt.exit_time IS NOT NULL AND pt.excluded_from_learning = 0
               AND {P_IST} >= DATE_SUB(CURDATE(), INTERVAL {int(days)} DAY)
               {paper_where}
             GROUP BY b ORDER BY b""", dict(acct_p))]

    q = await db.query_one(
        "SELECT COUNT(*) n, ROUND(SUM(pnl),2) net FROM paper_trades "
        "WHERE excluded_from_learning = 1", {})
    out["quarantined"] = {"trades": int((q or {}).get("n") or 0),
                          "pnl": float((q or {}).get("net") or 0),
                          "note": "stop never fired — excluded from every "
                                  "figure above; see monitor.py 2026-08-14"}
    return out


@router.get("/day")
async def admin_day(
    target: str = Query(..., description="account uid"),
    adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
) -> dict[str, Any]:
    """Everything that happened for one account today, for an admin.

    Added 2026-08-05. The portal could show an account's CURRENT positions and
    settings but nothing about its DAY — no entries, no exits, no reasons, no
    blocked signals. So when a user asked "what did the system do for me today?"
    the admin had to read the database by hand. That is the question an operator
    actually needs answered, and it needs to be answerable per account.

    Read-only. Covers both books: the live sleeve and the paper book.
    """
    _require_admin(adminToken)
    from app.repositories import users as _u
    user_id = await _u.ensure_user(target)

    live = await db.query(
        """SELECT sym, display, side, qty, entry_price, exit_price, pnl, status,
                  exit_reason, why, generator, conviction_pct, opened_at, closed_at
           FROM live_positions
           WHERE user_id = :u AND DATE(opened_at) = CURDATE()
           ORDER BY id DESC""", {"u": user_id})

    paper = await db.query(
        """SELECT symbol, side, qty, lot_size, entry_price, exit_price, pnl,
                  exit_reason, generator, conviction_pct, thesis,
                  entry_time, exit_time
           FROM paper_trades
           WHERE user_id = :u
             AND DATE(CONVERT_TZ(entry_time,'+00:00','+05:30')) = CURDATE()
           ORDER BY id DESC""", {"u": user_id})

    open_paper = await db.query(
        """SELECT symbol, side, qty, entry_price, ltp, unrealised, product,
                  exchange, generator, conviction_pct, entry_time
           FROM paper_positions WHERE user_id = :u AND status = 'OPEN'
           ORDER BY entry_time DESC""", {"u": user_id})

    # TWO TIME BASES IN ONE DATABASE (2026-08-12 fix). `paper_trades` is written
    # by Python as `datetime.now(timezone.utc)` — UTC. `live_positions` is
    # written by MySQL `NOW()` / CURRENT_TIMESTAMP — the DB server's clock, IST.
    # Both were emitted as NAIVE ISO strings, so the UI (which appends "Z" and
    # renders in Asia/Kolkata) added +5:30 to the live rows on top of a time
    # that was already IST: today's MCX entry at 09:51 IST displayed as 15:21,
    # and every live row read 5½ hours into the future. The filters above
    # already knew about this split (note the CONVERT_TZ on the paper query and
    # its absence here); only the OUTPUT was ambiguous. Stamp the zone
    # explicitly per source so nothing downstream has to guess.
    def _iso_utc(v: Any) -> Any:
        return (v.replace(tzinfo=timezone.utc).isoformat()
                if hasattr(v, "isoformat") else v)

    def _iso_ist(v: Any) -> Any:
        return (v.replace(tzinfo=ZoneInfo("Asia/Kolkata")).isoformat()
                if hasattr(v, "isoformat") else v)

    def _f(v: Any) -> float | None:
        return float(v) if v is not None else None

    # An ADOPTED row is a trade the operator placed themselves at the broker;
    # the engine only tracks and manages it. Blending those into "live P&L"
    # makes the engine's own result unmeasurable — which is the one thing this
    # panel exists to show — so they are counted separately.
    _ADOPTED_MARK = "manually opened"

    def _is_adopted(r: dict) -> bool:
        return _ADOPTED_MARK in str(r.get("why") or "").lower()

    live_rows = [{
        "symbol": r.get("display") or r.get("sym"), "side": r.get("side"),
        "qty": r.get("qty"), "entry": _f(r.get("entry_price")),
        "exit": _f(r.get("exit_price")), "pnl": _f(r.get("pnl")),
        "status": r.get("status"), "exitReason": r.get("exit_reason"),
        "why": r.get("why"), "generator": r.get("generator"),
        "conviction": _f(r.get("conviction_pct")),
        "adopted": _is_adopted(r),
        "openedAt": _iso_ist(r.get("opened_at")), "closedAt": _iso_ist(r.get("closed_at")),
    } for r in live]

    paper_rows = [{
        "symbol": r.get("symbol"), "side": r.get("side"), "qty": r.get("qty"),
        "lotSize": r.get("lot_size"),
        "entry": _f(r.get("entry_price")), "exit": _f(r.get("exit_price")),
        "pnl": _f(r.get("pnl")), "exitReason": r.get("exit_reason"),
        "generator": r.get("generator"), "conviction": _f(r.get("conviction_pct")),
        "thesis": r.get("thesis"),
        "entryTime": _iso_utc(r.get("entry_time")), "exitTime": _iso_utc(r.get("exit_time")),
    } for r in paper]

    open_rows = [{
        "symbol": r.get("symbol"), "side": r.get("side"), "qty": r.get("qty"),
        "entry": _f(r.get("entry_price")), "ltp": _f(r.get("ltp")),
        "unrealised": _f(r.get("unrealised")), "product": r.get("product"),
        "exchange": r.get("exchange"), "generator": r.get("generator"),
        "conviction": _f(r.get("conviction_pct")), "entryTime": _iso_utc(r.get("entry_time")),
    } for r in open_paper]

    _live_closed = [x for x in live_rows if x["status"] == "CLOSED"]
    live_pnl = sum(x["pnl"] or 0 for x in _live_closed)
    engine_closed = [x for x in _live_closed if not x["adopted"]]
    adopted_closed = [x for x in _live_closed if x["adopted"]]
    paper_pnl = sum(x["pnl"] or 0 for x in paper_rows)
    unreal = sum(x["unrealised"] or 0 for x in open_rows)

    # Per-generator attribution: which brain actually produced the day's result.
    # NOW COVERS BOTH BOOKS (2026-08-12). This read `paper_rows` only, while
    # sitting directly above the LIVE trade table — so a day whose real money
    # came from bounce-news (TITAN, M&M, MCX, ASIANPAINT) was attributed
    # entirely to index-trend, because that is what the PAPER book happened to
    # trade. `live_positions.generator` has existed since 08-10; it was simply
    # never read here. Adopted rows carry no generator by definition — they are
    # the operator's own trades — so they group under "manual (operator)"
    # instead of silently inflating whichever brain sorts first.
    by_gen: dict[tuple[str, str], dict[str, Any]] = {}

    def _attribute(rows: list[dict[str, Any]], book: str) -> None:
        for r in rows:
            if book == "live" and r.get("adopted"):
                g = "manual (operator)"
            else:
                g = r.get("generator") or "unattributed"
            b = by_gen.setdefault((g, book),
                                  {"generator": g, "book": book,
                                   "trades": 0, "pnl": 0.0, "wins": 0})
            b["trades"] += 1
            b["pnl"] += r.get("pnl") or 0
            b["wins"] += 1 if (r.get("pnl") or 0) > 0 else 0

    _attribute(paper_rows, "paper")
    _attribute(_live_closed, "live")

    # PERFORMANCE STATS PER BOOK (2026-08-12, user request). The panel showed
    # counts and a P&L total but nothing about the DISTRIBUTION — and the
    # distribution is the whole story for this book. A day can be 12 wins and
    # 1 loss and still finish flat, which is exactly what happened on 12-Aug,
    # and no number on this page said so.
    #
    # R:R and the breakeven win rate are included because they are the pair
    # that actually decides profitability: at R:R 0.22 you need an 82% hit
    # rate just to break even, so "92% wins" means nothing on its own.
    # edgePts = winPct − breakevenPct is the single number worth watching:
    # positive is a real edge, negative loses money however good the hit rate.
    def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
        pnls = [float(r.get("pnl") or 0) for r in rows]
        if not pnls:
            return {"trades": 0, "wins": 0, "losses": 0, "winPct": None,
                    "avgWin": None, "avgLoss": None, "best": None, "worst": None,
                    "rr": None, "breakevenPct": None, "edgePts": None, "total": 0.0}
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        win_pct = round(len(wins) / len(pnls) * 100, 1)
        avg_win = round(sum(wins) / len(wins), 2) if wins else None
        avg_loss = round(sum(losses) / len(losses), 2) if losses else None
        rr = (round(avg_win / abs(avg_loss), 3)
              if (avg_win and avg_loss and avg_loss != 0) else None)
        be = round(100.0 / (1.0 + rr), 1) if rr else None
        return {
            "trades": len(pnls), "wins": len(wins), "losses": len(losses),
            "winPct": win_pct, "avgWin": avg_win, "avgLoss": avg_loss,
            "best": round(max(pnls), 2), "worst": round(min(pnls), 2),
            "rr": rr, "breakevenPct": be,
            "edgePts": round(win_pct - be, 1) if be is not None else None,
            "total": round(sum(pnls), 2),
        }

    return {
        "success": True, "uid": target,
        "summary": {
            "liveClosed": len(_live_closed),
            "liveOpen": len([x for x in live_rows if x["status"] != "CLOSED"]),
            "livePnl": round(live_pnl, 2),
            # The engine's OWN result, and the operator's, kept apart.
            "liveEngineClosed": len(engine_closed),
            "liveEnginePnl": round(sum(x["pnl"] or 0 for x in engine_closed), 2),
            "liveAdoptedClosed": len(adopted_closed),
            "liveAdoptedPnl": round(sum(x["pnl"] or 0 for x in adopted_closed), 2),
            "paperClosed": len(paper_rows),
            "paperPnl": round(paper_pnl, 2),
            "paperOpen": len(open_rows),
            "paperUnrealised": round(unreal, 2),
        },
        "byGenerator": sorted(by_gen.values(), key=lambda v: v["pnl"]),
        "stats": {
            "engine": _stats(engine_closed),
            "manual": _stats(adopted_closed),
            "paper": _stats(paper_rows),
        },
        "live": live_rows, "paperClosed": paper_rows, "paperOpen": open_rows,
    }


@router.get("/activity")
async def activity(uid: str = Depends(require_profile),
                   limit: int = Query(80, le=300)) -> dict[str, Any]:
    """Time-ordered feed of every entry and exit across ALL accounts, both books.

    The admin console's core surface (requested 2026-08-11): every incident on
    10-11 Aug — cap blocking, funds 401s, window gating — was diagnosed by
    grepping ANSI logs; this puts the order flow itself on one page. Gate
    REFUSALS still live only in the log (persisting them is the next step and
    needs a table); entries/exits are the durable truth and ship first.
    """
    # the refusals table is created lazily by the first refusal — the feed must
    # not 500 before one has ever happened
    await db.execute(
        """CREATE TABLE IF NOT EXISTS live_refusals (
             id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
             ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
             uid VARCHAR(24) NOT NULL, sym VARCHAR(64) NULL,
             gate VARCHAR(48) NOT NULL, reason VARCHAR(300) NULL,
             INDEX idx_ts (ts)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    rows = await db.query(
        """SELECT * FROM (
             -- every text column pinned: live_positions and paper_trades do not
             -- share a collation and MySQL refuses the UNION otherwise (1271) —
             -- the same trap as learn_queue, hit twice on 2026-08-11.
             SELECT 'live' COLLATE utf8mb4_unicode_ci AS book, u.samco_uid COLLATE utf8mb4_unicode_ci AS account,
                    COALESCE(p.display, p.sym) COLLATE utf8mb4_unicode_ci AS symbol,
                    p.side COLLATE utf8mb4_unicode_ci AS side, p.qty,
                    p.entry_price, p.exit_price, p.pnl,
                    p.exit_reason COLLATE utf8mb4_unicode_ci AS exit_reason,
                    p.generator COLLATE utf8mb4_unicode_ci AS generator,
                    LEFT(p.why, 160) COLLATE utf8mb4_unicode_ci AS why,
                    p.opened_at, p.closed_at, p.ord_num COLLATE utf8mb4_unicode_ci AS ord_num
               FROM live_positions p JOIN users u ON u.id = p.user_id
              WHERE DATE(p.opened_at) = CURDATE() OR DATE(p.closed_at) = CURDATE()
             UNION ALL
             SELECT 'paper' COLLATE utf8mb4_unicode_ci, u.samco_uid COLLATE utf8mb4_unicode_ci,
                    COALESCE(pt.underlying, pt.symbol) COLLATE utf8mb4_unicode_ci, pt.side COLLATE utf8mb4_unicode_ci, pt.qty,
                    pt.entry_price, pt.exit_price, pt.pnl, pt.exit_reason COLLATE utf8mb4_unicode_ci,
                    pt.generator COLLATE utf8mb4_unicode_ci, LEFT(pt.thesis, 160) COLLATE utf8mb4_unicode_ci,
                    pt.entry_time, pt.exit_time, NULL
               FROM paper_trades pt JOIN users u ON u.id = pt.user_id
              -- IST day, matching /day and daily_learning. paper_trades is
              -- written in UTC (Python) while live_positions is written by
              -- MySQL NOW() in IST, so a bare DATE() here covered a different
              -- set of trades than every other view and the totals disagreed
              -- (-Rs 13,046 in the feed vs -Rs 10,223 in learning_daily).
              WHERE DATE(CONVERT_TZ(pt.entry_time,'+00:00','+05:30')) = CURDATE()
                 OR DATE(CONVERT_TZ(pt.exit_time,'+00:00','+05:30')) = CURDATE()
           ) q ORDER BY COALESCE(q.closed_at, q.opened_at) DESC
           LIMIT :n""", {"n": int(limit)})
    # REFUSALS ARE FETCHED SEPARATELY, AND CAPPED (2026-08-13).
    #
    # They used to sit in the UNION above under the same LIMIT, and they
    # outnumber trades roughly 17 to 1 — today: 2,399 refusals against 143
    # paper trades. Ordered by time, they filled all 300 slots and NO trade of
    # either book reached the feed, so the Overview tab read "+₹0 · 0 exits ·
    # 0 entries" on a day with 143 paper trades and -₹10,223. A feed whose
    # noisiest row type can evict its most important one is not a feed.
    #
    # Trades get the full budget; refusals get their own small allowance, so
    # both are always represented no matter how loud the gates are.
    refusal_rows = await db.query(
        """SELECT r.uid AS account, r.sym AS symbol, r.gate, LEFT(r.reason, 160) AS reason,
                  r.ts
             FROM live_refusals r WHERE DATE(r.ts) = CURDATE()
            ORDER BY r.ts DESC LIMIT :n""", {"n": max(20, int(limit) // 6)})
    events: list[dict[str, Any]] = []
    for r in rows:
        base = {"book": r["book"], "account": r["account"], "symbol": r["symbol"],
                "qty": r["qty"], "generator": r.get("generator"),
                # WHY the desk took it — live rows carry `why` (thesis/adoption
                # note), paper rows the signal thesis. Requested 2026-08-11:
                # "why it has executed the trade is missing".
                "why": r.get("why")}
        # One position row can yield TWO events (entry + exit) — emit both so
        # the feed reads as order flow, not as a positions table.
        if r.get("closed_at") is not None and r.get("exit_reason"):
            if True:
                events.append({**base, "kind": "exit", "t": str(r["closed_at"]),
                               "price": float(r["exit_price"] or 0) or None,
                               "pnl": float(r["pnl"]) if r.get("pnl") is not None else None,
                               "reason": r.get("exit_reason")})
        if r.get("opened_at") is not None:
            events.append({**base, "kind": "entry", "t": str(r["opened_at"]),
                           "price": float(r["entry_price"] or 0) or None,
                           "ordNum": r.get("ord_num")})
    for r in refusal_rows:
        events.append({"book": "live", "account": r["account"], "symbol": r["symbol"],
                       "qty": 0, "generator": None, "kind": "refusal",
                       "t": str(r["ts"]), "gate": r.get("gate"), "why": r.get("reason")})
    events.sort(key=lambda e: e["t"], reverse=True)
    # Trades first when trimming, so a burst of refusals can never push the
    # day's actual order flow out of the response.
    trades = [e for e in events if e["kind"] != "refusal"]
    refusals = [e for e in events if e["kind"] == "refusal"]
    keep = trades[:limit] + refusals[:max(20, limit // 6)]
    keep.sort(key=lambda e: e["t"], reverse=True)
    return {"events": keep,
            "counts": {"trades": len(trades), "refusals": len(refusals)}}


@router.post("/relogin")
async def relogin(adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
                  uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Force a fresh Samco login for every account — the manual rescue button.

    The 08:45–09:25 auto-login cron has failed before (2026-08-11: DNS down for
    the entire retry window; a human ran the script by hand 14 minutes after the
    open). Sessions also die intraday (three 401 episodes in two days). This
    runs the SAME script the cron runs, with --force, so the fix is one click
    in the portal instead of a terminal.
    """
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    import pathlib
    script = pathlib.Path(__file__).resolve().parents[4] / "ops" / "session_refresh.py"
    import sys as _sys
    proc = await asyncio.create_subprocess_exec(
        _sys.executable, str(script), "--force",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=180)
    except asyncio.TimeoutError:
        proc.kill()
        return {"ok": False, "detail": "re-login timed out after 180s — check the server log"}
    import re as _re
    text = _re.sub(r"\x1b\[[0-9;]*m", "", (out or b"").decode(errors="replace"))
    lines = [l for l in text.splitlines()
             if l.startswith(("OK", "FAIL", "WARN", "sessions"))]
    ok = proc.returncode == 0 and not any(l.startswith("FAIL") for l in lines)
    # THE BREAKER LIVES IN THIS PROCESS, THE LOGIN HAPPENED IN ANOTHER
    # (2026-08-19). session_refresh.py runs as a SUBPROCESS: it re-logs in and
    # persists the new session, and every bit of module state it touched dies
    # with it. The server's samco3 circuit breaker is module state here, so a
    # perfectly successful re-login left this process still backing off — the
    # operator pressed the button, saw "ok", and kept getting "samco3 circuit
    # open" for the rest of the cooldown.
    #
    # This is the fourth time in-process state has been mistaken for something
    # a throwaway script can change (stream.stats, fast_peak.stats, the session
    # bind). The button is an admin-gated, deliberate human act that has just
    # proved Samco answers, so it clears the window outright — including a 429
    # one, which the automatic path deliberately serves out.
    from app.services import samco3 as _s3
    was = _s3.circuit_reset(why="admin relogin") if ok else _s3.circuit_state()
    return {"ok": ok, "lines": lines[-10:], "circuitWas": was,
            "circuit": _s3.circuit_state()}


@router.get("/learning")
async def learning(adminToken: str = Query("", description="ITB_ADMIN_TOKEN"),
                   uid: str = Depends(require_profile)) -> dict[str, Any]:
    """What the desk has LEARNED and what changed because of it.

    Requested 2026-08-11: lessons and strategy changes had no surface — the
    ledger vetoed trades and the nightly sweep computed edge, but neither was
    visible anywhere. Two sources: `mistake_ledger` (the learner's rules, with
    hit counts) and `learning_daily` (win rate / R:R / edge per day, incl. the
    LIVE scope added 10-Aug so the REAL book's edge is reported separately).
    """
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    lessons = await db.query(
        """SELECT pattern, segment, underlying, side, action, severity, hits,
                  active, lesson, DATE_FORMAT(last_seen_at, '%Y-%m-%d') AS lastSeen
           FROM mistake_ledger ORDER BY active DESC, hits DESC LIMIT 40""")
    edge = await db.query(
        """SELECT DATE_FORMAT(day, '%Y-%m-%d') AS day, scope, trades, win_pct,
                  rr, breakeven_pct, edge_pts, net_pnl
           FROM learning_daily
           WHERE day >= CURDATE() - INTERVAL 21 DAY
           ORDER BY day, scope""")
    return {"lessons": [dict(r) for r in lessons],
            "edge": [dict(r) for r in edge]}


_HALT_FILE = __import__("pathlib").Path(__file__).resolve().parents[4] / "ops" / "HALT_ALL"


@router.get("/halt")
async def halt_state(adminToken: str = Query(""),
                     uid: str = Depends(require_profile)) -> dict[str, Any]:
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    note = ""
    if _HALT_FILE.exists():
        try:
            note = _HALT_FILE.read_text()[:200].strip()
        except OSError:
            pass
    return {"halted": _HALT_FILE.exists(), "note": note}


@router.get("/real-freeze-public")
async def real_freeze_public(uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Read-only freeze state for the LOCK SCREEN — signed-in session, no admin
    token (the screen is shown before the token is entered).

    It exists so "locked" is a fact read back from the server rather than an
    assumption. The Lock button's freeze call can fail — a 401, a dropped
    request — and a screen that locks anyway would imply a freeze that is not
    in force. Discloses only whether the engine is trading, which the operator
    standing at this screen already knows.
    """
    from app.live_sleeve import freeze as _frz
    return {"frozen": _frz.is_frozen()}


@router.get("/real-freeze")
async def real_freeze_state(adminToken: str = Query(""),
                            uid: str = Depends(require_profile)) -> dict[str, Any]:
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    from app.live_sleeve import freeze as _frz
    frozen, note = _frz.state()
    return {"frozen": frozen, "note": note}


@router.post("/real-freeze")
async def real_freeze_set(on: bool = Body(..., embed=True),
                          adminToken: str = Query(""),
                          uid: str = Depends(require_profile)) -> dict[str, Any]:
    """REAL-MONEY FREEZE — the portal lock, with teeth (2026-08-21).

    Stronger than the fleet halt below: while on, the engine places NO real
    order of any kind — no entries AND no exits. Paper is untouched.

    THE COST IS DELIBERATE AND MUST BE STATED WHEREVER THIS IS SHOWN: open real
    positions have NO STOP LOSS while frozen. The stop is still computed and
    displayed; nothing acts on it. The operator asked for exactly this scope
    with that consequence spelled out.

    A file (ops/REAL_FROZEN) so it survives the several API restarts a day, and
    so it can be cleared from a terminal if the portal itself is down.
    """
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    from datetime import datetime, timezone
    from app.live_sleeve import freeze as _frz
    note = (f"admin portal locked by {uid} at "
            f"{datetime.now(timezone.utc).isoformat()}Z") if on else ""
    res = _frz.set_frozen(on, note)
    # Say how much is riding on it, so the log records the exposure taken on.
    try:
        from app.live_sleeve import book as _book
        from app.repositories import users as _ud
        n = 0
        for u in await _ud.list_users():
            n += len(await _book.open_live_positions(u) or [])
        res["openRealPositions"] = n
        if on and n:
            log.warning("REAL_FREEZE_WITH_OPEN_POSITIONS", positions=n,
                        detail="these have no stop until the portal is unlocked")
    except Exception:  # noqa: BLE001 — the count is informational
        pass
    return res


@router.post("/halt")
async def halt_set(on: bool = Body(..., embed=True),
                   adminToken: str = Query(""),
                   uid: str = Depends(require_profile)) -> dict[str, Any]:
    """FLEET HALT — stop new real entries on every account, every path.

    Writes/removes ops/HALT_ALL, which execute.place_live checks on every
    order. A FILE so the halt survives API restarts; removable by hand
    (`rm ops/HALT_ALL`) if the portal itself is down. Positions stay managed —
    this only refuses NEW entries.
    """
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    from datetime import datetime, timezone
    if on:
        _HALT_FILE.write_text(
            f"halted by admin ({uid}) at {datetime.now(timezone.utc).isoformat()}Z\n")
    else:
        try:
            _HALT_FILE.unlink()
        except FileNotFoundError:
            pass
    return {"halted": _HALT_FILE.exists()}


@router.get("/readiness")
async def readiness(adminToken: str = Query(""),
                    uid: str = Depends(require_profile)) -> dict[str, Any]:
    """GO / NO-GO board for the open — every silent morning failure of 10-12 Aug
    as one green/red cell: prep ran, day rolled over, sessions bound, funds
    present, halt off. Green means trade; any red names the exact blocker."""
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pathlib
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    cells: list[dict[str, Any]] = []

    prep = pathlib.Path(f"/tmp/greenbook-prep-{today}.done")
    cells.append({"name": "Morning prep", "ok": prep.exists(),
                  "detail": (prep.read_text()[:80].strip() if prep.exists()
                             else f"no done-file for {today} — run Re-login")})

    rolled = await db.query(
        """SELECT u.samco_uid AS uid, c.last_rolled_date AS d, c.trades_today AS n
           FROM corpus_accounts c JOIN users u ON u.id = c.user_id
           WHERE u.samco_uid IN ('AB10001','AB10002','AB10003')""")
    stale = [r["uid"] for r in rolled if str(r["d"]) != today]
    cells.append({"name": "Day rollover", "ok": not stale,
                  "detail": ("counters fresh: " + ", ".join(f"{r['uid']} {r['n']}" for r in rolled))
                            if not stale else f"STALE: {', '.join(stale)} — entries will hit yesterday's caps"})

    from app.services import samco_auth
    unbound = []
    for u in ("AB10001", "AB10002", "AB10003"):
        try:
            if not await samco_auth.get_token_for(u):
                unbound.append(u)
        except Exception:  # noqa: BLE001
            unbound.append(u)
    cells.append({"name": "Sessions", "ok": not unbound,
                  "detail": "3/3 bound" if not unbound else f"UNBOUND: {', '.join(unbound)} — Re-login"})

    cells.append({"name": "Fleet halt", "ok": not _HALT_FILE.exists(),
                  "detail": "off — entries allowed" if not _HALT_FILE.exists()
                            else "HALTED — no new entries until resumed"})

    # funds: light read, one account can fail without blanking the board
    funds: list[str] = []
    low = False
    for u in ("AB10001", "AB10002"):
        try:
            from app.services import samco3 as _s3
            own = await samco_auth.get_token_for(u)
            if own:
                _prev = _s3.current_session()
                _s3.set_session(u, own, await samco_auth.get_order_token_for(u))
                try:
                    f = await _s3.account_summary("EQUITY")
                    v = float(f.get("avlToTrade") or 0)
                    funds.append(f"{u} ₹{v:,.0f}")
                    low = low or v < 1000
                finally:
                    if _prev:
                        _s3.set_session(*_prev)
        except Exception:  # noqa: BLE001
            funds.append(f"{u} read-failed")
            low = True
    cells.append({"name": "Real funds", "ok": not low,
                  "detail": " · ".join(funds) or "no reads"})

    return {"asOf": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%H:%M:%S"),
            "go": all(c["ok"] for c in cells), "cells": cells}


@router.get("/replay")
async def replay(sl: float = Query(15.0), target: float = Query(30.0),
                 trail_arm: float = Query(4.0), trail_floor: float = Query(2.5),
                 days: int = Query(8, le=30),
                 adminToken: str = Query(""),
                 uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Parameter sandbox — replay N days of closed paper trades under a
    hypothetical exit geometry, using each trade's recorded peak (MFE).

    HONEST BOUNDS, stated in the response: the book records the PEAK but not
    the trough (no MAE), so a simulated stop only fires where the REAL trade's
    own exit went below it — trades that dipped through the stop and recovered
    are counted as survivors. Numbers are therefore OPTIMISTIC for tight stops;
    the direction of comparisons is still meaningful. This is the same
    hand-analysis used to pick 15/30 on 11-Aug, productised."""
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    rows = await db.query(
        """SELECT entry_price ep, peak_ltp pk, exit_price xp, qty, pnl
           FROM paper_trades
           WHERE exit_time IS NOT NULL AND entry_price > 0 AND peak_ltp IS NOT NULL
             AND DATE(entry_time) >= CURDATE() - INTERVAL :d DAY""", {"d": days})
    sim_net = act_net = 0.0
    sim_w = act_w = n = 0
    for r in rows:
        ep, pk = float(r["ep"]), float(r["pk"])
        xp = float(r["xp"] or 0)
        qty = float(r["qty"] or 0)
        actual = float(r["pnl"] or 0)
        peak_pct = (pk / ep - 1) * 100
        exit_pct = (xp / ep - 1) * 100 if xp else (actual / (ep * qty) * 100 if ep and qty else 0)
        if peak_pct >= target:
            sim_pct = target
        elif peak_pct >= trail_arm:
            sim_pct = max(peak_pct - trail_floor, 0.0)   # trail banks peak−floor
        elif exit_pct <= -sl:
            sim_pct = -sl
        else:
            sim_pct = exit_pct                            # rode to its real exit
        sim = sim_pct / 100 * ep * qty
        # FRICTION (2026-08-11): the sim's biggest flattery was paying nothing.
        # Every simulated round trip pays ~Rs 250 charges; exits that fire as
        # stop-type orders (trail bank or hard stop) additionally fill ~2.27%
        # worse than their trigger (measured on 30d of real stop fills), i.e.
        # about 2.27% of exit notional given back.
        sim -= 250.0
        if peak_pct >= trail_arm or exit_pct <= -sl:
            sim -= 0.0227 * ep * (1 + sim_pct / 100) * qty
        n += 1
        sim_net += sim; act_net += actual
        sim_w += sim >= 0; act_w += actual >= 0
    return {"n": n, "days": days,
            "params": {"sl": sl, "target": target, "trailArm": trail_arm, "trailFloor": trail_floor},
            "sim": {"net": round(sim_net), "winPct": round(100 * sim_w / n, 1) if n else None},
            "actual": {"net": round(act_net), "winPct": round(100 * act_w / n, 1) if n else None},
            "caveat": "friction included (Rs250/trade + 2.27% slip on stop-type exits); still no MAE, so tight stops score optimistically"}


@router.post("/exit-geometry")
async def exit_geometry(sl: float = Body(...), target: float = Body(...),
                        trail_arm: float = Body(...), trail_floor: float = Body(2.5),
                        adminToken: str = Query(""),
                        uid: str = Depends(require_profile)) -> dict[str, Any]:
    """Apply a sandbox geometry to ALL accounts, all segments — the button that
    closes the evidence→action loop (2026-08-11). Same write path the 11-Aug
    hand-changes used (segment_prefs governs live exits). Bounds are sanity
    rails, not strategy: refuse geometry that cannot be meant literally."""
    if not ADMIN_TOKEN or adminToken != ADMIN_TOKEN:
        raise ValidationError("admin token required")
    if not (2 <= sl <= 40 and 3 <= target <= 80 and 1 <= trail_arm <= 20):
        raise ValidationError("geometry out of sane bounds")
    from app.services import segment_prefs as SP
    applied = []
    for u in ("AB10001", "AB10002", "AB10003"):
        for seg in ("INDEX", "STOCK", "MCX"):
            await SP.save(u, seg, sl_pct=sl, target_pct=target,
                          trail_activate_pct=trail_arm, trail_floor_pct=trail_floor)
        applied.append(u)
    return {"ok": True, "applied": applied,
            "geometry": {"sl": sl, "target": target, "trailArm": trail_arm,
                         "trailFloor": trail_floor}}
