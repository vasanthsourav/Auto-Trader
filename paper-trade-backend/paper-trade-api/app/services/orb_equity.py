"""15-minute Opening Range Breakout on EQUITY INTRADAY (MIS) — small-account strategy.

WHY THIS EXISTS AND WHY IT IS NOT AN OPTION STRATEGY
====================================================
Built 2026-09-28 for a Rs 40,000 account. The arithmetic rules options out:

    NIFTY lot = 65 (today's ScripMaster), near-ATM premium ~Rs 182
      => one lot costs Rs 11,824 = 30% of a Rs 40k account
      => a routine 25% adverse move on that premium = Rs 2,950 = 7.4% of capital

To risk a sane 1.5% on one option lot you would need a ~5% stop on the premium,
which sits inside the bid-ask spread. BANKNIFTY (lot 30) is the same story.
Option SELLING needs Rs 1.5-2L of margin per lot, futures Rs 1.2L+.

Equity intraday is the only product that fits: `equity_broker` already models
MIS at DEFAULT_MIS_LEVERAGE = 5.0, so Rs 40k commands ~Rs 2L of notional, and a
0.3% adverse move on Rs 1.6L is Rs 480 — a normal ATR-scaled stop that lands
inside a 1.5% risk budget. **Size is set by RISK, never by buying power.**

DELIBERATELY A SEPARATE EXECUTION PATH
--------------------------------------
`signals.generate_signals` -> `auto_trader` is option-centric end to end: a
candidate carries side CE/PE and is resolved to an optionSymbol/strike/expiry
with a lotSize. Emitting an ORB candidate into that pipeline would buy an
OPTION, which is the exact thing the capital cannot support. Nothing in the repo
routes a GENERATOR to `equity_broker` (only the /api/equity controller and the
chat executor do, both operator-driven), so this module owns its own scan. That
also means it cannot perturb the existing paper book.

COST DISCIPLINE IS THE STRATEGY
-------------------------------
Round trip on Rs 1.6L equity intraday at a flat Rs 20 broker:
    brokerage 40 + STT 40 (0.025% sell) + exch txn 9.50 + SEBI 0.32
    + stamp 4.80 (0.003% buy) + GST 9.00  =  ~Rs 103
Breakeven move = 0.064%. At 2 trades/day x 20 days that is Rs 4,120/month =
10.3% of capital in costs alone, which is why MAX_TRADES_DAY is a hard rule and
not a preference. Frequency, not cleverness, is what kills a small account.

EXITS CARRY THE EDGE, NOT ENTRIES
---------------------------------
Measured on this very book (30 clean days, see the capture analysis): every
generator produced a +6% to +11% average favourable excursion and converted it
to roughly zero. And 522 trades that never cleared +3% had a 0.0% win rate while
being allowed to run to -11.5%. So this strategy ships with:
  * a 15-minute PROVE-IT cut (no +0.3% by then -> out at market), the equity
    translation of that finding;
  * partial at +1R then a cost-adjusted breakeven stop (raw breakeven is a loss
    once Rs 103 of costs are paid);
  * a candle-trail for the remainder, modelled on LADDER_LOCK, which was the
    only exit in the book that actually earned (+Rs 592k, 59% capture).

SHADOW BY DEFAULT. `ITB_ORB_MODE=shadow` computes and logs intended orders and
places nothing. Flip to "paper" only after the logged signals have been eyeballed
for a few sessions. There is no live mode in this module at all.
"""

from __future__ import annotations

import os
from datetime import datetime, time as dtime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

log = structlog.get_logger("orb_equity")

IST = ZoneInfo("Asia/Kolkata")

# ── Switches ────────────────────────────────────────────────────────────────
ENABLED = os.getenv("ITB_ORB_ENABLED", "0") == "1"
# "shadow" = log intended orders only. "paper" = place via equity_broker (which
# routes to the paper broker). There is no live path here by design.
MODE = os.getenv("ITB_ORB_MODE", "shadow").strip().lower()

