"""Per-contract trade geometry — SHADOW capture only (2026-08-31).

WHY. The book runs blanket percent exits, and the 14-day clean read priced the
consequences at both ends of the premium scale: an 8% stop on a <Rs 5 option
sits inside the spread (65% SL rate, 77% of stops dead inside 10 minutes),
while on a Rs 400+ option the stop behaves best and each hit costs the most
rupees, because qty does not shrink as premium grows. One defect, two symptoms.

The proposed replacement expresses risk in the CONTRACT'S OWN MEASURED NOISE:

    N            = ATR of the option's recent 5-min bars (its typical wiggle)
    stop         = fill − K_STOP · N          (a thesis-sized stop)
    target       = fill + M_TARGET · N        (the win-rate/R:R design point)
    qty_shadow   = the rupee risk the ACTUAL trade took, re-spent on the wider
                   stop — qty·(fill − sl_actual) ÷ (K_STOP·N), rounded to lots.
                   Wider stop → fewer lots → SAME rupees at risk. The coupling
                   is the whole idea; without it a wide stop is just more risk.

THIS MODULE CHANGES NOTHING. It computes that geometry at entry time and writes
one row per fire next to what the trade actually got. The 2026-08-10 time-stop
was removed the day it shipped precisely because nothing recorded what a rule
would have done before it was enforced ("only entry and exit marks are stored")
— this table is the instrument that class of decision was missing.

WHY AT ENTRY AND NOT POST-HOC: Samco keeps only ~9h of 1-min bars (see
reversal_shadow, same constraint). The noise measurement is impossible to
reconstruct later; rows older than the retention window can never be
back-filled. The would-have-outcome EVALUATOR (did the shadow stop/target hit
first?) is deliberately NOT in this module — it is its own step, and it must
run within the same retention window.

Fail-open everywhere: a candle outage, a missing stop, a full table — none of
it may ever touch a fire. When candles fail we still write the row with
noise_method='floor_pct' so the fallback rate is itself measured; if that
method dominates, the finding is "candles are unreliable at entry", which is
worth knowing before any of this is ever enforced.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.database import client as db
from app.services import samco3

log = structlog.get_logger("trade_geometry")

_IST = ZoneInfo("Asia/Kolkata")

GEOM_SHADOW_ON = os.getenv("ITB_GEOM_SHADOW", "1") == "1"
# k=2.5 noise units of stop room: wide enough that ordinary wiggle does not
# cross it (the <10-minute deaths), tight enough that a real reversal does.
K_STOP = float(os.getenv("ITB_GEOM_K_STOP", "2.5"))
# m/k = 0.8 → R:R 0.8, breakeven win rate 55.6% — the "near target, wide stop"
# mean-reversion profile the 70%-win-rate design point needs. Shadow data will
# say whether that pair is achievable BEFORE anything is enforced.
M_TARGET = float(os.getenv("ITB_GEOM_M_TARGET", "2.0"))
# Noise window: last hour of 5-min bars. Shorter reacts to the open; longer
# smears a regime change. Recorded per row so it can be revisited.
NOISE_BARS_5M = int(os.getenv("ITB_GEOM_NOISE_BARS", "12"))
# Fallback when candles fail: a flat fraction of the fill. ONE deliberately
# crude constant, not a fake per-segment table — rows carrying it are marked
# 'floor_pct' and analysed separately, never averaged in as if measured.
NOISE_FLOOR_PCT = float(os.getenv("ITB_GEOM_NOISE_FLOOR_PCT", "1.5"))
# An ATR from fewer bars than this is not a measurement. First live test
# (01-Sep, 09:52): a FINNIFTY option 37 minutes into the session produced a
# 3-bar "ATR" of 25% of premium, dominated by one opening print 50% away from
# the running price — k·N would have put the shadow stop at −63%. Below this
# floor we take the floor_pct fallback and say so, rather than record noise
# that is mostly the opening auction.
NOISE_MIN_BARS = int(os.getenv("ITB_GEOM_MIN_BARS", "4"))

_DDL = """
CREATE TABLE IF NOT EXISTS shadow_trade_geometry (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  day DATE NOT NULL,
  symbol VARCHAR(96) NOT NULL,
  generator VARCHAR(48) NULL,
  entry_order_id VARCHAR(64) NULL,      -- PAPER_<ts>_<rnd>; join to paper_trades.TRADE_KEY, NOT entry_order_id (BIGINT, always NULL)
  entry_time DATETIME NULL,
  entry_price DECIMAL(18,4) NOT NULL,
  lot_size INT NULL,
  qty_actual INT NULL,
  sl_actual DECIMAL(18,4) NULL,
  target_actual DECIMAL(18,4) NULL,
  noise DECIMAL(18,6) NULL,             -- N, in premium rupees
  noise_pct DECIMAL(10,4) NULL,         -- N / fill * 100
  noise_method VARCHAR(24) NOT NULL,    -- 'option_atr_5m' | 'floor_pct'
  noise_bars INT NULL,
  k_stop DECIMAL(6,2) NULL,
  m_target DECIMAL(6,2) NULL,
  sl_shadow DECIMAL(18,4) NULL,
  target_shadow DECIMAL(18,4) NULL,
  qty_shadow INT NULL,
  risk_rupees DECIMAL(14,2) NULL,       -- what the ACTUAL trade risked; qty_shadow re-spends it
  reason VARCHAR(255) NULL,
  evaluated TINYINT NOT NULL DEFAULT 0, -- reserved for the (separate) evaluator step
  outcome_json LONGTEXT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_trade (user_id, day, symbol, entry_time),
  INDEX idx_day (day),
  INDEX idx_eval (evaluated, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


def _bucket_5m(c1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """1-min OHLC bars → completed 5-min buckets, oldest first."""
    buckets: dict[int, dict[str, Any]] = {}
    for c in c1m:
        # samco3.candles() names the epoch-ms timestamp "t" — verified against a
        # live response 01-Sep, after a wrong guess here silently zeroed every
        # bar and sent all rows to the floor fallback.
        ts = int(c.get("t") or c.get("time") or c.get("ts") or 0)
        if ts <= 0:
            continue
        b = ts - (ts % (5 * 60 * 1000))
        cur = buckets.get(b)
        if cur is None:
            buckets[b] = {"t": b, "open": c["open"], "high": c["high"],
                          "low": c["low"], "close": c["close"]}
        else:
            cur["high"] = max(cur["high"], c["high"])
            cur["low"] = min(cur["low"], c["low"])
            cur["close"] = c["close"]
    return [buckets[k] for k in sorted(buckets)]


def _atr(bars: list[dict[str, Any]], n: int) -> tuple[float, int]:
    """Mean true range of the last n bars. Returns (atr, bars_used)."""
    if len(bars) < 2:
        return 0.0, 0
    trs: list[float] = []
    for prev, cur in zip(bars[:-1], bars[1:]):
        pc = float(prev["close"])
        tr = max(float(cur["high"]) - float(cur["low"]),
                 abs(float(cur["high"]) - pc),
                 abs(float(cur["low"]) - pc))
        if tr > 0:
            trs.append(tr)
    if not trs:
        return 0.0, 0
    tail = trs[-n:]
    return sum(tail) / len(tail), len(tail)


async def _measure_noise(option_symbol: str, fill: float) -> dict[str, Any]:
    """The contract's noise unit N, with the method that produced it."""
    day = datetime.now(_IST).strftime("%Y-%m-%d")
    try:
        c1m = await samco3.candles(
            option_symbol,
            start_iso=f"{day}T00:00:00.000Z",
            end_iso=f"{day}T23:59:59.000Z",
            resolution="1MIN",
        )
    except Exception as e:  # noqa: BLE001 — outage → floor, never raise
        log.info("geom_candles_failed", symbol=option_symbol, err=str(e)[:90])
        c1m = []
    bars = _bucket_5m(c1m or [])
    atr, used = _atr(bars, NOISE_BARS_5M)
    if atr > 0 and used >= NOISE_MIN_BARS:
        return {"noise": atr, "method": "option_atr_5m", "bars": used}
    return {"noise": fill * NOISE_FLOOR_PCT / 100.0,
            "method": "floor_pct", "bars": used or len(bars)}


async def record_at_entry(uid: str, candidate: dict[str, Any],
                          fill_price: float, *, qty: int,
                          trade: dict[str, Any] | None = None,
                          order_id: str | None = None) -> None:
    """Compute + persist the shadow geometry for one fired paper entry.

    Called from place_entry step 9, AFTER monitor.register_trade — `trade`
    carries the ACTUAL sl/target the monitor just set, which is what the
    rupee-risk coupling is anchored to. Best-effort: never raises.
    """
    if not GEOM_SHADOW_ON:
        return
    try:
        await _ensure()
        fill = float(fill_price or 0)
        if fill <= 0:
            return
        symbol = candidate.get("optionSymbol") or candidate.get("symbol") or ""
        lot = int(candidate.get("lotSize") or 0)

        # Candles by the pinned Samco TOKEN, not the display symbol: symbol search
        # cannot resolve full option symbols (FINNIFTY29SEP2626050PE → empty
        # result → no fetch at all, first live test 01-Sep). place_entry pins
        # `samcoToken` on the candidate at the phantom-strike guard, well
        # before this hook runs, so the real path always has it.
        m = await _measure_noise(candidate.get("samcoToken") or symbol, fill)
        noise = float(m["noise"])
        sl_shadow = round(fill - K_STOP * noise, 2)
        target_shadow = round(fill + M_TARGET * noise, 2)

        # The coupling. Anchor rupee risk to what THIS trade actually risked
        # (qty × distance to its real stop); the shadow spends the same rupees
        # on the wider stop. Stop missing → fall back to the configured slPct
        # so the row is never silently qty-less.
        sl_actual = (trade or {}).get("sl")
        target_actual = (trade or {}).get("target")
        reason = None
        if sl_actual and float(sl_actual) < fill:
            risk = qty * (fill - float(sl_actual))
        else:
            from app.services.monitor import _pcts
            cfg = await _pcts(uid, generator=candidate.get("generator"))
            risk = qty * fill * float(cfg.get("slPct") or 0.08)
            reason = "sl_actual missing — risk derived from configured slPct"

        stop_dist = K_STOP * noise
        qty_shadow = 0
        if stop_dist > 0 and lot > 0:
            qty_shadow = int(risk / stop_dist / lot) * lot  # round DOWN to lots
            if qty_shadow <= 0:
                qty_shadow = lot   # the floor is one lot, matching live behaviour
                reason = (reason or "") + " · risk<1 lot at shadow stop — floored"

        from app.repositories import users as users_data
        user_id = await users_data.ensure_user(uid)
        now = datetime.now(timezone.utc)
        await db.execute(
            """INSERT IGNORE INTO shadow_trade_geometry
               (user_id, day, symbol, generator, entry_order_id, entry_time,
                entry_price, lot_size, qty_actual, sl_actual, target_actual,
                noise, noise_pct, noise_method, noise_bars, k_stop, m_target,
                sl_shadow, target_shadow, qty_shadow, risk_rupees, reason)
               VALUES (:u, :d, :s, :g, :oid, :et, :ep, :lot, :qa, :sla, :tga,
                       :n, :np, :nm, :nb, :k, :m, :sls, :tgs, :qs, :risk, :r)""",
            {"u": user_id, "d": now.astimezone(_IST).date().isoformat(),
             "s": symbol, "g": candidate.get("generator"),
             "oid": order_id, "et": now.strftime("%Y-%m-%d %H:%M:%S"),
             "ep": fill, "lot": lot or None, "qa": qty,
             "sla": float(sl_actual) if sl_actual else None,
             "tga": float(target_actual) if target_actual else None,
             "n": round(noise, 6), "np": round(noise / fill * 100, 4),
             "nm": m["method"], "nb": m["bars"], "k": K_STOP, "m": M_TARGET,
             "sls": sl_shadow, "tgs": target_shadow, "qs": qty_shadow or None,
             "risk": round(risk, 2), "r": (reason or "").strip(" ·") or None})
        log.info("geom_shadow_recorded", symbol=symbol, method=m["method"],
                 noise_pct=round(noise / fill * 100, 2), sl_shadow=sl_shadow,
                 target_shadow=target_shadow, qty_actual=qty, qty_shadow=qty_shadow)
    except Exception as e:  # noqa: BLE001 — shadow must never touch a fire
        log.info("geom_shadow_failed", err=str(e)[:120])
