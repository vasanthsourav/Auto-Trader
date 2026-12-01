"""Guardrail health + config-visibility service (2026-07-15, Section B).

The recurring failure mode in this project is the SILENT NO-OP: a guardrail that
looks configured but isn't actually biting (day-loss cap not wired to live, edge
floor quietly lowered, MCX mis-tagged, a mistake-ledger lesson never enforced).
This service makes every guardrail's EFFECTIVE state observable and screams when
one is misconfigured — so a broken guardrail is caught at boot / market-open,
not after a −₹4 L day.

Also does the analyst P&L reconciliation (B5): the analyst's graded day_pnl must
equal the book's net P&L, or its "lessons" are learning from fiction.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("guardrails")

# Effective-config knobs (env value wins via main._load_local_env setdefault — so
# what's shown here is what the RUNNING process actually enforces, which is the
# whole point: the ops/local.env file value can differ from the effective value).
_FLAGS = {
    "ITB_DAY_LOSS_LOCK_ENABLED": "1",
    "ITB_DAY_MAX_LOSS_INR": "15000",
    "ITB_MCX_MAX_NOTIONAL_INR": "100000",
    "ITB_REENTRY_MAX_CONSEC_LOSS": "2",
    "ITB_MAX_SPREADS_PER_UNDERLYING": "2",
    "ITB_MAX_POS_PER_UNDERLYING": "3",
    "ITB_LEDGER_ENFORCE": "1",
    "ITB_REVERSAL_FILTER_SIGNAL": "",
    # Unset = the 08:00 refresh cron is a silent no-op (how the map went 9d stale
    # and orders started failing on unknown symbols). Report it so it's visible.
    "ITB_SCRIPMASTER_URL": "",
    "ITB_PAPER_LOT_MANDATE": "AB10003:10",
}

_OK, _WARN, _FAIL = "ok", "warn", "fail"


def effective_config() -> dict[str, str]:
    """The guardrail flags as the RUNNING process sees them (not the file)."""
    return {k: os.getenv(k, default) for k, default in _FLAGS.items()}


async def _mcx_tagging_check() -> dict[str, Any]:
    """Any OPEN _MFO position tagged non-MCX would be cut at the wrong time and
    missed by the 23:25 MCX sweep — the mis-tag bug. Must be zero."""
    rows = await db.query(
        """SELECT COUNT(*) n FROM paper_positions
            WHERE status='OPEN' AND symbol LIKE '%\\_MFO'
              AND UPPER(COALESCE(exchange,'')) <> 'MCX'""", {})
    bad = int((rows[0] or {}).get("n") or 0) if rows else 0
    return {"name": "mcx_tagging", "status": _FAIL if bad else _OK,
            "detail": (f"{bad} open MCX position(s) mis-tagged non-MCX — will be cut "
                       f"at equity close & missed by 23:25 sweep" if bad
                       else "all open MCX positions correctly tagged MCX")}


def _scripmaster_check() -> dict[str, Any]:
    """ScripMaster.csv is the authoritative Samco contract map (order resolution +
    lot sizes). A stale file causes 'Trading Symbol Doesn't exist' rejects and
    wrong lots — so alert when it ages out (default 5 days)."""
    import time
    from app.live_sleeve.execute import _scrip_path
    max_age = int(os.getenv("ITB_SCRIPMASTER_MAX_AGE_DAYS", "5"))
    try:
        age_days = (time.time() - os.path.getmtime(_scrip_path())) / 86400
    except OSError:
        return {"name": "scripmaster_freshness", "status": _FAIL,
                "detail": "ScripMaster.csv missing — order resolution will fail"}
    stale = age_days > max_age
    return {"name": "scripmaster_freshness", "status": _WARN if stale else _OK,
            "detail": (f"ScripMaster.csv is {age_days:.0f}d old (>{max_age}d) — refresh it; "
                       f"set ITB_SCRIPMASTER_URL for auto-refresh" if stale
                       else f"ScripMaster.csv is {age_days:.0f}d old")}


async def _live_cap_check() -> dict[str, Any]:
    """Live real-money day-loss cap must be set for armed accounts."""
    rows = await db.query(
        "SELECT user_id, enabled, day_loss_cap_inr FROM live_settings WHERE enabled=1", {})
    unset = [r for r in rows if float(r.get("day_loss_cap_inr") or 0) <= 0]
    return {"name": "live_day_loss_cap",
            "status": _FAIL if unset else (_OK if rows else _WARN),
            "detail": (f"{len(unset)} armed live account(s) have NO day-loss cap" if unset
                       else f"{len(rows)} armed live account(s), all capped" if rows
                       else "no live accounts armed")}


async def reconcile_analyst(uid: str, day: str | None = None) -> dict[str, Any]:
    """The analyst's graded day_pnl vs the book's net P&L. Divergence = the
    learning loop is grading fiction (it once scored a −₹3.9L day as +₹63k)."""
    from app.repositories import users as users_data
    from app.services import pnl as pnl_svc
    user_id = await users_data.ensure_user(uid)
    # book="all" (2026-07-16): analyze_day now grades paper AND live real-money
    # trades together, so the reconciliation MUST span both books — comparing a
    # paper-only total against a paper+live grade would fire a false MISMATCH
    # every single day.
    by_day = {d["date"]: d for d in await pnl_svc.closed_pnl_by_day(uid, book="all")}
    # `provisional` may not exist on older schemas — COALESCE via a guarded read.
    try:
        row = await db.query_one(
            """SELECT day, day_pnl, trades, COALESCE(provisional,0) provisional
                 FROM analyst_lessons WHERE user_id=:u {} ORDER BY day DESC LIMIT 1""".format(
                "AND day=:d" if day else ""),
            {"u": user_id, **({"d": day} if day else {})})
    except Exception:  # noqa: BLE001 — pre-migration schema
        row = await db.query_one(
            """SELECT day, day_pnl, trades, 0 provisional FROM analyst_lessons
                WHERE user_id=:u {} ORDER BY day DESC LIMIT 1""".format(
                "AND day=:d" if day else ""),
            {"u": user_id, **({"d": day} if day else {})})
    if not row:
        return {"name": "analyst_reconcile", "status": _OK, "detail": "no analyst grade yet"}
    d = str(row["day"])
    graded = float(row["day_pnl"] or 0)
    book = float((by_day.get(d) or {}).get("pnl") or 0)
    # Tolerance is deliberately generous because the two scopes differ BY DESIGN:
    # the analyst reviews paper(strategy 2,3) + live, while book="all" also counts
    # spreads and non-agentic paper trades — a small structural gap is normal and
    # must NOT cry wolf (a permanently-red guardrail is worse than none). What this
    # check exists to catch is the analyst being BLIND to a big chunk of the book —
    # e.g. grading a −₹3.93L day as "A / +₹63k" (a ₹457k gap). Anything of that
    # scale still trips instantly.
    diff = abs(graded - book)
    tol = max(2_000.0, abs(book) * 0.25)
    bad = diff > tol
    # A PROVISIONAL grade (15:35 IST intraday, pre-MCX-close) legitimately differs
    # from the final book → WARN. A mismatch on a FINAL grade is the real bug.
    provisional = bool(row.get("provisional"))
    if not bad:
        status, tail = _OK, "matches" + (" (provisional)" if provisional else "")
    elif provisional:
        status, tail = _WARN, "provisional — final grade at 23:35 IST"
    else:
        status, tail = _FAIL, "MISMATCH on a FINAL grade — learning from fiction"
    return {"name": "analyst_reconcile", "status": status,
            "detail": f"{d}: analyst graded ₹{graded:,.0f} vs book ₹{book:,.0f} "
                      f"(diff ₹{diff:,.0f}) — {tail}"}


async def refresh_scripmaster() -> dict[str, Any]:
    """Download a fresh ScripMaster to the live path — GATED on ITB_SCRIPMASTER_URL
    (unset = no-op, so we never fetch from a guessed URL). Validates the header +
    size, writes atomically (temp → rename), then drops the in-memory cache so the
    next order-resolution reads the new map. Data-reliability (Section C8)."""
    url = os.getenv("ITB_SCRIPMASTER_URL", "").strip()
    if not url:
        return {"ok": False, "skipped": True, "reason": "ITB_SCRIPMASTER_URL not set"}
    import httpx
    from app.live_sleeve import execute as _ex
    path = _ex._scrip_path()
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            resp = await c.get(url)
            resp.raise_for_status()
            text = resp.text
        header = text.split("\n", 1)[0].lower()
        if "tradingsymbol" not in header or len(text) < 1_000_000:
            return {"ok": False, "reason": f"downloaded file failed validation "
                    f"(header/size): {len(text)} bytes"}
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
        # drop caches so the fresh map loads on next access
        _ex._scrip_lots = _ex._scrip_tok_lots = _ex._scrip_tok_meta = _ex._scrip_rev = None
        _ex._scrip_cash = None      # underlying → NSE cash token (rebuilt by _load_scrip)
        log.info("scripmaster_refreshed", bytes=len(text))
        return {"ok": True, "bytes": len(text)}
    except Exception as e:  # noqa: BLE001
        log.error("scripmaster_refresh_failed", err=str(e))
        return {"ok": False, "reason": str(e)}


async def _truth_checks(uid: str) -> list[dict[str, Any]]:
    """Prove each protection actually BITES — don't just confirm a flag is set.

    Every check here is a post-mortem of a REAL silent failure from 2026-07-16,
    when nine protections were "green" while doing nothing:
      * the day-loss cap compared 0 to the limit (broker P&L read 0.0),
      * a 10k cap set in Goal never reached real money (still 7k),
      * the margin gate read ₹0 and blocked every order,
      * the resolver silently skipped every MCX order,
      * 3 of 7 index candidates were contracts that don't exist,
      * trade costs were 2x-100x wrong,
      * stops were computed off an estimate instead of the fill,
      * the reversal harness recorded only nulls.
    A flag check would have passed all of them. These assert the INPUTS are real,
    against live data, so the system can say when it has stopped working.
    """
    out: list[dict[str, Any]] = []

    def _add(name: str, ok: bool | None, detail: str, warn_only: bool = False) -> None:
        status = _OK if ok else (_WARN if (warn_only or ok is None) else _FAIL)
        out.append({"name": name, "status": status, "detail": detail[:240]})

    # 1. The day-loss cap must read the BOOK, not a broker field that returns 0.
    try:
        from app.live_sleeve import trader as _tr
        from app.services import pnl as _pnl_svc
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZI
        today = _dt.now(_ZI("Asia/Kolkata")).date().isoformat()
        booked = 0.0
        rows = await _pnl_svc.closed_pnl_by_day(uid, book="live")
        n_today = 0
        for r in rows:
            if str(r.get("date")) == today:
                booked = float(r.get("pnl") or 0)
                n_today = int(r.get("trades") or 0)
                break
        gate = await _tr._real_day_pnl(uid)
        if n_today == 0:
            _add("day_pnl_truthful", True, "no closed live trades today — nothing to verify")
        elif gate is None:
            _add("day_pnl_truthful", False,
                 "the cap CANNOT read the book — it would fall back to the broker's "
                 "field, which reports 0.0 and can never trip the cap")
        else:
            drift = abs((gate - booked))
            _add("day_pnl_truthful", drift <= max(500.0, abs(booked) * 0.5),
                 f"cap sees ₹{gate:,.0f} vs book ₹{booked:,.0f} over {n_today} closed "
                 f"trade(s) (difference is open MTM)")
    except Exception as e:  # noqa: BLE001
        _add("day_pnl_truthful", None, f"could not verify: {str(e)[:90]}")

    # 2. One number, one meaning: the Goal cap the user edits vs the real-money cap.
    try:
        from app.repositories import users as _ud
        from app.live_sleeve import settings as _ls
        prof = await _ud.get_profile(uid) or {}
        goal_cap = float(prof.get("dayMaxLossInr") or 0)
        live_cap = float((await _ls.get(uid)).get("dayLossCapInr") or 0)
        if goal_cap <= 0:
            _add("goal_vs_live_day_cap", None, "no Goal day-loss set")
        else:
            _add("goal_vs_live_day_cap", abs(goal_cap - live_cap) < 1,
                 f"Goal says ₹{goal_cap:,.0f}, real money enforces ₹{live_cap:,.0f}"
                 + ("" if abs(goal_cap - live_cap) < 1 else
                    " — editing Goal does NOT change what stops real trading"),
                 warn_only=True)
    except Exception as e:  # noqa: BLE001
        _add("goal_vs_live_day_cap", None, f"could not verify: {str(e)[:90]}")

    # 3. Stops must be computed off the ACTUAL FILL, never the signal's estimate.
    try:
        from app.live_sleeve import execute as _ex
        rows = await db.query(
            """SELECT display, entry_price, ord_num FROM live_positions
                WHERE user_id=(SELECT id FROM users WHERE samco_uid=:u)
                  AND status='OPEN' AND ord_num IS NOT NULL
                ORDER BY id DESC LIMIT 5""", {"u": uid})
        bad = []
        for r in rows:
            fill = await _ex.fill_price_for(str(r["ord_num"]), tries=1)
            ent = float(r["entry_price"] or 0)
            if fill and ent > 0 and abs(fill - ent) / fill > 0.005:
                bad.append(f"{r['display']} booked {ent} vs fill {fill}")
        if not rows:
            _add("entry_basis_is_fill", True, "no open positions of ours to verify")
        else:
            _add("entry_basis_is_fill", not bad,
                 "; ".join(bad) + " — SL/target/P&L are computed off a price we never paid"
                 if bad else f"all {len(rows)} open position(s) priced at their real fill")
    except Exception as e:  # noqa: BLE001
        _add("entry_basis_is_fill", None, f"could not verify: {str(e)[:90]}")

    # 4. A margin gate that reads 0 blocks everything — silently.
    try:
        from app.live_sleeve import execute as _ex2
        from app.services import samco3 as _s3, samco_auth as _sa
        sid = await _sa.get_token_for(uid)
        if not sid:
            _add("margin_read_sane", None, "no Samco session — cannot verify")
        else:
            prev = _s3.current_session()
            _s3.set_session(uid, sid)
            try:
                m = await _ex2.available_margin(uid)
            finally:
                _s3.set_session(*prev)
            _add("margin_read_sane", m > 0,
                 f"reads ₹{m:,.0f} tradable"
                 if m > 0 else
                 "margin reads ₹0 — either the account is empty or the read is BROKEN, "
                 "and a broken read silently blocks every order")
    except Exception as e:  # noqa: BLE001
        _add("margin_read_sane", None, f"could not verify: {str(e)[:90]}")

    # 5. Candidates must be REAL contracts priced at REAL money.
    try:
        from app.services import signals as _sig
        from app.live_sleeve import execute as _ex3
        from app.services import samco3 as _s3b
        payload = await _sig.get_signals(uid)
        cands = (payload.get("signals") or [])[:8]
        phantom, mispriced, checked = [], [], 0
        for c in cands:
            tok = _ex3.resolve_tradable_sym(c)
            if not tok:
                phantom.append(str(c.get("optionSymbol") or c.get("symbol"))[:22])
                continue
            meta = _ex3.contract_meta(tok) or {}
            lot = int(meta.get("lotSiz") or 0)
            est = float(c.get("tradeCost") or 0)
            if lot <= 0 or est <= 0:
                continue
            try:
                ltp = float((await _s3b.get_quote(tok)).get("ltp") or 0)
            except Exception:  # noqa: BLE001
                continue
            if ltp <= 0:
                continue
            checked += 1
            real = ltp * lot
            if abs(real - est) / real > 0.25:
                mispriced.append(f"{meta.get('tsym')}: says ₹{est:,.0f} real ₹{real:,.0f}")
        _add("candidates_resolvable", not phantom,
             f"{len(phantom)} of {len(cands)} candidates are NOT tradable contracts: "
             + ", ".join(phantom[:4]) if phantom
             else f"all {len(cands)} candidates resolve to real contracts")
        _add("candidate_cost_accurate", not mispriced,
             "; ".join(mispriced[:3]) + " — sizing/affordability/payoff all use this number"
             if mispriced else f"{checked} candidate cost(s) match the live chain")
    except Exception as e:  # noqa: BLE001
        _add("candidates_resolvable", None, f"could not verify: {str(e)[:90]}")

    # 6. The learning harness must produce SIGNALS, not nulls.
    try:
        row = await db.query_one(
            """SELECT COUNT(*) n, SUM(would_pass IS NOT NULL) sig FROM reversal_shadow
                WHERE user_id=(SELECT id FROM users WHERE samco_uid=:u) AND day=CURDATE()""",
            {"u": uid})
        n = int((row or {}).get("n") or 0)
        sig = int((row or {}).get("sig") or 0)
        if n == 0:
            _add("reversal_harness_live", True, "no entries captured today")
        else:
            _add("reversal_harness_live", sig > 0,
                 f"{sig}/{n} captures carry a usable signal"
                 + ("" if sig else " — the harness is recording NULLS and learning nothing"))
    except Exception as e:  # noqa: BLE001
        _add("reversal_harness_live", None, f"could not verify: {str(e)[:90]}")

    return out


async def health_report(uid: str | None = None) -> dict[str, Any]:
    """Full guardrail health. `uid` adds per-user checks (edge floor, day cap,
    analyst reconciliation)."""
    cfg = effective_config()
    checks: list[dict[str, Any]] = []

    # 1. paper day-loss lock master switch
    dll_on = cfg["ITB_DAY_LOSS_LOCK_ENABLED"] == "1"
    checks.append({"name": "paper_day_loss_lock", "status": _OK if dll_on else _WARN,
                   "detail": "enabled (opt-in via per-user cap)" if dll_on
                   else "DISABLED — paper red days uncapped"})
    # 2-5. numeric caps must be positive
    for flag, label in [("ITB_MCX_MAX_NOTIONAL_INR", "mcx_notional_cap"),
                        ("ITB_REENTRY_MAX_CONSEC_LOSS", "reentry_cooldown"),
                        ("ITB_MAX_SPREADS_PER_UNDERLYING", "spread_concentration_cap"),
                        ("ITB_MAX_POS_PER_UNDERLYING", "position_concentration_cap")]:
        try:
            val = float(cfg[flag])
        except ValueError:
            val = 0
        checks.append({"name": label, "status": _OK if val > 0 else _WARN,
                       "detail": f"{flag}={cfg[flag]}" + ("" if val > 0 else " — DISABLED")})
    # 6. mistake-ledger enforcement
    led = cfg["ITB_LEDGER_ENFORCE"] not in ("0", "off", "")
    checks.append({"name": "mistake_ledger_enforce", "status": _OK if led else _FAIL,
                   "detail": "lessons enforced at fire" if led
                   else "OFF — captured lessons are NOT vetoing/downsizing trades"})
    # 7. reversal filter (informational — off is expected until shadow votes)
    rev = cfg["ITB_REVERSAL_FILTER_SIGNAL"]
    checks.append({"name": "reversal_filter", "status": _OK,
                   "detail": f"enforcing '{rev}'" if rev
                   else "shadow-only (not yet enforcing — awaiting proof)"})
    # 8. MCX tagging + 9. live cap (global DB checks) + 10. ScripMaster freshness
    checks.append(await _mcx_tagging_check())
    checks.append(await _live_cap_check())
    checks.append(_scripmaster_check())

    # per-user checks
    if uid:
        from app.services import analyst
        floor = float(await analyst.tuned("EDGE_WINRATE_FLOOR", 38.0, uid))
        checks.append({"name": "edge_winrate_floor", "status": _OK if floor >= 38 else _WARN,
                       "detail": f"{floor:.0f}%" + ("" if floor >= 38 else " — LOWERED below the 38% default")})
        from app.services import day_loss_lock
        cap = await day_loss_lock.max_loss(uid)
        checks.append({"name": "user_day_loss_cap", "status": _OK if cap > 0 else _WARN,
                       "detail": f"₹{cap:,.0f}" if cap > 0 else "no per-user cap (lock inactive for this user)"})
        checks.append(await reconcile_analyst(uid))
        # TRUTH layer — does each protection actually bite? (see _truth_checks)
        try:
            checks.extend(await _truth_checks(uid))
        except Exception as e:  # noqa: BLE001 — never break the health report
            checks.append({"name": "truth_checks", "status": _WARN,
                           "detail": f"truth layer failed to run: {str(e)[:120]}"})

    fails = [c for c in checks if c["status"] == _FAIL]
    warns = [c for c in checks if c["status"] == _WARN]
    return {
        "ok": not fails,
        "summary": f"{len(fails)} FAIL, {len(warns)} WARN, {len(checks)} checks",
        "fails": [c["name"] for c in fails],
        "warns": [c["name"] for c in warns],
        "checks": checks,
        "effective_config": cfg,
        "at": datetime.now(timezone.utc).isoformat(),
    }