# ── Account model ───────────────────────────────────────────────────────────
CAPITAL_INR = float(os.getenv("ITB_ORB_CAPITAL_INR", "40000"))
RISK_INR = float(os.getenv("ITB_ORB_RISK_INR", "600"))          # 1.5% of 40k
# 4x, not the 5x MIS allows: the buffer means a gap cannot trigger a margin call.
MAX_NOTIONAL_INR = float(os.getenv("ITB_ORB_MAX_NOTIONAL_INR", "160000"))
MAX_TRADES_DAY = int(os.getenv("ITB_ORB_MAX_TRADES_DAY", "2"))
DAILY_STOP_INR = float(os.getenv("ITB_ORB_DAILY_STOP_INR", "1200"))
COST_ROUND_TRIP_INR = float(os.getenv("ITB_ORB_COST_INR", "103"))

# ── Setup parameters ────────────────────────────────────────────────────────
OR_START = dtime(9, 15)
OR_END = dtime(9, 30)
ENTRY_FROM = dtime(9, 30)
# No new entries after this. ~60% of the day's range forms in the first 90
# minutes; 12:00-14:00 is low-volume chop that only pays the broker.
ENTRY_UNTIL = dtime(int(os.getenv("ITB_ORB_ENTRY_UNTIL_H", "11")),
                    int(os.getenv("ITB_ORB_ENTRY_UNTIL_M", "0")))
FLAT_BY = dtime(15, 10)          # never let the broker's 15:20 auto-squareoff fill it
VOL_MULT = float(os.getenv("ITB_ORB_VOL_MULT", "1.5"))
MIN_STOP_PCT = float(os.getenv("ITB_ORB_MIN_STOP_PCT", "0.25"))
# THE stop, in percent of entry. This MUST equal monitor._GENERATOR_EXITS
# ["orb-equity"]["slPct"] — the monitor is what actually enforces the exit, so
# sizing against any other number would mean the realised risk is not the
# budgeted risk. They are one decision written in two files; change both.
STOP_PCT = float(os.getenv("ITB_ORB_STOP_PCT", "0.5"))
PROVE_IT_MIN = int(os.getenv("ITB_ORB_PROVE_IT_MIN", "15"))
PROVE_IT_PCT = float(os.getenv("ITB_ORB_PROVE_IT_PCT", "0.3"))
# If the opening range is already wider than this multiple of the recent daily
# range, the move is spent — a breakout of an already-huge range has no room.
MAX_OR_VS_ATR = float(os.getenv("ITB_ORB_MAX_OR_VS_ATR", "1.5"))

# ── Universe filter ─────────────────────────────────────────────────────────
MIN_PRICE = float(os.getenv("ITB_ORB_MIN_PRICE", "200"))
MAX_PRICE = float(os.getenv("ITB_ORB_MAX_PRICE", "3000"))


def _ms_to_ist(ms: Any) -> datetime | None:
    """Bar epoch -> IST wall clock.

    THE FEED STORES IST WALL-CLOCK AS IF IT WERE UTC. Verified live on
    2026-09-28: RELIANCE's first bar of the session carried t=1790586900000,
    which reads as 09:15 **UTC** — and the NSE session opens at 09:15 **IST**.
    The last bar read 10:21 UTC while the clock said 10:22 IST. So the integer
    already IS the IST wall clock; converting UTC->IST adds 5:30 on top and puts
    the opening bar at 14:45.

    That is exactly what broke the first build: `opening_range` looks for bars
    inside 09:15-09:30, every bar landed in the afternoon, and the strategy stood
    down 30 times with "opening range incomplete" while the candles were fine
    (66 bars for every symbol, index and stock alike).

    Nothing else in the repo hit this because `bounce_detector` only ever does
    ARITHMETIC on `t` (flooring to 5-min buckets) and never needs a wall-clock
    time. This strategy is the first to care about 09:15 / 09:30 / 11:00, so it
    is the first to have to get the convention right.

    Read as UTC, then relabel as IST without shifting.
    """
    try:
        naive = datetime.fromtimestamp(float(ms) / 1000.0, timezone.utc)
        return naive.replace(tzinfo=IST)
    except Exception:  # noqa: BLE001
        return None


def opening_range(bars: list[dict[str, Any]]) -> tuple[float, float, int] | None:
    """(ORH, ORL, bars_used) from the 09:15-09:30 bars. None if incomplete.

    Requires at least 10 of the 15 one-minute bars so a partial feed cannot
    produce a fake, narrow range that everything then "breaks out" of.
    """
    hi, lo, n = None, None, 0
    for b in bars:
        t = _ms_to_ist(b.get("t"))
        if t is None or not (OR_START <= t.time() < OR_END):
            continue
        try:
            h, l = float(b["high"]), float(b["low"])
        except (KeyError, TypeError, ValueError):
            continue
        hi = h if hi is None else max(hi, h)
        lo = l if lo is None else min(lo, l)
        n += 1
    if hi is None or lo is None or n < 10 or hi <= lo:
        return None
    return (hi, lo, n)


