"""Health agent — the continuous "is Green Book actually working?" watchdog.

Runs a suite of health + truth checks across six areas (liveness, streaming,
session, execution, integrity, subsystems) and returns a structured report the
dashboard and (later) alerts consume. Every check is best-effort: one that can't
evaluate reports ``warn`` with the error, never crashing the report.

Built 2026-07-20 (user request, "tester agent"). v1 is dashboard/API only;
Telegram alerting + self-healing hooks land in later passes. Reuses the existing
guardrail truth layer (`guardrails._truth_checks`) and the monitor-tick
dead-man's-switch (`watchdog._state`) rather than re-implementing them.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("health-agent")

# Self-healing (roadmap #4). SAFE actions only — reconcile unmanaged positions
# into the exit manager, and alert on expired sessions / criticals. NEVER
# auto-trades or auto-closes. Default on; set ITB_HEAL_ENABLED=0 to make the
# agent purely observational.
_HEAL_ENABLED = os.getenv("ITB_HEAL_ENABLED", "1") not in ("0", "off", "")
_ALERT_COOLDOWN_S = float(os.getenv("ITB_HEAL_ALERT_COOLDOWN_S", "1800"))  # 30 min
_last_alert: dict[tuple[str, str], float] = {}

_DDL = """
CREATE TABLE IF NOT EXISTS health_checks (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL,
  book VARCHAR(8) NOT NULL DEFAULT 'paper',
  overall VARCHAR(12) NOT NULL,
  total INT NOT NULL,
  ok_count INT NOT NULL,
  warnings INT NOT NULL,
  critical INT NOT NULL,
  market_open TINYINT NOT NULL DEFAULT 0,
  failing_json TEXT,
  ran_at DATETIME NOT NULL,
  INDEX idx_user_ran (user_id, ran_at)
)
"""

OK, WARN, CRIT = "ok", "warn", "critical"


def _c(area: str, name: str, status: str, detail: str, fix: str | None = None) -> dict[str, Any]:
    return {"area": area, "name": name, "status": status, "ok": status == OK,
            "detail": detail, "fix": fix}


# ── LIVENESS ────────────────────────────────────────────────────────────────
async def _liveness(uid: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        await db.query_one("SELECT 1 AS x")
        out.append(_c("liveness", "database", OK, "reachable"))
    except Exception as e:  # noqa: BLE001
        out.append(_c("liveness", "database", CRIT, f"unreachable: {str(e)[:100]}",
                      "backend cannot reach MySQL — check DB / DSN"))
    from app.live_sleeve import market_hours
    _mkt = market_hours.is_open("NSE")
    try:
        row = await db.query_one(
            "SELECT generated_at FROM signals_cache c JOIN users u ON u.id=c.user_id "
            "WHERE u.samco_uid=:u ORDER BY generated_at DESC LIMIT 1", {"u": uid})
        if not row or not row.get("generated_at"):
            out.append(_c("liveness", "signals_fresh", WARN if _mkt else OK, "no signals generated yet"))
        else:
            ga = row["generated_at"]
            if isinstance(ga, str):
                ga = datetime.fromisoformat(ga.replace("Z", "+00:00"))
            if ga.tzinfo is None:
                ga = ga.replace(tzinfo=timezone.utc)
            age_min = (datetime.now(timezone.utc) - ga).total_seconds() / 60
            stale = _mkt and age_min > 12
            out.append(_c("liveness", "signals_fresh", WARN if stale else OK,
                          f"last signals {age_min:.0f} min ago",
                          "signal cron may be stalled — check scheduler" if stale else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("liveness", "signals_fresh", WARN, f"could not read: {str(e)[:90]}"))
    return out


# ── STREAMING / MARKET DATA ──────────────────────────────────────────────────
async def _streaming(uid: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    from app.services import samco3, samco_auth
    from app.live_sleeve import market_hours
    _mkt = market_hours.is_open("NSE") or market_hours.is_open("MCX")
    # Bind the user's session so the quote/feed probes read live prices (without
    # this a fresh process reports "session not bound").
    _prev = None
    try:
        _sid = await samco_auth.get_token_for(uid)
        if _sid:
            _prev = samco3.current_session()
            samco3.set_session(uid, _sid, await samco_auth.get_order_token_for(uid))
    except Exception:  # noqa: BLE001
        _prev = None
    try:
        stale = await samco3._arya_feed_stale()
        out.append(_c("streaming", "feed_fresh", (WARN if (stale and _mkt) else OK),
                      "feed stale (no recent ticks)" if stale else "live ticks flowing",
                      "Arya feed stalled — quotes fall back to broker" if stale else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("streaming", "feed_fresh", WARN, f"could not check: {str(e)[:90]}"))
    try:
        q = (await samco3.get_quote("NIFTY")) or {}
        ltp = float(q.get("ltp") or 0)
        out.append(_c("streaming", "quote_probe", OK if ltp > 0 else WARN,
                      f"NIFTY ltp Rs {ltp:,.1f}" if ltp > 0 else "NIFTY quote returned 0",
                      "quote service not returning prices" if ltp <= 0 else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("streaming", "quote_probe", WARN, f"probe failed: {str(e)[:90]}"))
    try:
        rl = samco3.rate_limiter_stats() or {}
        acq = float(rl.get("acquired_total") or 0)
        thr = float(rl.get("throttled_total") or 0)
        pct = (thr / acq * 100) if acq else 0
        out.append(_c("streaming", "api_rate", WARN if pct > 60 else OK,
                      f"{pct:.0f}% of {int(acq)} calls throttled (avg wait {rl.get('avg_wait_ms', 0)}ms)",
                      "throttling high — reduce poll frequency" if pct > 60 else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("streaming", "api_rate", WARN, f"could not read limiter: {str(e)[:80]}"))
    if _prev is not None:
        try:
            samco3.set_session(*_prev)
        except Exception:  # noqa: BLE001
            pass
    return out


# ── SESSION / AUTH ───────────────────────────────────────────────────────────
async def _session(uid: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    from app.services import samco_auth
    from app.live_sleeve import market_hours
    _mkt = market_hours.is_open("NSE") or market_hours.is_open("MCX")
    try:
        qtok = await samco_auth.get_token_for(uid)
        out.append(_c("session", "quote_session", OK if qtok else (WARN if _mkt else OK),
                      "bound" if qtok else "not bound — quotes/margin read 0",
                      "re-login to Samco (session expires daily)" if not qtok else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("session", "quote_session", WARN, f"could not check: {str(e)[:80]}"))
    try:
        otok = await samco_auth.get_order_token_for(uid)
        out.append(_c("session", "order_session", OK if otok else (WARN if _mkt else OK),
                      "bound — orders can be placed" if otok else "not bound — no live orders possible",
                      "re-login to bind the trading session" if not otok else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("session", "order_session", WARN, f"could not check: {str(e)[:80]}"))
    return out


# ── EXECUTION ────────────────────────────────────────────────────────────────
async def _execution(uid: str, book: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    from app.live_sleeve import market_hours
    from app.repositories import corpus as corpus_data
    _can_enter = market_hours.entry_allowed("NSE") or market_hours.entry_allowed("MCX")
    try:
        c = await corpus_data.get_corpus(uid) or {}
        n = int(c.get("trades_today") or 0)
        if n > 0:
            out.append(_c("execution", "trades_firing", OK, f"{n} trade(s) fired today"))
        elif not _can_enter:
            out.append(_c("execution", "trades_firing", OK, "0 today — outside entry window"))
        else:
            from app.live_sleeve import signal_queue
            q = await signal_queue.build(uid, book)
            ready = [cc for v in (q.get("segments") or {}).values()
                     for cc in (v.get("candidates") or []) if cc.get("status") == "ready"]
            if ready:
                out.append(_c("execution", "trades_firing", WARN,
                              f"0 fired but {len(ready)} candidate(s) READY — engine may be stalled",
                              "check the auto-trader cron is ticking"))
            else:
                reasons: dict[str, int] = {}
                for v in (q.get("segments") or {}).values():
                    for cc in (v.get("candidates") or []):
                        w = (cc.get("why") or "").split(" — ")[0].split(":")[0][:40]
                        reasons[w] = reasons.get(w, 0) + 1
                top = ", ".join(f"{k} x{v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])[:3])
                out.append(_c("execution", "trades_firing", OK,
                              f"0 fired — all candidates blocked (legit): {top or 'no signals'}"))
    except Exception as e:  # noqa: BLE001
        out.append(_c("execution", "trades_firing", WARN, f"could not evaluate: {str(e)[:90]}"))
    try:
        from app.services import paper_broker
        pos = await paper_broker.get_positions() or []
        if not pos:
            out.append(_c("execution", "positions_managed", OK, "no open positions"))
        else:
            unmanaged = [p for p in pos if not (p.get("sl") or p.get("stopLoss") or p.get("slPrice"))]
            out.append(_c("execution", "positions_managed", WARN if unmanaged else OK,
                          (f"{len(pos)} open, {len(unmanaged)} without a stop" if unmanaged
                           else f"all {len(pos)} open positions have a stop"),
                          "some positions lack an SL — exit manager may not be tracking them"
                          if unmanaged else None))
    except Exception as e:  # noqa: BLE001
        out.append(_c("execution", "positions_managed", WARN, f"could not read: {str(e)[:80]}"))
    return out


# ── SUBSYSTEMS (monitor-tick dead-man's-switch) ──────────────────────────────
async def _subsystems(uid: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        from app.services import watchdog
        failing = [(k[1], st) for k, st in getattr(watchdog, "_state", {}).items()
                   if k[0] == uid and st.get("fails", 0) > 0]
        if not failing:
            out.append(_c("subsystems", "risk_layer", OK, "monitor / exit ticks healthy"))
        else:
            worst = max(failing, key=lambda x: x[1]["fails"])
            out.append(_c("subsystems", "risk_layer", CRIT,
                          f"{worst[0]} failing {worst[1]['fails']} consecutive passes — "
                          f"stops/trailing may be down",
                          "check user_tick_failed logs and restart the backend"))
    except Exception as e:  # noqa: BLE001
        out.append(_c("subsystems", "risk_layer", WARN, f"could not read watchdog: {str(e)[:80]}"))

    # AI layer (2026-08-04). Added after the LLM ran dead for an entire trading
    # session without anyone noticing: the key had been swapped to a `gw-`
    # gateway key while gateway_url still pointed at api.openai.com, so every
    # call 401'd. It stayed invisible because judge.py answers with a fallback
    # verdict rather than raising — so gate 18, described in the strategy doc as
    # the last and smartest filter, was simply absent while the book traded on.
    #
    # The signal is ATTEMPTS WITH ZERO SUCCESSES. Spend cannot show this: a dead
    # key spends nothing, and "₹0 spent" reads the same as a quiet day.
    try:
        from app.services import llm as _llm
        h = _llm.health()
        ok, fail = int(h.get("ok") or 0), int(h.get("fail") or 0)
        if fail and not ok:
            out.append(_c("subsystems", "ai_layer", CRIT,
                          f"LLM failing — {fail} attempts, 0 successes since boot. "
                          f"Pre-trade AI judge is inert and news scoring has fallen "
                          f"back to keywords. Last error: {str(h.get('lastErr'))[:110]}",
                          "check LLM_GATEWAY_KEY / gateway_url in .env.dev + config"))
        elif fail and ok and fail > ok:
            out.append(_c("subsystems", "ai_layer", WARN,
                          f"LLM unreliable — {fail} failures vs {ok} successes since boot",
                          "check provider status and the daily budget"))
        elif ok:
            out.append(_c("subsystems", "ai_layer", OK,
                          f"LLM healthy — {ok} successful calls, last at "
                          f"{str(h.get('lastOkAt'))[:19]}"))
        else:
            # No attempts yet is genuinely unknown, not healthy. Saying "ok"
            # here is how a dead key hides at the start of a session.
            out.append(_c("subsystems", "ai_layer", WARN,
                          "LLM not exercised yet since boot — liveness unknown"))
    except Exception as e:  # noqa: BLE001
        out.append(_c("subsystems", "ai_layer", WARN, f"could not read LLM health: {str(e)[:80]}"))
    return out


# ── ANOMALY DETECTION (behavioural) ──────────────────────────────────────────
async def _anomaly(uid: str, book: str) -> list[dict[str, Any]]:
    """Behavioural anomalies the point-in-time checks can't see — a book bleeding
    from its peak, an edge that just broke, a profit giveback, a loss streak."""
    out: list[dict[str, Any]] = []
    from app.repositories import corpus as corpus_data
    c = await corpus_data.get_corpus(uid) or {}
    cur = float(c.get("current_corpus") or 0)
    peak = float(c.get("peak_corpus") or cur)
    consec = int(c.get("consecutive_losses") or 0)
    r_today = float(c.get("realised_pnl_today") or 0)
    peak_day = float(c.get("peak_total_pnl_today") or 0)

    # Drawdown from peak corpus
    dd = ((cur - peak) / peak * 100) if peak > 0 else 0
    out.append(_c("anomaly", "drawdown",
                  CRIT if dd < -30 else (WARN if dd < -15 else OK),
                  f"{dd:+.1f}% from peak corpus (Rs {cur:,.0f} vs peak Rs {peak:,.0f})",
                  "large drawdown — review risk sizing" if dd < -15 else None))

    # Loss streak (circuit-breaker territory)
    out.append(_c("anomaly", "loss_streak", WARN if consec >= 5 else OK,
                  f"{consec} consecutive losing trade(s)",
                  "loss streak — near/at circuit breaker" if consec >= 5 else None))

    # Profit giveback — rode a peak up then handed it back (the 2026-07-02 class)
    try:
        from app.services import pnl as pnl_svc
        unreal = await pnl_svc.open_unrealised(uid)
    except Exception:  # noqa: BLE001
        unreal = 0.0
    day_pnl = r_today + unreal
    giveback = peak_day >= 5000 and day_pnl <= peak_day * 0.5
    out.append(_c("anomaly", "day_giveback", WARN if giveback else OK,
                  (f"gave back to Rs {day_pnl:,.0f} from today's peak of Rs {peak_day:,.0f}"
                   if giveback else f"day P&L Rs {day_pnl:,.0f} (peak Rs {peak_day:,.0f})"),
                  "profit giveback — consider locking the day" if giveback else None))

    # Win-rate collapse over the recent window
    try:
        rows = await db.query(
            "SELECT t.pnl FROM paper_trades t JOIN users u ON u.id=t.user_id "
            "WHERE u.samco_uid=:u AND t.exit_time IS NOT NULL "
            "AND t.excluded_from_learning = 0 "
            "ORDER BY t.exit_time DESC LIMIT 15", {"u": uid})
        pnls = [float(r["pnl"]) for r in rows if r.get("pnl") is not None]
        if len(pnls) >= 8:
            wr = sum(1 for p in pnls if p > 0) / len(pnls) * 100
            out.append(_c("anomaly", "win_rate", WARN if wr < 25 else OK,
                          f"{wr:.0f}% win over last {len(pnls)} closed trades",
                          "win-rate collapse — the edge may have broken" if wr < 25 else None))
        else:
            out.append(_c("anomaly", "win_rate", OK,
                          f"only {len(pnls)} closed trades — too few to judge"))
    except Exception as e:  # noqa: BLE001
        out.append(_c("anomaly", "win_rate", WARN, f"could not read: {str(e)[:80]}"))
    return out


# ── INTEGRITY (truth layer) ──────────────────────────────────────────────────
async def _integrity(uid: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        from app.services import guardrails
        truth = await guardrails._truth_checks(uid)
        for t in (truth or []):
            st = t.get("status")
            status = OK if st in (OK, "ok", "pass") else (CRIT if st in ("fail", "critical") else WARN)
            out.append(_c("integrity", t.get("name", "check"), status,
                          t.get("detail", ""), t.get("fix")))
    except Exception as e:  # noqa: BLE001
        out.append(_c("integrity", "truth_layer", WARN, f"could not run truth checks: {str(e)[:90]}"))
    return out


async def run(uid: str, book: str = "paper") -> dict[str, Any]:
    """Run the full health suite for `uid`. Returns a structured report."""
    from app.live_sleeve import market_hours
    from app.services.user_context import using_uid
    checks: list[dict[str, Any]] = []
    # Bind the uid context so uid-scoped reads (positions, corpus, guardrails)
    # resolve the right account instead of raising "no active uid".
    with using_uid(uid):
        for coro in (_liveness(uid), _streaming(uid), _session(uid),
                     _execution(uid, book), _subsystems(uid),
                     _anomaly(uid, book), _integrity(uid)):
            try:
                checks.extend(await coro)
            except Exception as e:  # noqa: BLE001
                log.warning("health_area_failed", err=str(e)[:120])

    crit = [c for c in checks if c["status"] == CRIT]
    warn = [c for c in checks if c["status"] == WARN]
    overall = CRIT if crit else (WARN if warn else OK)
    return {
        "ok": overall == OK, "overall": overall,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "marketOpen": market_hours.is_open("NSE") or market_hours.is_open("MCX"),
        "summary": {"total": len(checks), "ok": len(checks) - len(warn) - len(crit),
                    "warnings": len(warn), "critical": len(crit)},
        "checks": checks,
    }


# ── Persistence: scheduled runs + history (roadmap #2, 2026-07-20) ────────────
async def _ensure_schema() -> None:
    await db.execute(_DDL, {})


async def record(uid: str, book: str = "paper") -> dict[str, Any]:
    """Run the suite and persist a summary row (with the failing checks) so we
    get trend + 'it broke at 11:04'. Returns the live report either way."""
    rep = await run(uid, book)
    try:
        from app.repositories import users as users_data
        await _ensure_schema()
        user_id = await users_data.ensure_user(uid)
        failing = [{k: c[k] for k in ("area", "name", "status", "detail")}
                   for c in rep["checks"] if not c["ok"]]
        await db.execute(
            "INSERT INTO health_checks (user_id, book, overall, total, ok_count, "
            "warnings, critical, market_open, failing_json, ran_at) VALUES "
            "(:u,:b,:o,:t,:ok,:w,:cr,:mo,:f,:ts)",
            {"u": user_id, "b": book, "o": rep["overall"], "t": rep["summary"]["total"],
             "ok": rep["summary"]["ok"], "w": rep["summary"]["warnings"],
             "cr": rep["summary"]["critical"], "mo": 1 if rep["marketOpen"] else 0,
             "f": json.dumps(failing)[:8000],
             "ts": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")})
    except Exception as e:  # noqa: BLE001 — recording must never break the report
        log.warning("health_record_failed", uid=uid, err=str(e)[:120])
    return rep


async def history(uid: str, limit: int = 50) -> list[dict[str, Any]]:
    try:
        await _ensure_schema()
        rows = await db.query(
            "SELECT h.overall, h.total, h.ok_count, h.warnings, h.critical, "
            "h.market_open, h.failing_json, h.ran_at FROM health_checks h "
            "JOIN users u ON u.id=h.user_id WHERE u.samco_uid=:u "
            "ORDER BY h.ran_at DESC LIMIT :lim", {"u": uid, "lim": int(limit)})
    except Exception as e:  # noqa: BLE001
        log.warning("health_history_failed", err=str(e)[:100])
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            failing = json.loads(r.get("failing_json") or "[]")
        except Exception:  # noqa: BLE001
            failing = []
        ra = r.get("ran_at")
        out.append({
            "overall": r["overall"], "total": r["total"], "ok": r["ok_count"],
            "warnings": r["warnings"], "critical": r["critical"],
            "marketOpen": bool(r.get("market_open")), "failing": failing,
            "ranAt": ra.isoformat() if hasattr(ra, "isoformat") else str(ra),
        })
    return out


# ── Self-healing (roadmap #4, 2026-07-20) ────────────────────────────────────
def _cooldown_ok(uid: str, key: str) -> bool:
    """True if we haven't alerted on (uid, key) within the cooldown — prevents
    the 15-min sweep from re-alerting the same issue every pass."""
    now = time.monotonic()
    last = _last_alert.get((uid, key), 0.0)
    if now - last < _ALERT_COOLDOWN_S:
        return False
    _last_alert[(uid, key)] = now
    return True


async def _alert(event: str, title: str, message: str) -> None:
    try:
        from app.services import ops_alert
        await ops_alert.alert(event, title, message, priority="high")
    except Exception as e:  # noqa: BLE001
        log.warning("health_alert_failed", err=str(e)[:80])


async def heal(uid: str, report: dict[str, Any], book: str = "paper") -> list[dict[str, Any]]:
    """Take SAFE remediation on the report's failures. Never trades, never closes
    a position. Two levers: (1) reconcile unmanaged LIVE positions into the exit
    manager; (2) alert on an expired session / any critical (cooldowned). Returns
    the actions taken (also stored so the dashboard can show 'agent acted at …')."""
    if not _HEAL_ENABLED:
        return []
    actions: list[dict[str, Any]] = []
    by = {(c["area"], c["name"]): c for c in report.get("checks", [])}
    mkt = report.get("marketOpen")

    # 1) Unmanaged REAL positions → adopt into the exit manager (live only —
    #    reconcile pulls from the Samco account; paper stops are the monitor's job).
    pm = by.get(("execution", "positions_managed"))
    if book == "live" and pm and not pm["ok"]:
        try:
            from app.live_sleeve import trader as _live
            with __import__("app.services.user_context", fromlist=["using_uid"]).using_uid(uid):
                res = await _live.reconcile(uid)
            n = len(res.get("adopted") or [])
            actions.append({"action": "reconcile", "ok": True,
                            "detail": f"adopted {n} unmanaged position(s) into the exit manager"})
            log.info("health_heal_reconcile", uid=uid, adopted=n)
        except Exception as e:  # noqa: BLE001
            actions.append({"action": "reconcile", "ok": False, "detail": str(e)[:100]})

    # 2) Session expired during market hours → push a re-login prompt.
    for name in ("quote_session", "order_session"):
        ck = by.get(("session", name))
        if ck and not ck["ok"] and mkt and _cooldown_ok(uid, f"session:{name}"):
            await _alert("health_session_expired", "🔑 Samco session expired",
                         f"{name.replace('_', ' ')} not bound — re-login to keep trading. {ck['detail']}")
            actions.append({"action": "alert_relogin", "ok": True, "detail": name})

    # 3) Any critical → one summarizing alert (cooldowned).
    crits = [c for c in report.get("checks", []) if c["status"] == CRIT]
    if crits and _cooldown_ok(uid, "critical"):
        names = ", ".join(f"{c['area']}/{c['name']}" for c in crits[:4])
        await _alert("health_critical", "🔴 Green Book health: critical",
                     f"{len(crits)} critical check(s): {names}. First: {crits[0]['detail'][:160]}")
        actions.append({"action": "alert_critical", "ok": True, "detail": f"{len(crits)} critical"})

    if actions:
        log.info("health_heal_actions", uid=uid, book=book,
                 actions=[a["action"] for a in actions])
    return actions
