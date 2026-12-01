"""Index trend (opening-range breakout) — SHADOW RECORD ONLY. (2026-11-19)

WHY. On 19-Nov every index rose 1.2-1.6% from a 09:30 low and closed at the
high; the book (a short-hold mean-reversion system) kept almost none of it.
Tuning its exits to ride trends failed every test (see memory
trend-day-fixes-rejected). The honest alternative is a separate trend rule, and
a backtest on 43 days of index bars gave it only ~+0.1R/trade in index points —
negative in the first half of the sample, positive in the second. Not tradable
on that evidence, so this RECORDS what it would have done, every day, with the
REAL option price, and places nothing.

THE RULE (one trade per index per day):
  * opening range = 09:15 to OR_END (default 09:45) high/low
  * after OR_END and no later than LAST_ENTRY (13:00): first 1-min close above
    OR high × (1+BUF) → long (ATM CE); below OR low × (1−BUF) → short (ATM PE)
  * initial stop = the opposite side of the range; then trail TRAIL_PCT from the
    best index price since entry; flat at EXIT (15:15)
It only ever looks at bars up to the current minute, so computing it after the
close gives exactly what it would have done live.

WHAT IS RECORDED (table trend_orb_shadow): the index trade and R in index
points (futures-equivalent), plus the ATM option of the nearest expiry at the
entry spot — its 1-min close at entry and exit — so theta and spread are in the
number instead of being assumed away. Judge it on opt_pnl_pct over weeks, choppy
days included, before it is ever allowed to place a paper order.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.database import client as db

log = structlog.get_logger("trend-orb-shadow")
IST = ZoneInfo("Asia/Kolkata")

OR_END = os.getenv("ITB_TREND_ORB_OR_END", "09:45")
LAST_ENTRY = os.getenv("ITB_TREND_ORB_LAST_ENTRY", "13:00")
EXIT_HM = os.getenv("ITB_TREND_ORB_EXIT", "15:15")
TRAIL_PCT = float(os.getenv("ITB_TREND_ORB_TRAIL_PCT", "0.5"))
BUF_PCT = float(os.getenv("ITB_TREND_ORB_BUF_PCT", "0.05"))

INDICES = {  # name: (spot token, option exchange)
    "NIFTY": ("-21", "NFO"), "BANKNIFTY": ("-22", "NFO"),
    "FINNIFTY": ("-29", "NFO"), "SENSEX": ("-101", "BFO"),
}

_DDL = """
CREATE TABLE IF NOT EXISTS trend_orb_shadow (
  day DATE NOT NULL,
  underlying VARCHAR(16) NOT NULL,
  side VARCHAR(2) NOT NULL,
  or_high DECIMAL(12,2), or_low DECIMAL(12,2),
  entry_hm CHAR(5), entry_spot DECIMAL(12,2), stop_spot DECIMAL(12,2),
  exit_hm CHAR(5), exit_spot DECIMAL(12,2), exit_how VARCHAR(16),
  r_index DECIMAL(8,3),
  option_sym VARCHAR(40), opt_entry DECIMAL(12,2), opt_exit DECIMAL(12,2),
  opt_pnl_pct DECIMAL(8,2),
  params VARCHAR(80),
  created_at DATETIME NOT NULL,
  PRIMARY KEY (day, underlying)
)"""


def simulate(bars: list[dict[str, Any]], or_end: str = OR_END,
             last_entry: str = LAST_ENTRY, exit_hm: str = EXIT_HM,
             trail_pct: float = TRAIL_PCT, buf_pct: float = BUF_PCT) -> dict[str, Any]:
    """Pure: 1-min bars [{t:'HH:MM' IST, o,h,l,c}] → the day's would-be trade.

    Returns {side:'-'} when the range never breaks inside the entry window."""
    b = [x for x in bars if "09:15" <= x["t"] <= exit_hm]
    rng = [x for x in b if x["t"] < or_end]
    if len(rng) < 5:
        return {"side": "-", "reason": "insufficient_bars"}
    hi = max(x["h"] for x in rng)
    lo = min(x["l"] for x in rng)
    out: dict[str, Any] = {"side": "-", "or_high": hi, "or_low": lo}
    pos = None
    for x in b:
        if x["t"] < or_end:
            continue
        if pos is None:
            if x["t"] > last_entry:
                break
            if x["c"] > hi * (1 + buf_pct / 100):
                pos = {"side": "CE", "entry": x["c"], "stop0": lo, "best": x["c"], "t": x["t"]}
            elif x["c"] < lo * (1 - buf_pct / 100):
                pos = {"side": "PE", "entry": x["c"], "stop0": hi, "best": x["c"], "t": x["t"]}
            continue
        if pos["side"] == "CE":
            pos["best"] = max(pos["best"], x["h"])
            stop = max(pos["stop0"], pos["best"] * (1 - trail_pct / 100))
            if x["l"] <= stop:
                return _close(out, pos, x["t"], stop, "TRAIL" if stop > pos["stop0"] else "STOP")
        else:
            pos["best"] = min(pos["best"], x["l"])
            stop = min(pos["stop0"], pos["best"] * (1 + trail_pct / 100))
            if x["h"] >= stop:
                return _close(out, pos, x["t"], stop, "TRAIL" if stop < pos["stop0"] else "STOP")
    if pos is None:
        return out
    return _close(out, pos, b[-1]["t"], b[-1]["c"], "TIME")


def _close(out: dict, pos: dict, t: str, px: float, how: str) -> dict[str, Any]:
    sign = 1 if pos["side"] == "CE" else -1
    risk = abs(pos["entry"] - pos["stop0"])
    return {**out, "side": pos["side"], "entry_hm": pos["t"], "entry_spot": pos["entry"],
            "stop_spot": pos["stop0"], "exit_hm": t, "exit_spot": round(px, 2),
            "exit_how": how,
            "r_index": round(sign * (px - pos["entry"]) / risk, 3) if risk > 0 else 0.0}


async def _bars(token: str, day: str) -> list[dict[str, Any]]:
    """1-min bars for one day as [{t: 'HH:MM' IST, o, h, l, c}]."""
    from . import samco3
    raw = await samco3.candles(token, start_iso=f"{day}T09:15:00", end_iso=f"{day}T15:30:00")
    out = []
    for b in raw:
        hm = datetime.fromtimestamp(b["t"] / 1000, timezone.utc).strftime("%H:%M")  # IST wall clock
        out.append({"t": hm, "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"]})
    return out


async def _atm_option(name: str, exch: str, spot: float, side: str) -> str | None:
    from . import samco3
    exp = await samco3.expiry_list(name, exch, "Index Option")
    exp_str = ((exp or {}).get("expL") or [None])[0]
    if not exp_str:
        return None
    chain = await samco3.get_option_chain(name, exp_str, exch)
    rows = [r for r in (chain or {}).get("strPr") or [] if r.get("prc")]
    if not rows:
        return None
    row = min(rows, key=lambda r: abs(float(r["prc"]) - spot))
    return ((row.get("ce" if side == "CE" else "pe")) or {}).get("sym")


def _close_at(bars: list[dict[str, Any]], hm: str) -> float | None:
    before = [x["c"] for x in bars if x["t"] <= hm and x["c"] > 0]
    return before[-1] if before else None


async def record_day(day: str | None = None) -> list[dict[str, Any]]:
    """Compute and store the day's would-be trades for every index. Idempotent
    (REPLACE on (day, underlying)). The caller must have a quote session bound."""
    day = day or datetime.now(IST).date().isoformat()
    await db.execute(_DDL, {})
    params = f"or{OR_END} last{LAST_ENTRY} trail{TRAIL_PCT} buf{BUF_PCT} exit{EXIT_HM}"
    out = []
    for name, (tok, exch) in INDICES.items():
        try:
            bars = await _bars(tok, day)
            r = simulate(bars)
            row = {"day": day, "underlying": name, "side": r["side"],
                   "or_high": r.get("or_high"), "or_low": r.get("or_low"),
                   "entry_hm": r.get("entry_hm"), "entry_spot": r.get("entry_spot"),
                   "stop_spot": r.get("stop_spot"), "exit_hm": r.get("exit_hm"),
                   "exit_spot": r.get("exit_spot"), "exit_how": r.get("exit_how"),
                   "r_index": r.get("r_index"), "option_sym": None, "opt_entry": None,
                   "opt_exit": None, "opt_pnl_pct": None, "params": params,
                   "now": datetime.now(IST).replace(tzinfo=None)}
            if r["side"] in ("CE", "PE"):
                sym = await _atm_option(name, exch, r["entry_spot"], r["side"])
                if sym:
                    ob = await _bars(sym, day)
                    e = _close_at(ob, r["entry_hm"])
                    x = _close_at(ob, r["exit_hm"])
                    row.update(option_sym=sym, opt_entry=e, opt_exit=x,
                               opt_pnl_pct=round((x / e - 1) * 100, 2) if e and x else None)
            await db.execute(
                """REPLACE INTO trend_orb_shadow
                   (day, underlying, side, or_high, or_low, entry_hm, entry_spot, stop_spot,
                    exit_hm, exit_spot, exit_how, r_index, option_sym, opt_entry, opt_exit,
                    opt_pnl_pct, params, created_at)
                   VALUES (:day,:underlying,:side,:or_high,:or_low,:entry_hm,:entry_spot,
                    :stop_spot,:exit_hm,:exit_spot,:exit_how,:r_index,:option_sym,:opt_entry,
                    :opt_exit,:opt_pnl_pct,:params,:now)""", row)
            out.append(row)
        except Exception as e:  # noqa: BLE001 — one index failing must not lose the rest
            log.warning("trend_orb_shadow_index_failed", index=name, err=str(e)[:160])
    log.info("trend_orb_shadow_recorded", day=day,
             trades=[(o["underlying"], o["side"], o["r_index"], o["opt_pnl_pct"]) for o in out])
    return out
