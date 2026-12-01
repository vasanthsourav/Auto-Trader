"""Reversal-entry confirmation — SHADOW measurement (2026-07-15).

Thesis (from AB10003 data): 83% of trades never went above entry — we buy a CE
right as the underlying tops and reverses (PE at the bottom). The engine's
directional-confirmation rule (CE needs a green prior 5-min bar, PE a red one)
only runs in the first 30 min on NSE, so MCX + mid-session entries fire blind
into reversals.

This module MEASURES, post-hoc, what a full-session confirmation filter WOULD
have done — it touches NO fire path and blocks NOTHING. For each fired trade it
looks up the underlying's completed 5-min bar just before entry and asks: did it
confirm the trade direction? Then it correlates would-pass vs outcome, so we can
prove the filter kills the immediate-adverse losers WITHOUT killing the winners
before we ever enforce it.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")

import structlog

from app.database import client as db
from app.services import samco3, samco_auth

log = structlog.get_logger("reversal_shadow")

_DDL = """
CREATE TABLE IF NOT EXISTS reversal_shadow (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  day DATE NOT NULL,
  symbol VARCHAR(96) NOT NULL,
  underlying VARCHAR(48) NULL,
  side VARCHAR(8) NULL,
  entry_time DATETIME NULL,
  entry_order_id VARCHAR(64) NULL,     -- the PAPER_<ts>_<rnd> order id; joins to paper_trades.TRADE_KEY (entry_order_id there is BIGINT and unusable)
  would_pass TINYINT NULL,             -- primary signal (prior_bar): 1/0/NULL
  signals_json LONGTEXT NULL,          -- {signal: 1|0|null} for ALL variants (part b)
  bar_open DECIMAL(18,4) NULL,
  bar_close DECIMAL(18,4) NULL,
  pnl DECIMAL(18,4) NULL,              -- backfilled from paper_trades at report time
  reason VARCHAR(255) NULL,
  captured_at_entry TINYINT NOT NULL DEFAULT 0,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_trade (user_id, day, symbol, entry_time),
  INDEX idx_user_day (user_id, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _underlying_of(symbol: str, meta_json: str | None) -> str | None:
    """Resolve a fired trade's underlying. MCX option rows are <token>_MFO with
    the commodity name in meta_json; NSE option symbols carry the name as a
    prefix (CONCORJUL26495CE → CONCOR)."""
    if meta_json:
        try:
            u = (json.loads(meta_json) or {}).get("underlying")
            if u:
                return str(u).upper()
        except (ValueError, TypeError):
            pass
    s = (symbol or "").upper()
    if "_" in s:          # <token>_<exchange> → ScripMaster is authoritative
        from app.live_sleeve.execute import contract_meta
        sn = (contract_meta(s) or {}).get("sn")
        return str(sn).upper() if sn else None
    # strip the first expiry token (e.g. CONCOR + JUL26… / NAUKRI + 26JUL…)
    import re
    m = re.match(r"^([A-Z&]+?)(?:\d|(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC))", s)
    return m.group(1) if m else None


def _bar_before(candles: list[dict[str, Any]], entry_ms: int) -> dict[str, Any] | None:
    """Last COMPLETED 5-min bar strictly before entry_ms, bucketed from 1-min."""
    buckets: dict[int, dict[str, Any]] = {}
    for c in candles:
        t = int(c.get("t") or 0)
        if t <= 0:
            continue
        b = (t // 300000) * 300000            # floor to 5-min
        cur = buckets.get(b)
        if cur is None:
            buckets[b] = {"o": c["open"], "c": c["close"], "start": b}
        else:
            cur["c"] = c["close"]             # 1-min bars are time-ordered
    # completed bar = bucket whose END (start+5min) <= entry
    done = [v for b, v in buckets.items() if b + 300000 <= entry_ms]
    if not done:
        return None
    return max(done, key=lambda v: v["start"])


async def _fetch_full_day(underlying: str, day: str) -> list[dict[str, Any]]:
    """Full-day 1-min candles for the underlying (covers the whole NSE + MCX
    evening session, unlike bounce_detector's 09:15-IST→now window)."""
    from . import samco3
    try:
        return await samco3.candles(
            underlying,
            start_iso=f"{day}T00:00:00.000Z",
            end_iso=f"{day}T23:59:59.000Z",
            resolution="1MIN",
        ) or []
    except Exception as exc:  # noqa: BLE001
        log.warning("reversal_shadow_candle_fetch_failed", underlying=underlying, err=str(exc))
        return []


def _confirm_from(c1m: list[dict[str, Any]], side: str, entry_ms: int) -> dict[str, Any]:
    """Would the confirmation rule have PASSED this entry? CE needs a green
    prior 5-min bar, PE a red one. Returns {pass|None, bar_open, bar_close}."""
    bar = _bar_before(c1m or [], entry_ms) if c1m else None
    if not bar:
        ts = [int(c.get("t") or 0) for c in (c1m or []) if c.get("t")]
        rng = f"{min(ts)}..{max(ts)}" if ts else "none"
        return {"pass": None,
                "reason": f"no bar before entry (entry_ms={entry_ms}, {len(ts)} candles t={rng})"}
    o, c = float(bar["o"]), float(bar["c"])
    green, red = c > o, c < o
    if side == "CE":
        return {"pass": bool(green), "bar_open": o, "bar_close": c,
                "reason": "prior 5m " + ("green ✓" if green else "not green — into reversal")}
    if side == "PE":
        return {"pass": bool(red), "bar_open": o, "bar_close": c,
                "reason": "prior 5m " + ("red ✓" if red else "not red — into reversal")}
    return {"pass": None, "bar_open": o, "bar_close": c, "reason": f"side {side}"}


def _entry_ms_now() -> int:
    """'Now' in the SAME basis as a Samco candle's `t`.

    Samco encodes candle `t` as IST wall-clock stamped as though it were a UTC
    epoch, so it runs 5h30m AHEAD of a true UTC epoch. Comparing a real UTC
    `now` against it made every bar look like it was in the future, so the
    completed-bar filter dropped 100% of them and every signal came back None
    (82 candles → 0 bars). Convert, never compare across bases.
    """
    ist = datetime.now(timezone.utc).astimezone(_IST)
    return int(ist.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _five_min_bars(candles: list[dict[str, Any]], entry_ms: int) -> list[dict[str, Any]]:
    """Completed 5-min OHLC bars (bucketed from 1-min) strictly before entry_ms."""
    buckets: dict[int, dict[str, Any]] = {}
    for c in candles:
        t = int(c.get("t") or 0)
        if t <= 0:
            continue
        b = (t // 300000) * 300000
        o, h, l, cl = (float(c.get("open") or 0), float(c.get("high") or 0),
                       float(c.get("low") or 0), float(c.get("close") or 0))
        cur = buckets.get(b)
        if cur is None:
            buckets[b] = {"o": o, "h": h, "l": l, "c": cl, "start": b}
        else:
            cur["h"] = max(cur["h"], h); cur["l"] = min(cur["l"], l); cur["c"] = cl
    done = [v for b, v in buckets.items() if b + 300000 <= entry_ms]
    return sorted(done, key=lambda v: v["start"])


def _signals(bars: list[dict[str, Any]], side: str) -> dict[str, Any]:
    """Compute competing reversal/confirmation signals for comparison (part b).

    - prior_bar   : last completed 5m bar aligns with side (the naive rule)
    - two_bar_mom : last bar aligns AND closes beyond the prior bar (real momentum,
                    not a single green bar inside a downtrend)
    - not_exhausted: entry is NOT at the extreme of the last 6 bars' range
                    (don't buy the top for a CE / the bottom for a PE)
    Each is True (would fire), False (would block), or None (insufficient data).
    """
    out = {"prior_bar": None, "two_bar_mom": None, "not_exhausted": None}
    if not bars or side not in ("CE", "PE"):
        return out
    last = bars[-1]
    up = last["c"] > last["o"]
    down = last["c"] < last["o"]
    out["prior_bar"] = bool(up) if side == "CE" else bool(down)
    if len(bars) >= 2:
        prev = bars[-2]
        out["two_bar_mom"] = (bool(up and last["c"] > prev["c"]) if side == "CE"
                              else bool(down and last["c"] < prev["c"]))
    if len(bars) >= 6:
        recent = bars[-6:]
        hi = max(b["h"] for b in recent)
        lo = min(b["l"] for b in recent)
        if hi > lo:
            pos = (last["c"] - lo) / (hi - lo)     # 0 = range low, 1 = range high
            out["not_exhausted"] = bool(pos < 0.85) if side == "CE" else bool(pos > 0.15)
    return out


@asynccontextmanager
async def _own_session(uid: str):
    """Bind the user's OWN Samco session for the candle read, then restore.

    `_fetch_candles` returns [] — NOT an exception — when no session is bound, so
    an unbound read fails silently and every capture lands 0 bars / all-None
    signals. The entry path runs unbound, which is why the harness recorded
    entries but never a usable signal. The paper engine shares this global
    session, so always restore the previous one.
    """
    prev = None
    try:
        sid = await samco_auth.get_token_for(uid)
        if sid:
            prev = samco3.current_session()
            samco3.set_session(uid, sid)
        yield
    finally:
        if prev is not None:
            samco3.set_session(*prev)


async def _candles_for(uid: str | None, und: str) -> list[dict[str, Any]]:
    """1-min candles for `und`, read under `uid`'s session. Never raises."""
    from . import bounce_detector as bd
    # The F&O underlying name is not always its cash scrip (LT → LT-EQ), and a
    # miss returns [] silently, so resolve through ScripMaster first.
    try:
        from app.live_sleeve.execute import resolve_cash_sym
        target = resolve_cash_sym(und) or und
    except Exception:  # noqa: BLE001 — resolution is a helper, not a gate
        target = und
    try:
        if uid:
            async with _own_session(uid):
                c1m = await bd._fetch_candles(target)
        else:
            c1m = await bd._fetch_candles(target)
    except Exception as exc:  # noqa: BLE001 — measurement must never break a fire
        log.warning("reversal_shadow_candle_error", uid=uid, underlying=target,
                    err=str(exc)[:140])
        return []
    if not c1m:
        # Loud on purpose: silent 0-candle reads are what made this harness useless.
        log.warning("reversal_shadow_no_candles", uid=uid, underlying=und,
                    msg="candle read returned nothing — signals will be None")
    return c1m or []


async def live_signal(candidate: dict[str, Any], uid: str | None = None) -> dict[str, Any]:
    """Compute the reversal signals for a candidate RIGHT NOW (candles fresh) —
    used by the enforcement gate once a winning signal is chosen. Returns the
    same {signal: True|False|None} dict as the shadow capture."""
    symbol = candidate.get("optionSymbol") or candidate.get("symbol") or ""
    side = _side_of(symbol, candidate.get("side"))
    und = (candidate.get("underlying") or "").upper()
    if not und or "_" in und:
        und = _underlying_of(symbol, None) or (candidate.get("symbol") or "").upper()
    c1m = await _candles_for(uid, und)
    return _signals(_five_min_bars(c1m, _entry_ms_now()), side)


async def record_at_entry(uid: str, candidate: dict[str, Any],
                          entry_price: float, order_id: str | None = None) -> None:
    """Capture the reversal signals AT ENTRY (candles fresh) — log-only, never
    blocks a fire. Post-hoc is impossible (Samco keeps only ~9h of 1-min bars),
    so this is the only reliable measurement. Outcome (pnl) is backfilled later
    by report() via the order id (joined to paper_trades.trade_key)."""
    try:
        await _ensure()
        from app.repositories import users as users_data
        user_id = await users_data.ensure_user(uid)
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        symbol = candidate.get("optionSymbol") or candidate.get("symbol") or ""
        side = _side_of(symbol, candidate.get("side"))
        und = (candidate.get("underlying") or "").upper()
        if not und or "_" in und:
            und = _underlying_of(symbol, None) or (candidate.get("symbol") or "").upper()
        entry_ms = _entry_ms_now()      # candle basis (IST-as-UTC), not `now`
        c1m = await _candles_for(uid, und)
        bars = _five_min_bars(c1m, entry_ms)
        sigs = _signals(bars, side)
        last = bars[-1] if bars else {}
        await db.execute(
            """INSERT INTO reversal_shadow
                 (user_id, day, symbol, underlying, side, entry_time, entry_order_id,
                  would_pass, signals_json, bar_open, bar_close, captured_at_entry, reason)
               VALUES (:u,:d,:s,:un,:sd,:et,:oid,:wp,:sj,:bo,:bc,1,:rs)
               ON DUPLICATE KEY UPDATE would_pass=VALUES(would_pass),
                 signals_json=VALUES(signals_json), bar_open=VALUES(bar_open),
                 bar_close=VALUES(bar_close), entry_order_id=VALUES(entry_order_id),
                 captured_at_entry=1, reason=VALUES(reason)""",
            {"u": user_id, "d": day, "s": symbol, "un": und, "sd": side, "et": now,
             "oid": order_id,
             "wp": (1 if sigs["prior_bar"] is True else 0 if sigs["prior_bar"] is False else None),
             "sj": json.dumps(sigs), "bo": last.get("o"), "bc": last.get("c"),
             "rs": (f"{len(c1m)} candles; {len(bars)} bars; "
                    f"prior_bar={sigs['prior_bar']}")},
        )
    except Exception as e:  # noqa: BLE001 — measurement must NEVER break a fire
        log.warning("reversal_shadow_capture_failed", err=str(e))


async def report(uid: str, day: str | None = None) -> dict[str, Any]:
    """Backfill outcomes and score each signal: for entries it would FIRE vs
    BLOCK, the win-rate and P&L — so we can see which signal best separates
    winners from losers before enforcing anything."""
    await _ensure()
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    if not day:
        day = datetime.now(timezone.utc).date().isoformat()
    # Backfill pnl by exact order-id link.
    #
    # JOINS ON `pt.trade_key`, NOT `pt.entry_order_id` (fixed 2026-09-01). This
    # matched ZERO rows for its entire life: `paper_trades.entry_order_id` is
    # BIGINT UNSIGNED (a leftover from numeric broker order ids) and a paper
    # order id is a STRING, so the column is NULL on every one of 3,387 rows and
    # cannot even be written. `trade_key` holds exactly the id this table
    # recorded at entry and is varchar(191), 100% populated.
    #
    # Consequence of the bug: 2,432 entry-quality rows captured since 16-Jul,
    # `pnl` never backfilled on any of them, so report() below always saw
    # "pnl IS NOT NULL" = empty and returned nothing. The measurement ran
    # perfectly and the answer was never readable.
    #
    # Two joining hazards, both load-bearing:
    #   * COLLATE — reversal_shadow is utf8mb4_0900_ai_ci, paper_trades is
    #     utf8mb4_unicode_ci; without the cast MySQL raises "Illegal mix of
    #     collations".
    #   * SUBSTRING_INDEX — a partially-booked trade's key is suffixed
    #     `<position_key>_P<qty>`; strip it or those trades never match.
    await db.execute(
        """UPDATE reversal_shadow rs
             JOIN paper_trades pt ON pt.user_id = rs.user_id
                  AND SUBSTRING_INDEX(pt.trade_key, '_P', 1)
                      COLLATE utf8mb4_unicode_ci = rs.entry_order_id
              SET rs.pnl = pt.pnl
            WHERE rs.user_id = :u AND rs.day = :d AND rs.entry_order_id IS NOT NULL
              AND pt.exit_time IS NOT NULL""",
        {"u": user_id, "d": day},
    )
    rows = await db.query(
        """SELECT signals_json, pnl FROM reversal_shadow
            WHERE user_id = :u AND day = :d AND captured_at_entry = 1
              AND pnl IS NOT NULL""",
        {"u": user_id, "d": day},
    )
    names = ["prior_bar", "two_bar_mom", "not_exhausted"]
    agg = {nm: {"fire_n": 0, "fire_win": 0, "fire_pnl": 0.0,
                "block_n": 0, "block_win": 0, "block_pnl": 0.0} for nm in names}
    for r in rows:
        try:
            sigs = json.loads(r["signals_json"] or "{}")
        except (ValueError, TypeError):
            continue
        pnl = float(r["pnl"] or 0)
        for nm in names:
            v = sigs.get(nm)
            if v is True:
                agg[nm]["fire_n"] += 1; agg[nm]["fire_win"] += (pnl > 0); agg[nm]["fire_pnl"] += pnl
            elif v is False:
                agg[nm]["block_n"] += 1; agg[nm]["block_win"] += (pnl > 0); agg[nm]["block_pnl"] += pnl
    for nm in names:
        a = agg[nm]
        a["fire_pnl"] = round(a["fire_pnl"]); a["block_pnl"] = round(a["block_pnl"])
        a["net_if_enforced"] = -a["block_pnl"]     # + = blocking these helps the day
    return {"day": day, "scored_trades": len(rows), "signals": agg}


def _side_of(symbol: str, side: str | None) -> str:
    if side in ("CE", "PE"):
        return side
    s = (symbol or "").upper()
    if s.endswith("CE"):
        return "CE"
    if s.endswith("PE"):
        return "PE"
    if "_" in s:      # token → ScripMaster optType (BUY/SELL side is uninformative)
        from app.live_sleeve.execute import contract_meta
        ot = (contract_meta(s) or {}).get("optType")
        if ot in ("CE", "PE"):
            return ot
    return side or ""


async def evaluate_day(uid: str, day: str | None = None) -> dict[str, Any]:
    """Compute the shadow confirmation for every fired trade on `day` and store
    it. Returns a summary correlating would-pass vs outcome."""
    await _ensure()
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    if not day:
        day = datetime.now(timezone.utc).date().isoformat()
    # Bind a Samco quote-session in THIS task's context (ContextVar-isolated), so
    # the underlying candle fetch works from the request/cron context.
    try:
        from .scheduler import _ensure_session
        await _ensure_session(uid)
    except Exception as exc:  # noqa: BLE001
        log.warning("reversal_shadow_session_bind_failed", err=str(exc))
    rows = await db.query(
        """SELECT symbol, side, entry_time, pnl, meta_json
             FROM paper_trades
            WHERE user_id = :u AND exit_time IS NOT NULL AND DATE(entry_time) = :d
            ORDER BY entry_time""",
        {"u": user_id, "d": day},
    )
    n = passed = blocked = unknown = 0
    blocked_losers = blocked_pnl = 0
    passed_losers = passed_pnl = 0
    _candles: dict[str, list[dict[str, Any]]] = {}   # underlying → full-day 1-min
    for r in rows:
        side = _side_of(r["symbol"], r.get("side"))
        und = _underlying_of(r["symbol"], r.get("meta_json"))
        et = r.get("entry_time")
        pnl = float(r.get("pnl") or 0)
        would = {"pass": None, "reason": "no underlying"}
        if und and et:
            if und not in _candles:
                _candles[und] = await _fetch_full_day(und, day)
            et_utc = et.replace(tzinfo=timezone.utc) if et.tzinfo is None else et
            would = _confirm_from(_candles[und], side, int(et_utc.timestamp() * 1000))
        n += 1
        p = would.get("pass")
        if p is True:
            passed += 1; passed_pnl += pnl; passed_losers += (pnl < 0)
        elif p is False:
            blocked += 1; blocked_pnl += pnl; blocked_losers += (pnl < 0)
        else:
            unknown += 1
        await db.execute(
            """INSERT INTO reversal_shadow
                 (user_id, day, symbol, underlying, side, entry_time, would_pass,
                  bar_open, bar_close, pnl, reason)
               VALUES (:u,:d,:s,:un,:sd,:et,:wp,:bo,:bc,:pnl,:rs)
               ON DUPLICATE KEY UPDATE underlying=VALUES(underlying),
                 side=VALUES(side), would_pass=VALUES(would_pass),
                 bar_open=VALUES(bar_open), bar_close=VALUES(bar_close),
                 pnl=VALUES(pnl), reason=VALUES(reason)""",
            {"u": user_id, "d": day, "s": r["symbol"], "un": und, "sd": side,
             "et": et, "wp": (1 if p is True else 0 if p is False else None),
             "bo": would.get("bar_open"), "bc": would.get("bar_close"),
             "pnl": pnl, "rs": would.get("reason")},
        )
    summary = {
        "day": day, "uid": uid, "trades": n,
        "would_fire": passed, "would_block": blocked, "unknown": unknown,
        "blocked_trades_pnl": round(blocked_pnl),        # P&L the filter would REMOVE
        "blocked_losers": blocked_losers,
        "would_fire_pnl": round(passed_pnl),             # P&L the filter would KEEP
        "kept_losers": passed_losers,
        "net_effect_if_enforced": round(-blocked_pnl),   # + = filter improves the day
    }
    log.info("reversal_shadow_evaluated", **{k: summary[k] for k in
             ("day", "trades", "would_fire", "would_block", "net_effect_if_enforced")})
    return summary