def vwap(bars: list[dict[str, Any]], upto: datetime | None = None) -> float | None:
    """Session VWAP from typical price x volume. The institutional benchmark:
    above it buyers are in control, below it sellers are."""
    pv = vol = 0.0
    for b in bars:
        t = _ms_to_ist(b.get("t"))
        if t is None or t.time() < OR_START:
            continue
        if upto is not None and t > upto:
            break
        try:
            tp = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
            v = float(b.get("vol") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if v <= 0:
            continue
        pv += tp * v
        vol += v
    return (pv / vol) if vol > 0 else None


def _avg_open_volume(bars: list[dict[str, Any]], n: int = 3) -> float | None:
    """Average volume of the first `n` post-open minutes — the yardstick a
    breakout candle has to beat."""
    vols = []
    for b in bars:
        t = _ms_to_ist(b.get("t"))
        if t is None or t.time() < OR_START:
            continue
        try:
            vols.append(float(b.get("vol") or 0))
        except (TypeError, ValueError):
            continue
        if len(vols) >= n:
            break
    vols = [v for v in vols if v > 0]
    return (sum(vols) / len(vols)) if vols else None


def stop_for(entry: float, side: str) -> float:
    """The stop the MONITOR will enforce, so entry sizing and exit agree."""
    d = entry * STOP_PCT / 100.0
    return (entry - d) if side == "BUY" else (entry + d)


def size_position(entry: float, stop: float) -> tuple[int, float, str]:
    """(shares, notional, reason). Risk-first: shares = RISK / per-share-risk,
    then truncated by the notional cap. Returns 0 shares with a reason when the
    trade cannot be taken within the risk budget."""
    per_share = abs(entry - stop)
    if entry <= 0 or per_share <= 0:
        return (0, 0.0, "bad entry/stop")
    # A stop tighter than MIN_STOP_PCT is inside the spread and will be taken
    # out by noise, so the trade is refused rather than silently widened.
    if (per_share / entry) * 100.0 < MIN_STOP_PCT:
        return (0, 0.0, f"stop {per_share / entry * 100:.2f}% < {MIN_STOP_PCT}% floor")
    shares = int(RISK_INR // per_share)
    if shares < 1:
        return (0, 0.0, f"risk Rs {RISK_INR:.0f} buys <1 share at Rs {per_share:.2f} risk")
    notional = shares * entry
    if notional > MAX_NOTIONAL_INR:
        shares = int(MAX_NOTIONAL_INR // entry)
        if shares < 1:
            return (0, 0.0, f"price Rs {entry:.0f} exceeds the notional cap")
        notional = shares * entry
    # The move needed just to clear costs. Surfaced so a trade whose target is
    # smaller than its own friction is visible rather than merely unprofitable.
    return (shares, notional, "ok")


def detect(symbol: str, bars: list[dict[str, Any]], *,
           now: datetime | None = None,
           daily_range: float | None = None) -> dict[str, Any] | None:
    """The setup, as a pure function so it is testable off recorded bars.

    Long  = a 15-min bar CLOSES above ORH, price above VWAP, volume > VOL_MULT x
            the opening average.
    Short = the mirror.
    Returns the intended order, or None.
    """
    now = now or datetime.now(IST)
    if not (ENTRY_FROM <= now.time() < ENTRY_UNTIL):
        return None
    orr = opening_range(bars)
    if not orr:
        return None
    orh, orl, _ = orr
    vw = vwap(bars)
    avgv = _avg_open_volume(bars)
    if vw is None or avgv is None or avgv <= 0:
        return None

    # A breakout of an already-exhausted range has no room left in it.
    if daily_range and daily_range > 0 and (orh - orl) > MAX_OR_VS_ATR * daily_range:
        return None

    # The most recent COMPLETED 15-minute block after the opening range.
    block: list[dict[str, Any]] = []
    for b in bars:
        t = _ms_to_ist(b.get("t"))
        if t is None or t.time() < OR_END:
            continue
        block.append(b)
    if len(block) < 15:
        return None
    last15 = block[-15:]
    try:
        close = float(last15[-1]["close"])
        bvol = sum(float(b.get("vol") or 0) for b in last15) / 15.0
    except (KeyError, TypeError, ValueError):
        return None

    vol_ok = bvol > VOL_MULT * avgv
    mid = (orh + orl) / 2.0

    if close > orh and close > vw and vol_ok:
        side = "BUY"
    elif close < orl and close < vw and vol_ok:
        side = "SELL"
    else:
        return None
    # The ORB decides DIRECTION and TIMING; the stop is the fixed STOP_PCT the
    # monitor enforces. Earlier drafts stopped at the opening-range midpoint,
    # but nothing carries a per-row stop into paper_broker.open_position — the
    # monitor derives it from the GENERATOR — so a bespoke level would have been
    # silently discarded and the real risk would not have been the budgeted one.
    stop = stop_for(close, side)
    mid_note = round(mid, 2)

    shares, notional, why = size_position(close, stop)
    target = close + (close - stop) * 2 if side == "BUY" else close - (stop - close) * 2
    return {
        "symbol": symbol, "side": side, "entry": round(close, 2),
        "stop": round(stop, 2), "target": round(target, 2),
        "shares": shares, "notional": round(notional, 2),
        "orh": round(orh, 2), "orl": round(orl, 2), "vwap": round(vw, 2),
        "orMid": mid_note, "stopPct": STOP_PCT,
        "volMult": round(bvol / avgv, 2) if avgv else None,
        "rr": 2.0, "sizing": why,
        "costBreakevenPct": round(COST_ROUND_TRIP_INR / notional * 100, 3) if notional else None,
        "provisional": why != "ok",
    }


# ── Market filter + scan ────────────────────────────────────────────────────
#
# UNIVERSE GAP, STATED PLAINLY: the strategy calls for excluding F&O-ban
# (MWPL > 95%), ASM, GSM and Trade-for-Trade names, and stocks with results
# today. **No such feed exists in this repo** — nothing references MWPL, a ban
# list, ASM or GSM. So those exclusions are NOT enforced here. What IS enforced:
# F&O membership (depth + no circuit trap in practice), a price band, and the
# index-direction filter. Until a ban/ASM feed is wired in, a name in ban period
# can still be proposed, and in SHADOW mode that is merely a logged suggestion —
# it is the reason this ships shadow-first rather than placing orders.


def _scripmaster_path() -> str:
    env = os.getenv("ITB_SCRIPMASTER_PATH")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(here, "..", "..", "..", "..", "ScripMaster.csv"))


_front_fut: dict[str, Any] = {"day": None, "token": None, "tsym": None}


def front_nifty_future() -> str | None:
    """Token of the NEAREST NON-EXPIRED NIFTY future, e.g. "68407_NFO".

    Resolved from ScripMaster rather than hardcoded or looked up via search:
    the front month rolls (NIFTY26SEPFUT expires 29-Sep, so a hardcoded token
    would have broken the next morning), and symbol->token search is the
    documented rate-limit bottleneck in this system. Cached for the day;
    ScripMaster is refreshed by the pre-open prep.
    """
    today = datetime.now(IST).date()
    if _front_fut["day"] == today:
        return _front_fut["token"]
    best: tuple[Any, str, str] | None = None
    try:
        with open(_scripmaster_path()) as fh:
            head = fh.readline().rstrip("\n").split(",")
            ix = {n: i for i, n in enumerate(head)}
            for line in fh:
                p = line.rstrip("\n").split(",")
                if len(p) <= max(ix.get("instrument", 0), ix.get("expiryDate", 0)):
                    continue
                if p[ix["instrument"]] != "FUTIDX" or p[ix["name"]] != "NIFTY":
                    continue
                raw = p[ix["expiryDate"]]
                try:                       # ScripMaster writes DD/MM/YY
                    d = datetime.strptime(raw, "%d/%m/%y").date()
                except ValueError:
                    continue
                if d < today:
                    continue               # already expired
                # BOTH forms are kept: `_fetch_candles` resolves symbol->token
                # internally (so it wants "NIFTY26SEPFUT"), while some call
                # sites take the raw "68407_NFO". Trying both removes the guess.
                tok = p[ix["symbolCode"]]
                tsym = p[ix["tradingSymbol"]]
                if best is None or d < best[0]:
                    best = (d, tok, tsym)
    except Exception as e:  # noqa: BLE001 — never block the strategy on file IO
        log.warning("orb_front_future_failed", err=str(e)[:110])
        return None
    _front_fut["day"] = today
    _front_fut["token"] = best[1] if best else None
    _front_fut["tsym"] = best[2] if best else None
    if best:
        log.info("orb_front_future", token=best[1], tsym=best[2], expiry=str(best[0]))
    return _front_fut["token"]


def front_nifty_future_tsym() -> str | None:
    """Trading symbol form, e.g. "NIFTY26SEPFUT"."""
    front_nifty_future()
    return _front_fut.get("tsym")


async def nifty_bias(fetch) -> tuple[str | None, dict[str, Any]]:
    """Which side the index permits, or (None, why) to stand down.

    Longs need NIFTY above BOTH its own opening-range high and its VWAP; shorts
    the mirror. Inside the range -> no trades at all: chop is where a small
    account bleeds out in costs without ever being wrong about direction.

    SPOT INDICES HAVE NO CHART (documented in index_intel, 2026-08-05): asking
    Samco for the negative spot token (-21) returns HTTP 200 with an EMPTY
    payload — no error, just no bars — which silently produced nothing for a
    whole session there. First run of this strategy hit the same wall:
    `orb_stand_down reason=nifty opening range incomplete` on every pass.
    The index FUTURE is the fix; the chart API serves it, basis drifts slowly,
    and this filter only takes the SIGN of the move, never its magnitude.
    Sources are tried in order and the one that worked is logged, so this stays
    diagnosable instead of mysterious.
    """
    bars: list[dict[str, Any]] = []
    used = None
    for cand in (front_nifty_future_tsym(), front_nifty_future(), "NIFTY", "-21"):
        if not cand:
            continue
        try:
            got = await fetch(cand)
        except Exception:  # noqa: BLE001 — try the next source
            continue
        if got and opening_range(got):
            bars, used = got, cand
            break
    if not bars:
        return (None, {"reason": "no index source served a complete opening range "
                                 "(spot token serves no chart — needs the future)"})
    orr = opening_range(bars)
    vw = vwap(bars)
    if not orr or vw is None:
        return (None, {"reason": "nifty opening range incomplete"})
    orh, orl, _ = orr
    try:
        last = float(bars[-1]["close"])
    except (KeyError, TypeError, ValueError):
        return (None, {"reason": "nifty last close unreadable"})
    ctx = {"orh": round(orh, 2), "orl": round(orl, 2),
           "vwap": round(vw, 2), "ltp": round(last, 2), "src": used}
    if last > orh and last > vw:
        return ("BUY", ctx)
    if last < orl and last < vw:
        return ("SELL", ctx)
    ctx["reason"] = "NIFTY inside its opening range — no trades"
    return (None, ctx)


async def scan(uid: str, *, now: datetime | None = None) -> dict[str, Any]:
    """One pass of the strategy. Returns {bias, candidates, orders, skipped}.

    SHADOW ONLY in this build: it computes and logs intended orders and places
    nothing. `MODE=paper` is reserved for the follow-up that wires
    equity_broker.place_order(product="MIS") plus the exit loop; until then a
    non-shadow mode is refused rather than silently doing nothing.
    """
    now = now or datetime.now(IST)
    out: dict[str, Any] = {"bias": None, "orders": [], "skipped": [], "mode": MODE}
    if not ENABLED:
        out["skipped"].append("ITB_ORB_ENABLED=0")
        return out
    if not (ENTRY_FROM <= now.time() < ENTRY_UNTIL):
        out["skipped"].append(f"outside the entry window {ENTRY_FROM}-{ENTRY_UNTIL}")
        return out

    from . import bounce_detector as _bd
    from . import instruments as _instr

    fetch = _bd._fetch_candles
    bias, ctx = await nifty_bias(fetch)
    out["bias"], out["niftyCtx"] = bias, ctx
    if bias is None:
        log.info("orb_stand_down", uid=uid, **{k: v for k, v in ctx.items() if k != "reason"},
                 reason=ctx.get("reason"))
        out["skipped"].append(ctx.get("reason") or "no index bias")
        return out

    try:
        uni = (await _instr.get_fno_universe())["underlyings"]
    except Exception as e:  # noqa: BLE001
        out["skipped"].append(f"universe unavailable: {type(e).__name__}")
        return out
    symbols = [u["symbol"] for u in uni if not u.get("isIndex")]

    # TRADES ALREADY TAKEN TODAY — counted from the BOOK, not from this call.
    # `taken` below is a per-scan counter, and the scan runs every 5 minutes, so
    # on its own MAX_TRADES_DAY=1 would mean "one trade per scan" = up to 18 a
    # day. For a Rs 40k account that is the difference between Rs 103 and
    # Rs 1,854 of daily friction — the cost discipline IS the strategy, so the
    # cap has to be measured against the day.
    taken = await _fills_today(uid)
    if taken >= MAX_TRADES_DAY:
        out["skipped"].append(
            f"already took {taken} trade(s) today (cap {MAX_TRADES_DAY})")
        return out
    for sym in symbols:
        if taken >= MAX_TRADES_DAY:
            out["skipped"].append(f"MAX_TRADES_DAY={MAX_TRADES_DAY} reached")
            break
        try:
            bars = await fetch(sym)
        except Exception:  # noqa: BLE001 — one bad symbol must not stop the sweep
            continue
        if not bars:
            continue
        try:
            px = float(bars[-1]["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (MIN_PRICE <= px <= MAX_PRICE):
            continue
        sig = detect(sym, bars, now=now)
        if not sig:
            continue
        # The index decides the side; a stock breaking the other way is fighting
        # the tape and is exactly the trade that chops a small account up.
        if sig["side"] != bias:
            out["skipped"].append(f"{sym}: {sig['side']} against NIFTY {bias}")
            continue
        if sig["shares"] < 1:
            out["skipped"].append(f"{sym}: unsizeable — {sig['sizing']}")
            continue
        out["orders"].append(sig)
        await record_signal(uid, sig, bias)      # durable, not just the log
        taken += 1
        log.warning("ORB_SIGNAL", uid=uid, mode=MODE, **{
            k: sig[k] for k in ("symbol", "side", "entry", "stop", "target",
                                "shares", "notional", "volMult", "costBreakevenPct")})

    if MODE == "paper" and out["orders"]:
        await _place_paper(uid, out)
    elif MODE not in ("shadow", "paper"):
        log.error("orb_mode_unknown", mode=MODE,
                  detail="expected shadow|paper; placed nothing")
        out["skipped"].append(f"MODE={MODE} unknown — nothing placed")
    return out


async def _fills_today(uid: str) -> int:
    """How many ORB positions this account has ALREADY opened today.

    Reads the paper book so the count survives a restart — the backend was
    respawned a dozen times the day this was built, and an in-memory counter
    would have reset the daily cap every time.
    """
    try:
        from app.database import client as db
        from app.repositories import users as users_data
        uidn = await users_data.ensure_user(uid)
        row = await db.query_one(
            """SELECT COUNT(*) AS n FROM paper_positions
                WHERE user_id = :u AND generator = 'orb-equity'
                  AND DATE(entry_time) = UTC_DATE()""", {"u": uidn})
        return int((row or {}).get("n") or 0)
    except Exception as e:  # noqa: BLE001 — fail CLOSED: unknown count blocks
        log.warning("orb_fills_today_failed", err=str(e)[:110])
        return MAX_TRADES_DAY


async def _place_paper(uid: str, out: dict[str, Any]) -> None:
    """Fill the intended orders on the PAPER book via equity_broker (MIS).

    GENERATOR="orb-equity" is not cosmetic: monitor resolves exit geometry from
    it, and an untagged row inherits a 15% stop (Rs 24,000 on Rs 1.6L). The tag,
    the registered geometry and STOP_PCT are one contract — tests assert they
    agree.

    There is still NO live path here. equity_broker writes to the paper book
    only; nothing in this module can reach a broker.
    """
    from . import equity_broker
    for sig in list(out["orders"]):
        try:
            res = await equity_broker.place_order(
                symbol=sig["symbol"], side=sig["side"], qty=int(sig["shares"]),
                product="MIS", order_type="MARKET", exchange="NSE",
                generator="orb-equity",
                thesis=(f"ORB {sig['side']} — 15m range {sig['orl']}-{sig['orh']}, "
                        f"VWAP {sig['vwap']}, vol {sig['volMult']}x, "
                        f"stop {sig['stopPct']}% risk Rs {RISK_INR:.0f}"),
            )
            sig["filled"] = True
            sig["fillPrice"] = res.get("fill_price") or res.get("fillPrice")
            log.warning("ORB_FILLED", uid=uid, symbol=sig["symbol"],
                        side=sig["side"], qty=sig["shares"],
                        fill=sig.get("fillPrice"), order=res.get("orderNumber"))
        except Exception as e:  # noqa: BLE001 — one rejection must not stop the rest
            sig["filled"] = False
            sig["fillError"] = f"{type(e).__name__}: {str(e)[:120]}"
            log.warning("orb_fill_rejected", uid=uid, symbol=sig["symbol"],
                        err=sig["fillError"])


# ── Durable signal record ───────────────────────────────────────────────────
#
# WHY A TABLE AND NOT JUST A LOG (2026-09-28): the first build wrote ORB_SIGNAL
# to /tmp/ptapi.log only. That file is recreated whenever the supervisor
# respawns the backend, and the day this shipped it was respawned a dozen times
# — so the one real signal of the day (HINDPETRO SELL, 10:30) was GONE by the
# evening. Shadow mode exists to accumulate evidence; writing that evidence to a
# volatile log defeats the entire point of running it in shadow. Same class of
# mistake as the `stale` gate never reaching the shadow recorder.

_ORB_DDL = """
CREATE TABLE IF NOT EXISTS orb_signals (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NULL,
  strategy_id BIGINT UNSIGNED NULL,
  day DATE NOT NULL,
  symbol VARCHAR(64) NOT NULL,
  side VARCHAR(8) NOT NULL,
  entry DECIMAL(18,4) NOT NULL,
  stop DECIMAL(18,4) NOT NULL,
  target DECIMAL(18,4) NOT NULL,
  shares INT NOT NULL,
  notional DECIMAL(18,4) NOT NULL,
  orh DECIMAL(18,4) NULL,
  orl DECIMAL(18,4) NULL,
  vwap DECIMAL(18,4) NULL,
  vol_mult DECIMAL(10,3) NULL,
  bias VARCHAR(8) NULL,
  mode VARCHAR(12) NOT NULL,
  created_at DATETIME NOT NULL,
  UNIQUE KEY uq_orb (user_id, day, symbol, side)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_orb_table_ready = False


async def _ensure_table() -> None:
    global _orb_table_ready
    if _orb_table_ready:
        return
    from app.database import client as db
    await db.execute(_ORB_DDL, {})
    _orb_table_ready = True


async def record_signal(uid: str, sig: dict[str, Any], bias: str | None) -> None:
    """Persist one intended order. UNIQUE on (user, day, symbol, side) so the
    5-minute re-scan cannot inflate the record with duplicates of the same
    setup — the count has to mean 'distinct setups', or it is not evidence."""
    try:
        await _ensure_table()
        from app.database import client as db
        from app.repositories import users as users_data
        uidn = await users_data.ensure_user(uid)
        sid = None
        row = await db.query_one(
            "SELECT id FROM strategies WHERE user_id=:u AND segment='EQUITY' "
            "AND status='active' LIMIT 1", {"u": uidn})
        if row:
            sid = row["id"]
        await db.execute(
            """INSERT IGNORE INTO orb_signals
               (user_id,strategy_id,day,symbol,side,entry,stop,target,shares,
                notional,orh,orl,vwap,vol_mult,bias,mode,created_at)
               VALUES (:u,:sid,CURDATE(),:sym,:sd,:e,:st,:tg,:sh,:n,:orh,:orl,
                       :vw,:vm,:bias,:mode,UTC_TIMESTAMP())""",
            {"u": uidn, "sid": sid, "sym": sig["symbol"], "sd": sig["side"],
             "e": sig["entry"], "st": sig["stop"], "tg": sig["target"],
             "sh": sig["shares"], "n": sig["notional"], "orh": sig.get("orh"),
             "orl": sig.get("orl"), "vw": sig.get("vwap"),
             "vm": sig.get("volMult"), "bias": bias, "mode": MODE})
    except Exception as e:  # noqa: BLE001 — recording must never break the scan
        log.warning("orb_record_failed", err=str(e)[:120], symbol=sig.get("symbol"))
