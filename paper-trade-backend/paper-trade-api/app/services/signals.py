"""
Trade signal generator. Python port of `src/core/signals.js`.

Pipeline (per generate cycle):
  news + bounces  →  candidate aggregation
       →  fetch quote + chain  →  pick ATM strike
       →  18-gate checklist (mechanical-only for AUTO; LLM-supplied for
          index-intel signals)
       →  reality check (over-extended / max-pain / PCR conflict)
       →  score 0..100  →  persist to MySQL `signals_cache`
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from . import samco3
from . import halts
from . import news as news_mod
from . import symbol_map
from . import bounce_detector
from . import index_intel
from .gates import run_checklist
from app.database import client as db
from app.repositories import users as users_data
from config.config_context import config

log = structlog.get_logger("signals")

IST = ZoneInfo("Asia/Kolkata")

NEWS_WINDOW_HOURS = 4
MAX_SIGNALS = 30
SL_PCT = config.trading.sl_pct / 100
TARGET_PCT = config.trading.target_pct / 100

# LAST-RESORT lot-size fallback. `_lot_size_for()` reads ScripMaster first and
# only reaches this table when the contract master cannot be read at all.
#
# Re-verified against ScripMaster 2026-08-04 — 10 of the previous 27 entries had
# rotted since the 2026-05-04 check (HDFCBANK 550→650, ASIANPAINT 300→250,
# BANKNIFTY 35→30, TCS 175→225, WIPRO 2250→3000, ITC 1600→1725, HINDALCO
# 1400→700, COALINDIA 2100→1350, HCLTECH 350→400, BAJFINANCE 125→750). NSE
# revises lots periodically, so THIS TABLE WILL ROT AGAIN. It is corrected here
# only so the degraded path is not actively wrong; the durable fix is that
# ScripMaster wins, and `lot_size_table_stale` is logged whenever they diverge.
DEFAULT_LOT_SIZES = {
    "NIFTY": 65, "BANKNIFTY": 30,
    "RELIANCE": 500, "TCS": 225, "HDFCBANK": 650, "INFY": 400, "ICICIBANK": 700,
    "SBIN": 750, "ITC": 1725, "LT": 175, "AXISBANK": 625, "KOTAKBANK": 2000,
    "BAJFINANCE": 750, "MARUTI": 50, "TATAMOTORS": 1425, "SUNPHARMA": 350,
    "WIPRO": 3000, "HCLTECH": 400, "ASIANPAINT": 250, "BHARTIARTL": 475,
    "ULTRACEMCO": 50, "ONGC": 2250, "NTPC": 1500, "TATASTEEL": 2750,
    "JSWSTEEL": 675, "HINDALCO": 700, "COALINDIA": 1350,
}

IV_RANGES = {
    "NIFTY":     {"low": 10, "high": 18},
    "BANKNIFTY": {"low": 12, "high": 22},
}


# ── Lot size: ScripMaster first, hardcoded table only as a last resort ──
#
# WHY (2026-08-04). DEFAULT_LOT_SIZES was "verified live 2026-05-04" and has
# drifted since: audited against ScripMaster, 10 of 27 entries were WRONG —
# HDFCBANK 550→650, ASIANPAINT 300→250, BANKNIFTY 35→30, TCS 175→225,
# WIPRO 2250→3000, ITC 1600→1725, HINDALCO 1400→700, COALINDIA 2100→1350,
# HCLTECH 350→400, BAJFINANCE 125→750. NSE revises lot sizes periodically, so a
# hardcoded table is guaranteed to rot; the only question is when someone
# notices. A wrong lot silently misprices every cost, margin and P&L figure
# derived from it, and the user sees a quantity that cannot be traded.
#
# ScripMaster is the BROKER'S OWN contract master and is refreshed by the
# scripmaster cron, so it is the authority. The table stays only for the case
# where ScripMaster cannot be read at all.
#
# Read by MAJORITY, not first-match: each underlying has hundreds of option rows
# and a stray malformed row (lot=1) appears among them. Taking the first match
# reported RELIANCE as lot 1 when 684 of its 685 rows say 500 — a single bad row
# would otherwise size a trade 500x wrong. Requires >= 5 agreeing rows and a lot
# > 1 before trusting it.
_LOT_CACHE: dict[str, int] = {}


def _scrip_lot_for(sym: str) -> int | None:
    """Majority lot size for `sym` from ScripMaster, or None if not derivable."""
    key = (sym or "").upper()
    if not key:
        return None
    if key in _LOT_CACHE:
        return _LOT_CACHE[key] or None
    try:
        from collections import Counter
        from app.live_sleeve import execute as _ex
        _ex._load_scrip()
        c: Counter = Counter()
        for _tok, m in (_ex._scrip_tok_meta or {}).items():
            if (m.get("sn") or "").upper() != key:
                continue
            if m.get("optType") not in ("CE", "PE"):
                continue
            try:
                c[int(m.get("lotSiz") or 0)] += 1
            except (TypeError, ValueError):
                continue
        if c:
            lot, n = c.most_common(1)[0]
            if lot > 1 and n >= 5:
                _LOT_CACHE[key] = lot
                return lot
    except Exception as e:  # noqa: BLE001 — never break signal generation
        log.debug("scrip_lot_lookup_failed", symbol=key, err=str(e)[:100])
    _LOT_CACHE[key] = 0          # negative-cache so we don't rescan every call
    return None


def _lot_size_for(sym: str) -> int:
    """Contract lot size. ScripMaster wins; the table is a stale-prone fallback.

    Logs whenever the two disagree, so the table's drift is visible rather than
    silently overridden."""
    real = _scrip_lot_for(sym)
    table = DEFAULT_LOT_SIZES.get(sym)
    if real:
        if table and table != real:
            log.warning("lot_size_table_stale", symbol=sym,
                        hardcoded=table, scripmaster=real)
        return real
    if table:
        log.info("lot_size_fallback_table", symbol=sym, lot=table)
        return table
    log.warning("lot_size_unknown_default_500", symbol=sym)
    return 500


def _classify_iv(symbol: str, iv: float | None) -> dict[str, Any] | None:
    if iv is None:
        return None
    rng = IV_RANGES.get(symbol, {"low": 20, "high": 40})
    norm = max(0, min(100, ((iv - rng["low"]) / (rng["high"] - rng["low"])) * 100))
    if iv < rng["low"]:
        label = "LOW"
    elif iv > rng["high"]:
        label = "HIGH"
    else:
        label = "NORMAL"
    return {"iv": round(iv, 2), "label": label, "percentile": round(norm), "range": rng}


def _nearest_strike_step(price: float) -> float:
    if price < 100:
        return 2.5
    if price < 500:
        return 5
    if price < 3000:
        return 10
    if price < 5000:
        return 25
    return 100


def _now_ist_minutes() -> int:
    n = datetime.now(IST)
    return n.hour * 60 + n.minute


def _pick_weekly_expiry() -> str:
    """Nearest Thursday (or today if Thursday before 15:30 IST).

    Valid only for NIFTY / BANKNIFTY (the only NSE underlyings with
    weekly contracts). For stocks, use _pick_monthly_expiry() — sending
    a stock candidate to weekly produces a `phantom_strike` rejection
    because Samco's option chain has no such contract listed."""
    n = datetime.now(IST)
    is_thu = n.weekday() == 3
    ist_mins = n.hour * 60 + n.minute
    if is_thu and ist_mins < 15 * 60 + 30:
        days_to_thu = 0
    else:
        days_to_thu = (3 - n.weekday() + 7) % 7 or 7
    from datetime import timedelta
    exp = (n + timedelta(days=days_to_thu)).date()
    return exp.isoformat()


def _pick_monthly_expiry() -> str:
    """Last Tuesday of the current month, rolling to next month after
    that Tuesday's 15:30 IST cutoff. NSE stock options are monthly-only
    and (since the 2025 shift) expire on the last *Tuesday*, not Thursday
    — this fallback must match, otherwise it resolves a strike on an
    expiry with no listed contracts and the candidate is dropped at the
    chain-verification step (the real expiry comes from
    ``samco3.expiry_list``; this only fires when that call fails)."""
    from datetime import timedelta
    n = datetime.now(IST)

    def _last_tue_of(year: int, month: int) -> Any:
        # First day of next month, minus one day = last day of `month`.
        if month == 12:
            first_next = n.replace(year=year + 1, month=1, day=1)
        else:
            first_next = n.replace(year=year, month=month + 1, day=1)
        last_day = first_next - timedelta(days=1)
        # weekday(): Mon=0…Tue=1…Sun=6
        days_back = (last_day.weekday() - 1) % 7
        return last_day - timedelta(days=days_back)

    last_tue = _last_tue_of(n.year, n.month)
    ist_mins = n.hour * 60 + n.minute
    expired = (
        n.date() > last_tue.date()
        or (n.date() == last_tue.date() and ist_mins >= 15 * 60 + 30)
    )
    if expired:
        # Roll forward one month.
        if n.month == 12:
            last_tue = _last_tue_of(n.year + 1, 1)
        else:
            last_tue = _last_tue_of(n.year, n.month + 1)
    return last_tue.date().isoformat()


# ── News-driven candidate aggregation ──────────────────────────────────

async def _aggregate_from_news() -> list[dict[str, Any]]:
    # WARM THE UNIVERSE FIRST (2026-08-12). extract_candidates matches text
    # against get_fno_universe_sync(), which NEVER loads from the DB — it
    # serves whatever the last async load left in memory, else a 2-index
    # stub. It is normally warmed by the 09:14 pre-market scan, so a process
    # restarted after 09:14 missed that cron for the WHOLE DAY: the matcher
    # silently shrank to NIFTY/BANKNIFTY and every scored headline stopped
    # producing stock candidates (caught live 12-Aug 09:41: 92 scored items,
    # 0 stock candidates, matcher index size 2 vs 245 rows in the table).
    # get_fno_universe() is a mem-cache hit after the first call, so this
    # costs one DB read per process, not one per sweep.
    try:
        from . import instruments as _instr
        await _instr.get_fno_universe()
    except Exception as e:  # noqa: BLE001 — matcher degrades to indices, as before
        log.warning("universe_warm_failed", err=str(e)[:110])
    feed = await news_mod.get_feed(NEWS_WINDOW_HOURS)
    items = feed.get("items", []) or []

    candidates: dict[str, dict[str, Any]] = {}
    market_net = 0.0
    market_count = 0
    for it in items:
        if isinstance(it.get("score"), (int, float)):
            market_net += float(it["score"])
            market_count += 1
    market_avg = market_net / market_count if market_count else 0.0
    market_strength = min(25, abs(market_net))

    for it in items:
        text = f"{it.get('title', '')} {it.get('summary', '')}"
        extracted = symbol_map.extract_candidates(text, it.get("sentiment") or 0)
        for c in extracted:
            key = f"{c['symbol']}:{c['side']}"
            prev = candidates.get(key) or {
                "symbol": c["symbol"], "sector": c["sector"], "side": c["side"],
                "conviction": 0.0, "drivers": [],
            }
            index_boost = 1.5 if c["symbol"] in ("NIFTY", "BANKNIFTY") else 1.0
            prev["conviction"] += abs(it.get("score") or 0) * c["confidence"] * index_boost
            prev["drivers"].append({
                "title": it.get("title"), "source": it.get("source"),
                "score": it.get("score"), "published": it.get("published"),
            })
            candidates[key] = prev

    # Always evaluate NIFTY/BANKNIFTY when market mood is non-neutral.
    if market_count >= 3:
        side = "CE" if market_avg >= 0 else "PE"
        base_conv = max(8, min(20, market_strength))
        for idx in ("NIFTY", "BANKNIFTY"):
            key = f"{idx}:{side}"
            prev = candidates.get(key) or {
                "symbol": idx, "sector": "INDEX", "side": side,
                "conviction": 0.0, "drivers": [{
                    "title": f"Aggregate market mood: "
                             f"{'bullish' if market_avg >= 0 else 'bearish'} "
                             f"(avg {market_avg:.2f} across {market_count} items)",
                    "source": "Market", "score": market_avg,
                    "published": datetime.now(timezone.utc).isoformat(),
                }],
            }
            prev["conviction"] += base_conv
            candidates[key] = prev

    # Cancel out conflicting CE/PE on same symbol.
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key, cand in candidates.items():
        if cand["symbol"] in seen:
            continue
        other_key = f"{cand['symbol']}:{'PE' if cand['side'] == 'CE' else 'CE'}"
        alt = candidates.get(other_key)
        if alt:
            seen.add(cand["symbol"])
            if cand["conviction"] >= alt["conviction"]:
                resolved.append({**cand, "conviction": cand["conviction"] - alt["conviction"]})
            else:
                resolved.append({**alt, "conviction": alt["conviction"] - cand["conviction"]})
        else:
            resolved.append(cand)

    # NEWS CORROBORATION (2026-09-25) — RECORDED, NOT GATED.
    #
    # How many DISTINCT publications name this stock. One outlet running a
    # headline is a rumour; four independent outlets running it is an event, and
    # that distinction is free here because each driver already carries its
    # `source`.
    #
    # WHY IT IS WORTH MEASURING: the only news tier with any edge is the one
    # where a headline NAMES the traded stock, and it is thin — 364 trades,
    # +₹20,492, ~+₹56/trade at 44% win. Sector-level news is indistinguishable
    # from market noise (39.8% vs 39.9%). So the open question is whether
    # corroboration SELECTS the good ones inside tier A, rather than merely
    # avoiding the bad ones outside it.
    #
    # DELIBERATELY NON-BLOCKING. Until 2026-09-25 only 5 of 12 configured
    # sources actually reached the DB — a redirect bug killed every 3xx feed —
    # so EVERY historical corroboration count is understated and unusable as a
    # baseline. Gating on this now would fit a threshold to broken data. Let it
    # accrue on the repaired 11-source feed first, then compare P&L by
    # `news_sources` before anything is refused on it.
    for c in resolved:
        _srcs = {(d.get("source") or "").strip()
                 for d in (c.get("drivers") or []) if (d.get("source") or "").strip()}
        _srcs.discard("Market")          # the synthetic aggregate-mood driver
        c["newsSourceCount"] = len(_srcs)
        c["newsSources"] = sorted(_srcs)[:8]

    # NEWS AGE (2026-09-30) — RECORDED, NOT GATED. Minutes since the FRESHEST
    # real driver was published.
    #
    # The hypothesis it exists to test is "we are late". The first four days
    # of corroboration data inverted the intuition: sources=0 won 22%,
    # sources=1 won 8%, sources=3-4 won 0%. More coverage, worse outcome —
    # consistent with widely-covered news being priced in before this desk
    # acts. If that holds, the right gate is FRESHNESS, not corroboration, and
    # it cannot be sized without first knowing how old the news was at entry.
    #
    # Freshest driver, not oldest: a stock can carry a stale story and a new
    # one, and the new one is what a bounce would be trading on. The synthetic
    # "Market" mood driver is excluded — it stamps published=now and would
    # make every index candidate read as zero-age news. Persisted on the trade
    # via place_entry's meta; nothing refuses on it (ITB_PAPER_MAX_NEWS_AGE_MIN
    # defaults to off) until there are rows to size a threshold from.
    _now = datetime.now(timezone.utc)
    for c in resolved:
        _ages: list[float] = []
        for d in (c.get("drivers") or []):
            if (d.get("source") or "") == "Market":
                continue
            _p = d.get("published")
            if not _p:
                continue
            try:
                _pt = (_p if isinstance(_p, datetime)
                       else datetime.fromisoformat(str(_p).replace("Z", "+00:00")))
                if _pt.tzinfo is None:
                    _pt = _pt.replace(tzinfo=timezone.utc)
                _ages.append((_now - _pt).total_seconds() / 60.0)
            except (ValueError, TypeError):
                continue                       # an unparseable date is just no evidence
        c["newsAgeMin"] = round(min(_ages), 1) if _ages else None

    resolved.sort(key=lambda c: (1 if c["sector"] == "INDEX" else 0, c["conviction"]),
                  reverse=True)
    return resolved[:30]


# ── Quote/chain context for a candidate ────────────────────────────────

# Index → Samco 3.0 token. Mirrors index_intel._INDICES; kept here to
# avoid a circular import (signals → index_intel → signals via news).
# Missing entries fall through to None and the caller treats the candidate
# as a stock — fine for symbols that aren't on the index list anyway.
_INDEX_TOKEN: dict[str, str] = {
    "NIFTY":      "-21",
    "BANKNIFTY":  "-22",
    "FINNIFTY":   "-29",
    "SENSEX":     "-101",
}


def _snap_to_listed_strike(strike_rows: list[dict[str, Any]],
                            target_ltp: float,
                            side: str) -> dict[str, Any] | None:
    """Pick the chain row whose ``prc`` is closest to ``target_ltp`` AND
    has a populated leg for ``side`` (``ce.sym`` for CE, ``pe.sym`` for
    PE). Returns the full row so the caller can also harvest IV / lot
    / token without a second pass over ``strPr``. ``None`` if no row
    qualifies (chain returned empty or no listed leg for the side)."""
    side_key = "ce" if side == "CE" else "pe"
    best: tuple[float, dict[str, Any]] | None = None
    for row in strike_rows:
        try:
            prc = float(row.get("prc") or 0)
        except (TypeError, ValueError):
            continue
        if prc <= 0:
            continue
        leg = row.get(side_key) or {}
        if not leg.get("sym"):
            continue  # this strike isn't listed for the requested side
        dist = abs(prc - target_ltp)
        if best is None or dist < best[0]:
            best = (dist, row)
    return best[1] if best else None


async def _fetch_context(symbol: str, side: str) -> dict[str, Any] | None:
    """Quote + option-chain context for a signal candidate.

    Strike resolution is **chain-aware** (fixed 2026-05-21): we fetch the
    actual ``samco3.get_option_chain`` and snap to the nearest listed
    strike that has a contract for ``side``. Before this fix the generator
    computed ``atm = round(ltp/step) * step`` from a generic step-size
    table, which mis-rounded for symbols whose chain step doesn't match
    the table (e.g. ASTRAL at ₹1473 → atm 1470, but the chain only lists
    1460/1480 in 20-unit steps). Those phantom strikes used to fire and
    then bounce off the entry-time phantom_strike guard. Now they never
    leave signal generation in the first place.

    Falls back to the legacy step-rounded atm if the chain fetch fails,
    so signal generation degrades gracefully when Samco is unreachable —
    the phantom_strike guard at fire-time still catches mis-resolves."""
    is_index = symbol in _INDEX_TOKEN
    ltp = 0.0
    prev_close = 0.0
    try:
        target = _INDEX_TOKEN[symbol] if is_index else symbol
        q = await samco3.get_quote(target)
        ltp = float(q.get("ltp") or 0)
        prev_close = float(q.get("prevClose") or 0)
    except Exception as e:
        log.debug("samco3_quote_failed", symbol=symbol, err=str(e))
    if ltp <= 0:
        return None

    # ── Strike resolution against the actual chain ─────────────────────
    # Source the expiry from Samco's expiry_list rather than computing
    # locally. NSE has shifted stock options to Tuesday expiries (e.g.
    # ASTRAL: 26MAY / 30JUN / 28JUL — last Tuesdays, not Thursdays);
    # the Thursday-math _pick_monthly_expiry() was producing dates that
    # don't have contracts. The local pickers stay as a fallback if
    # the expiry_list call fails.
    chain_exchange = "BFO" if symbol == "SENSEX" else "NFO"
    inst_kind = "Index Option" if is_index else "Stock Option"
    exp_for_samco: str | None = None
    exp_iso: str | None = None
    try:
        exp_resp = await asyncio.wait_for(
            samco3.expiry_list(symbol, chain_exchange, inst_kind),
            timeout=10.0,
        )
        exp_list = (exp_resp or {}).get("expL") or []
        if exp_list:
            # First entry is the nearest expiry — exactly what we want.
            exp_for_samco = exp_list[0]
            # Convert "26MAY2026" → "2026-05-26" for downstream signal
            # payloads / dte computation.
            try:
                exp_iso = datetime.strptime(exp_for_samco, "%d%b%Y").date().isoformat()
            except ValueError:
                exp_iso = exp_for_samco
    except Exception as e:
        log.info("expiry_list_failed", symbol=symbol, err=str(e))

    if not exp_for_samco:
        # Fallback: Thursday math. May produce a non-existent expiry on
        # symbols where NSE moved to Tuesday — but it's the best we can
        # do without the upstream list.
        exp_iso = _pick_weekly_expiry() if is_index else _pick_monthly_expiry()
        try:
            exp_for_samco = datetime.fromisoformat(exp_iso).strftime("%d%b%Y").upper()
        except ValueError:
            exp_for_samco = exp_iso

    step = (100 if symbol == "BANKNIFTY" else 50) if is_index else _nearest_strike_step(ltp)
    legacy_atm = round(ltp / step) * step
    atm = legacy_atm  # fallback if chain fetch fails

    chain_iv: float | None = None
    chain_lot: int | None = None
    chain_pcr: float | None = None
    snapped = False
    try:
        # 10-second cap per call. Generous enough to match the fire-time
        # phantom_strike guard's lookup (which also fetches the chain
        # with no client-side timeout, just whatever httpx's default is).
        # Parallelism across candidates lives in generate_signals via
        # asyncio.gather, so wall time is bounded by max(per-call), not
        # sum — N candidates × 10s is still ~10s.
        res = await asyncio.wait_for(
            samco3.get_option_chain(symbol, exp_for_samco, chain_exchange),
            timeout=10.0,
        )
        strike_rows = (res or {}).get("strPr") or []
        snap_row = _snap_to_listed_strike(strike_rows, ltp, side)
        if snap_row is None:
            # Diagnostic — chain came back but no row had a listed leg
            # for `side`. Logs the few nearest strikes + which legs they
            # have so we can see what's actually in the response.
            sample = []
            for row in strike_rows[:6]:
                ce_sym = (row.get("ce") or {}).get("sym")
                pe_sym = (row.get("pe") or {}).get("sym")
                sample.append({
                    "prc": row.get("prc"),
                    "ce": ce_sym or "—",
                    "pe": pe_sym or "—",
                })
            log.info("snap_no_match",
                     symbol=symbol, side=side, ltp=ltp,
                     legacy_atm=legacy_atm, rows=len(strike_rows),
                     sample=sample)
        if snap_row is not None:
            atm = float(snap_row.get("prc") or atm)
            snapped = True
            leg = snap_row.get("ce" if side == "CE" else "pe") or {}
            try:
                iv_str = leg.get("iv")
                chain_iv = float(iv_str) if iv_str not in (None, "") else None
            except (TypeError, ValueError):
                chain_iv = None
            try:
                lot_str = leg.get("lTQ")
                chain_lot = int(float(lot_str)) if lot_str not in (None, "") else None
            except (TypeError, ValueError):
                chain_lot = None
            pcr_val = (res or {}).get("pcr")
            try:
                chain_pcr = round(float(pcr_val), 3) if pcr_val not in (None, "") else None
            except (TypeError, ValueError):
                chain_pcr = None
    except Exception as e:
        # Promoted to INFO temporarily — so we can spot timeouts that
        # cause silent fall-back to the step-rounded atm (which then
        # blows the phantom_strike guard at fire time).
        log.info("chain_snap_failed", symbol=symbol, side=side, err=str(e))

    if not snapped:
        # 2026-05-21 hardening: refuse to emit a signal whose strike
        # we couldn't verify against Samco's actual chain. The previous
        # fallback (step-rounded `legacy_atm`) was exactly how phantom
        # contracts like SRF 2610 CE got into auto-fire — the step
        # math produced a strike that does not exist on the chain. We
        # now drop the candidate entirely; the entry-time phantom_strike
        # guard would reject it later anyway, but skipping here saves
        # the scoring/checklist work and avoids confusing the operator
        # with a UI signal that can never fire.
        log.info("signal_dropped_unverifiable_strike",
                 symbol=symbol, side=side, ltp=ltp,
                 legacy_atm=legacy_atm, expiry=exp_iso)
        return None

    # Integer atm where the chain naturally lists integer strikes (every
    # NSE stock + index does) — saves the optionSymbol formatter from
    # baking trailing zeros into "ASTRALMAY261480.0PE".
    if atm == int(atm):
        atm = int(atm)

    return {
        "ltp": ltp, "prevClose": prev_close, "atm": atm,
        "stepSize": step, "isIndex": is_index,
        "iv": chain_iv, "lotSize": chain_lot, "pcr": chain_pcr,
        "expiry": exp_iso, "atmSnapped": snapped,
    }


# ── Reality check ──────────────────────────────────────────────────────

# PCR staleness bars (2026-07-30). PCR = put OI / call OI, so it FALLS as call
# open interest builds — which is exactly what a rally does. A flat 0.7 floor
# therefore marked CE signals "fighting positioning" precisely when the market
# was going up: on 2026-07-30, 762 of ~1,039 stale skips (73%) were this one
# rule, and the stock book barely traded all day.
#
# The bar is now regime-aware. In a confirmed uptrend a low PCR AGREES with the
# trend rather than contradicting it, so CE gets the relaxed floor; the strict
# floor still applies in range/mixed/volatile tape where low PCR really is a
# bearish tell. Mirrored for PE in a downtrend.
# How far an index must have already run before a same-direction option entry is
# flagged (2026-08-03). Advisory only today — flip ITB_INDEX_MOVED_BLOCK=1 to make
# it stale (blocking) once the shadow data says it is worth it.
INDEX_MOVED_PCT = float(os.getenv("ITB_INDEX_MOVED_PCT", "0.5"))
INDEX_MOVED_BLOCK = os.getenv("ITB_INDEX_MOVED_BLOCK", "0") == "1"

# The two index TREND generators (index-intel here, index-trend in
# trend_signals.py) — OFF by default since 2026-08-31; see the note at the
# Index Intelligence block below for the evidence and the operator directive.
INDEX_TREND_GENERATORS_ON = os.getenv("ITB_INDEX_TREND_GENERATORS", "0") == "1"

PCR_CE_FLOOR = float(os.getenv("ITB_PCR_CE_FLOOR", "0.7"))
PCR_PE_CEIL = float(os.getenv("ITB_PCR_PE_CEIL", "1.5"))
PCR_CE_FLOOR_TREND = float(os.getenv("ITB_PCR_CE_FLOOR_TREND", "0.45"))
PCR_PE_CEIL_TREND = float(os.getenv("ITB_PCR_PE_CEIL_TREND", "2.0"))

# Absolute intraday move beyond which the "move likely played out" guard stands
# down — see the SHOCK EXEMPTION note in _reality_check. 0 disables it and
# restores the original unbounded behaviour. Default 0 so the code is unchanged
# for anyone who does not set it.
STALE_SHOCK_PCT = float(os.getenv("ITB_STALE_SHOCK_PCT", "0") or 0)


def _pcr_bars(regime: str | None) -> tuple[float, float]:
    """(CE floor, PE ceiling) for this regime — relaxed with the trend."""
    r = (regime or "").upper()
    ce = PCR_CE_FLOOR_TREND if r == "TRENDING_UP" else PCR_CE_FLOOR
    pe = PCR_PE_CEIL_TREND if r == "TRENDING_DOWN" else PCR_PE_CEIL
    return ce, pe


def _reality_check(*, signal: dict[str, Any], ctx: dict[str, Any],
                   source: str = "news",
                   regime: str | None = None) -> dict[str, Any]:
    reasons: list[str] = []
    # Advisory (non-blocking) observations — recorded so their real effect can be
    # measured before anything is gated on them. See INDEX_MOVED_PCT below.
    advisory: list[str] = []
    if ctx.get("prevClose") and ctx.get("ltp"):
        move_pct = ((ctx["ltp"] - ctx["prevClose"]) / ctx["prevClose"]) * 100
        _is_index = source == "index-intel"
        if not _is_index:
            # SHOCK EXEMPTION (2026-09-25). The rule below is a chase guard for a
            # mean-reversion book: "it already moved, don't buy the tail of it".
            # At 0.8% that is a sensible guard against noise-chasing — but it has
            # no upper bound, so it refuses a REGIME EVENT just as firmly as a
            # 1% drift, and on a regime day a large move is CONFIRMATION, not
            # exhaustion.
            #
            # What that cost on 2026-09-24: IRDAI published draft commission
            # rules, PB Fintech began collapsing, and the first POLICYBZR PE
            # candidate arrived with the stock at -15.00%. This gate refused it
            # as "PE move likely played out" and kept refusing every 5 minutes
            # while the stock fell to -33.4% — 3,735 decisions, the winning
            # trade of the week, declined all day.
            #
            # Beyond STALE_SHOCK_PCT the guard therefore stands down. It is
            # ADVISORY there instead of blocking, so the observation is still
            # recorded and can be measured.
            #
            # PROVISIONAL — the threshold is a judgement, not a measurement. This
            # gate has NO history to fit: `stale` was the only gate that never
            # reached the shadow recorder (fixed the same day in
            # auto_trader._tag_gate), so its counterfactuals start accruing now.
            # 6% is chosen as "far outside a normal session for an F&O name, and
            # a third of the way to what POLICYBZR actually did". Re-derive from
            # `shadow_trades` where gate='stale_move_played_out' once a few weeks
            # of rows exist, and move it on evidence. 0 disables the exemption
            # and restores the unbounded behaviour exactly.
            _shock = STALE_SHOCK_PCT > 0 and abs(move_pct) >= STALE_SHOCK_PCT
            if signal["side"] == "PE" and move_pct < -0.8:
                _msg = f"{signal['symbol']} already down {abs(move_pct):.2f}% today — PE move likely played out"
                (advisory if _shock else reasons).append(
                    _msg + (f" [SHOCK >= {STALE_SHOCK_PCT:.1f}% — not blocking]" if _shock else ""))
            elif signal["side"] == "CE" and move_pct > 0.8:
                _msg = f"{signal['symbol']} already up {move_pct:.2f}% today — CE move likely played out"
                (advisory if _shock else reasons).append(
                    _msg + (f" [SHOCK >= {STALE_SHOCK_PCT:.1f}% — not blocking]" if _shock else ""))
        else:
            # INDEX: the move-played-out rule has never applied here — index
            # signals pass source="index-intel" and skipped the whole block. So a
            # stock up 2.2% was marked stale while NIFTY up 1.0% was not, and the
            # engine kept issuing index CE into an already-extended tape (user
            # 2026-08-03: "8 out of 10 times the market gets stable and our
            # premium decays").
            #
            # SHADOW FIRST, deliberately. Only 9 index-CE trades carry the
            # index-move snapshot and that bucket is marginally POSITIVE, so the
            # trade log cannot justify blocking yet. Record the observation on
            # every affected signal; once outcomes accumulate we can compare
            # flagged vs unflagged and gate on evidence instead of intuition.
            if signal["side"] == "CE" and move_pct > INDEX_MOVED_PCT:
                advisory.append(f"{signal['symbol']} already up {move_pct:.2f}% today "
                                f"— CE into an extended index (advisory, not blocking)")
            elif signal["side"] == "PE" and move_pct < -INDEX_MOVED_PCT:
                advisory.append(f"{signal['symbol']} already down {abs(move_pct):.2f}% today "
                                f"— PE into an extended index (advisory, not blocking)")
    if ctx.get("maxPain") and ctx.get("ltp"):
        pin_pct = abs(ctx["maxPain"] - ctx["ltp"]) / ctx["ltp"] * 100
        if pin_pct < 0.5:
            reasons.append(f"Spot pinned near max pain ₹{ctx['maxPain']:.0f} ({pin_pct:.2f}% away) — options will decay")
    if ctx.get("pcr"):
        _ce_floor, _pe_ceil = _pcr_bars(regime)
        if signal["side"] == "CE" and ctx["pcr"] < _ce_floor:
            reasons.append(f"PCR {ctx['pcr']:.2f} very bearish — CE fighting "
                           f"positioning (floor {_ce_floor:.2f})")
        elif signal["side"] == "PE" and ctx["pcr"] > _pe_ceil:
            reasons.append(f"PCR {ctx['pcr']:.2f} very bullish — PE fighting "
                           f"positioning (ceiling {_pe_ceil:.2f})")
    return {"stale": bool(reasons), "reasons": reasons, "advisory": advisory}


# ── Score (0..100) ─────────────────────────────────────────────────────

def _score_signal(*, conviction: float, context: dict[str, Any],
                  checklist: dict[str, Any], time_of_day: int | None,
                  dte: int | None) -> int:
    # DESATURATED (plan step 5, 2026-08-11). This scorer pinned at 95: the
    # conviction term saturated at raw 25 — exactly the FLOOR the bounce
    # detector emits (`max(25, strength*2.5)`), so every bounce banked the full
    # component — and a flat `10 * 0.8` handed 8 points to everyone for
    # existing. 21 trades since 03-Aug sat at exactly 95; identical scores
    # cannot be ranked, sized by confidence, or top-N'd, which blocked every
    # selectivity idea downstream. Entry bars are 45-75, so the fix spreads the
    # TOP of the scale (where ranking happens) and leaves the mid-scale flow
    # largely intact.
    s = 0.0
    mech = [g for g in checklist["gates"] if g["id"] >= 6]
    gate_pass = sum(1 for g in mech if g["pass"]) / max(1, len(mech))
    s += 35 * gate_pass

    # Full credit now needs raw 60 (news accumulations and strong bounces get
    # there; the bounce floor of 25 lands ~0.39). Weight 30→38 absorbs the
    # retired flat-8 so the ceiling still reads 95-ish for real confluence.
    norm_conv = min(1, max(0, (conviction - 3) / 57))
    s += 38 * norm_conv

    # PCR graded by distance from neutral (1.0), full credit at ±0.5 — a 1.45
    # reading now outranks a 1.21 instead of tying it. Absent PCR stays worth
    # half, as before.
    pcr = context.get("pcr")
    s += 15 * (min(1.0, abs(pcr - 1.0) / 0.5) if pcr is not None else 0.5)

    if time_of_day is not None:
        if 570 <= time_of_day <= 780:
            s += 5
        elif 555 <= time_of_day <= 900:
            s += 2.5

    if dte is not None:
        if 5 <= dte <= 14:
            s += 5
        elif 3 <= dte <= 21:
            s += 2.5

    return round(min(95, max(0, s)))


# ── Public: generate signals ───────────────────────────────────────────

async def generate_signals(uid: str, *, tier: str = "tier1") -> dict[str, Any]:
    """Generate the signal cache for ``uid``.

    ``tier`` controls which slice of the F&O universe the bounce detector
    sweeps. Added 2026-06-01 to spread load across the morning */5 crons:
      - ``"tier1"`` — top-50 liquid names (the 5-min cron, default)
      - ``"tier2"`` — the remaining ~164 names (a slower 15-min cron)
      - ``"all"``   — full universe (kept for ad-hoc / dashboard refresh)
    News aggregation and dedup run on every tier — only the bounce sweep
    is tier-scoped, because that's the leg that dominates Samco call
    volume during the 09:15-11:00 spike.
    """
    t0 = datetime.now(timezone.utc)
    h = await halts.all_halts(uid)

    news_candidates = await _aggregate_from_news()
    bounces: list[dict[str, Any]] = []
    try:
        if tier == "tier1":
            from .fno_universe_seed import tier_1_symbols
            bounces = await bounce_detector.scan_bounces({"symbols": tier_1_symbols()})
        elif tier == "tier2":
            from .fno_universe_seed import tier_2_symbols
            bounces = await bounce_detector.scan_bounces({"symbols": tier_2_symbols()})
        else:
            bounces = await bounce_detector.scan_bounces({})
    except Exception as e:
        log.warning("bounce_detector_failed", tier=tier, err=str(e))

    # Merge news + bounce candidates, then dedup by (symbol, side) keeping
    # the higher-conviction entry. Without this, a stock that shows up on
    # both signal sources (BIOCON in news AND bounces) was producing two
    # signals with identical id `{symbol}_{side}_{strike}_{expiry}` —
    # caused a React duplicate-key warning AND led the auto-trader to
    # consider the same setup twice, defeating the held_option_syms dedup.
    # Permanent fix per user directive 2026-05-21.
    raw_candidates = [c for c in news_candidates if c.get("sector") != "INDEX"] + bounces
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for c in raw_candidates:
        key = (c.get("symbol") or "", c.get("side") or "")
        existing = dedup.get(key)
        if existing is None or (c.get("conviction") or 0) > (existing.get("conviction") or 0):
            dedup[key] = c
    candidates = list(dedup.values())
    candidates.sort(key=lambda c: c.get("conviction", 0), reverse=True)

    # Early REGIME filter (plan step 6, 2026-08-11 — was the 0.3% NIFTY trend
    # filter of 2026-06-25): drop counter-trend STOCK candidates before the
    # expensive per-candidate chain fetch, but only when the market is
    # CONFIRMED trending. The old 0.3% day-change rule killed every stock
    # bounce on any mildly red day — a trend rule cancelling a mean-reversion
    # strategy. Mirrors entry._check_dont_fight_index (same regime test, so
    # what this pre-filter drops is exactly what the entry gate would refuse);
    # indices are exempt (index_intel handles them). ITB_RELAX_FIGHTS_INDEX=1
    # bypasses both.
    import os as _os
    if _os.getenv("ITB_RELAX_FIGHTS_INDEX") != "1" and candidates:
        _reg = ""
        try:
            from . import regime as _regime_mod
            _rc = await _regime_mod.classify()
            _reg = (_rc.get("regime") or "").upper()
        except Exception as e:  # noqa: BLE001 — no regime read → no veto
            log.info("regime_read_failed_for_trend_filter", err=str(e)[:110])
        if _reg in ("TRENDING_UP", "TRENDING_DOWN"):
            _veto_side = "PE" if _reg == "TRENDING_UP" else "CE"
            _n0 = len(candidates)
            candidates = [
                c for c in candidates
                if (c.get("symbol") or "") in _INDEX_TOKEN
                or c.get("side") != _veto_side
            ]
            if len(candidates) < _n0:
                log.info("regime_filter_dropped", regime=_reg,
                         trend_pct=_rc.get("trend_pct"),
                         dropped=_n0 - len(candidates), kept=len(candidates))

    # PIVOT EXTENSION GATE (2026-08-05). One choke point for EVERY index
    # candidate, whichever generator produced it.
    #
    # Measured on this book's own record: of the index option entries that could
    # be classified against pivot levels, the ten made beyond R1 (calls) or below
    # S1 (puts) lost money TEN TIMES OUT OF TEN — combined -Rs 12,293, not one
    # winner among them. The four non-extended entries contained the only winner.
    # Back-tested on the same trades, this gate refuses exactly those ten and
    # allows all four, so it costs no historical profit whatsoever.
    #
    # This is the mechanical expression of the house mandate: trade BOUNCES, not
    # moves that have already run. It fails OPEN — if the daily history is
    # unreachable the trade is allowed, because a data outage silently becoming a
    # trading halt is a failure mode this system has already paid for once.
    # Bound UNCONDITIONALLY (2026-08-06). These three were only assigned inside
    # `if candidates:` below, but the index journal further down needs them — and
    # index signals fire perfectly well on a day when the stock/news scan returns
    # nothing. Left as-is, the first such day would raise NameError inside the
    # journal, which its own try/except would swallow, and the report would go
    # quietly empty again for a reason nobody could see. Defaults are the same
    # values the block below starts from, so behaviour is unchanged when it runs.
    from . import pivots as _piv
    _news_items: list = []
    _desk: dict = {}

    if candidates:
        try:
            # NEWS CONTEXT for index signals (2026-08-05). The product thesis is
            # news-driven, but the INDEX path used none: every index signal came
            # from one number and the day's report showed newsLed=0. Fetch the
            # feed ONCE for the whole batch and attach the bearing per candidate.
            try:
                from . import index_news as _inews
                if _inews.ENABLED:
                    _nf = await news_mod.get_feed(NEWS_WINDOW_HOURS)
                    _news_items = _nf.get("items") or []
            except Exception as e:  # noqa: BLE001 — news outage must not stop signals
                log.warning("index_news_feed_failed", err=str(e)[:110])

            # Desk read + event blackout, resolved once and stamped on every
            # journal row so tomorrow's record explains each signal end to end
            # rather than requiring three tables to be joined by hand.
            _desk = {}
            try:
                from . import news_analyst as _na2
                _desk = (await _na2.brief(_news_items)) or {}
            except Exception:  # noqa: BLE001
                _desk = {}
            _ev_held, _ev_why = False, None
            try:
                from . import event_calendar as _ec2
                _ev_held, _ev_why = _ec2.blackout("FNO")
            except Exception:  # noqa: BLE001
                pass
            _kept = []
            for _c in candidates:
                _sym = (_c.get("symbol") or "").upper()
                if _sym not in _piv.INDEX_TOKENS:
                    _kept.append(_c)
                    continue
                _spot = float(_c.get("underlyingLtp") or _c.get("spot") or 0)
                _ok, _why = _piv.check(_sym, _c.get("side") or "", _spot)
                # JOURNAL every index signal the moment it arrives, fired or
                # refused (2026-08-05). A blocked signal used to vanish without
                # trace, which made the gates unprovable: you cannot show that a
                # filter earns its keep unless its refusals are recorded next to
                # its passes.
                from . import index_journal as _ij

                # Attach the news bearing before the pivot verdict is applied, so
                # the evidence is recorded whichever way the signal goes.
                _nctx = {"bearing": "none", "net": 0.0, "drivers": []}
                try:
                    from . import index_news as _inews
                    _nctx = _inews.context(_sym, _c.get("side") or "", _news_items)
                    if _nctx["drivers"]:
                        _c.setdefault("drivers", []).extend(_nctx["drivers"])
                    _c["newsBearing"] = _nctx["bearing"]
                    _blk, _nwhy = _inews.should_block(_nctx)
                    if _nwhy:
                        # Logged even when not enforcing — this is how the
                        # evidence for enabling the block later is gathered.
                        log.warning("index_news_contradiction", symbol=_sym,
                                    side=_c.get("side"), net=_nctx["net"],
                                    enforced=_blk, reason=_nwhy[:160])
                    if _blk:
                        _ok, _why = False, _nwhy
                except Exception as e:  # noqa: BLE001
                    log.warning("index_news_context_failed", symbol=_sym,
                                err=str(e)[:110])

                if _ok:
                    _d = _piv.describe(_sym, _spot)
                    if _d:
                        _c.setdefault("drivers", []).append(
                            {"title": _d, "source": "Pivot levels", "score": 0})
                    _kept.append(_c)
                    await _ij.record(
                        symbol=_sym, side=_c.get("side") or "", outcome="EMITTED",
                        generator=_c.get("generator"),
                        conviction=_c.get("convictionPct") or _c.get("conviction"),
                        option_symbol=_c.get("optionSymbol"), spot=_spot,
                        chg_pct=_c.get("changePct"),
                        strike=_c.get("strike"), expiry=_c.get("expiryISO"),
                        news_bearing=_nctx.get("bearing"), news_net=_nctx.get("net"),
                        news_items=_nctx.get("items"),
                        event_blackout=_ev_held, event_reason=_ev_why,
                        desk_bias=_desk.get("bias"), desk_summary=_desk.get("summary"),
                        thesis=(_c.get("thesis") or (_d or None)),
                        drivers=_c.get("drivers"))
                else:
                    log.info("pivot_gate_blocked", symbol=_sym,
                             side=_c.get("side"), spot=_spot, reason=_why)
                    await _ij.record(
                        symbol=_sym, side=_c.get("side") or "", outcome="BLOCKED",
                        generator=_c.get("generator"),
                        conviction=_c.get("convictionPct") or _c.get("conviction"),
                        option_symbol=_c.get("optionSymbol"), spot=_spot,
                        chg_pct=_c.get("changePct"), block_reason=_why,
                        strike=_c.get("strike"), expiry=_c.get("expiryISO"),
                        news_bearing=_nctx.get("bearing"), news_net=_nctx.get("net"),
                        news_items=_nctx.get("items"),
                        event_blackout=_ev_held, event_reason=_ev_why,
                        desk_bias=_desk.get("bias"), desk_summary=_desk.get("summary"),
                        thesis=_c.get("thesis"), drivers=_c.get("drivers"))
            if len(_kept) < len(candidates):
                log.warning("pivot_gate_dropped", dropped=len(candidates) - len(_kept),
                            kept=len(_kept))
            candidates = _kept
        except Exception as e:  # noqa: BLE001 — never block signal generation
            log.warning("pivot_gate_failed", err=str(e)[:120])

    # Two different expiries — NIFTY/BANKNIFTY trade weekly contracts,
    # stocks only have monthlies. Sending stocks to weekly produces
    # phantom_strike rejections.
    expiry_iso = _pick_weekly_expiry()           # indices (FALLBACK only — see below)
    stock_expiry_iso = _pick_monthly_expiry()    # stocks

    # Per-index REAL expiry, from Samco (2026-07-16). Every index has its own
    # calendar and Thursday math fits NONE of the NSE ones any more: NIFTY moved
    # to TUESDAY weeklies, BANKNIFTY/FINNIFTY have no weekly at all (monthly, last
    # Tuesday), while BSE SENSEX still expires Thursday. On 2026-07-16 (a Thursday)
    # the shared `expiry_iso` invented NIFTY/FINNIFTY/BANKNIFTY 16JUL contracts
    # that do not exist — every order built on them was doomed before it was sent.
    _idx_exp_cache: dict[str, str] = {}

    async def _index_expiry_iso(sym: str) -> str:
        if sym in _idx_exp_cache:
            return _idx_exp_cache[sym]
        iso: str | None = None
        try:
            _r = await asyncio.wait_for(
                samco3.expiry_list(sym, "BFO" if sym == "SENSEX" else "NFO",
                                   "Index Option"), timeout=10.0)
            _l = (_r or {}).get("expL") or []
            if _l:
                try:                    # "21JUL2026" → "2026-07-21"
                    iso = datetime.strptime(_l[0], "%d%b%Y").date().isoformat()
                except ValueError:
                    iso = None
        except Exception as e:  # noqa: BLE001 — fall back, never break the sweep
            log.info("index_expiry_list_failed", symbol=sym, err=str(e)[:90])
        if not iso:
            log.warning("index_expiry_fallback", symbol=sym, using=expiry_iso,
                        msg="expiry_list unavailable — Thursday math may be phantom")
            iso = expiry_iso
        _idx_exp_cache[sym] = iso
        return iso
    time_of_day = _now_ist_minutes()
    # Current regime, read ONCE per generation and handed to every reality
    # check — the PCR staleness bars relax with a confirmed trend (2026-07-30).
    # Best-effort: an unavailable regime falls back to the strict bars, i.e. the
    # behaviour that existed before this was added.
    _regime_now: str | None = None
    try:
        from . import regime as _regime_mod
        _regime_now = (await _regime_mod.classify()).get("regime")
    except Exception as e:  # noqa: BLE001 — never fail signal generation on this
        log.info("regime_read_failed_for_pcr_bars", err=str(e)[:110])
    signals: list[dict[str, Any]] = []

    # ── Index signals via Index Intelligence ───────────────────────────
    #
    # KILLED BY DEFAULT (2026-08-31, operator decision after the 14-day clean
    # read). index-intel is trend-following under a mean-reversion mandate
    # (bias = "bull" if change > 0 → buy CE INTO the move), and the book priced
    # the contradiction: R:R 0.73 needs a 57.7% win rate, it delivered 39.4% —
    # edge −18.3 points, −Rs 147,146 over 14 days. Together with index-trend
    # that is 75% of the paper book's loss on 23% of its volume. This is the
    # third documented instance of trend logic fighting the bounce thesis
    # (operator directive 2026-08-05: "our strategy is to detect the market
    # bounce and not on the trend .. make sure we follow everywhere").
    #
    # This gate stops NEW signal emission only. Open positions keep being
    # managed and exited by the monitor, which iterates the open book regardless
    # of generator. Live exposure at kill time was ~flat (2 trades, −Rs 1,467
    # in 14d) — the loss is a paper-book phenomenon, but emission feeds both
    # books, so both stop. The mean-reversion replacement (index_bounce.py,
    # generator "index-bounce") exists and is NOT yet wired — wiring it
    # shadow-first is the follow-up decision, not part of this kill.
    #
    # Set ITB_INDEX_TREND_GENERATORS=1 to resurrect (both this block and
    # trend_signals.refresh_trend_signals_for — one flag, two generators).
    intel: dict[str, Any] = {}
    if INDEX_TREND_GENERATORS_ON:
        try:
            intel = await index_intel.compute_index_intel()
        except Exception as e:
            log.warning("index_intel_failed", err=str(e))
    else:
        log.debug("index_intel_generator_killed",
                  reason="edge -18.3 pts over 14d; ITB_INDEX_TREND_GENERATORS=1 to re-enable")
    for idx in (intel.get("indices") or []):
        if not idx.get("side") or idx.get("timing") == "wait":
            continue
        try:
            _idx_exp = await _index_expiry_iso(idx["symbol"])   # REAL expiry, per index
            exp_dt = datetime.fromisoformat(_idx_exp)
            mon = exp_dt.strftime("%b").upper()
            year = exp_dt.strftime("%y")
            day = exp_dt.strftime("%d")
            option_symbol = f"{idx['symbol']}{day}{mon}{year}{idx['bestStrike']}{idx['side']}"
            candidate = {
                "symbol": idx["symbol"], "side": idx["side"],
                "optionSymbol": option_symbol, "strike": idx["bestStrike"],
                "expiryISO": _idx_exp, "lotSize": idx["lotSize"],
                "premium": idx.get("estPremium"),
            }
            # Only assert what we actually measured (2026-08-04). This block
            # used to hardcode setupMatch/trend1h/srLevel to True, so the
            # checklist reported "1H trend bias confirmed" with a reason string
            # implying analysis had happened. Nothing in this system fetches an
            # hourly bar — the only resolution ever requested is 1MIN — so that
            # gate confirmed nothing and merely dressed up an assertion as a
            # measurement in a customer- and management-facing checklist.
            # Leaving these keys unset makes gates.py mark them "judgment not
            # supplied — advisory pass", which is the truth. Behaviour is
            # unchanged (both paths pass); the reporting is now honest.
            judgment = {
                "pattern15m": idx.get("timing") == "good",
                "trigger5m": idx.get("timing") == "good",
                "correlated": False, "negativeNews": False,
            }
            # Checklist gate 2, now measured (2026-08-04). `trend1h` is set ONLY
            # when index_intel.trend_1h() actually resolved hourly bars; if the
            # chart feed came back short we leave the key absent so gates.py
            # reports "judgment not supplied — advisory pass" rather than
            # asserting a confirmation nothing backs. Gate passes when the
            # hourly trend agrees with the side we're about to take — a flat
            # hourly tape is not agreement, so it fails the gate.
            _t1h = idx.get("trend1h")
            if _t1h:
                _want = "bull" if idx.get("side") == "CE" else "bear"
                judgment["trend1h"] = _t1h.get("bias") == _want
                judgment["trend1hReason"] = (
                    f"1H {_t1h.get('bias')} {_t1h.get('movePct'):+.2f}% over "
                    f"{_t1h.get('window')} bars vs {idx.get('side')} "
                    f"({_t1h.get('bars')} hourly bars available)"
                )
            ctx = {"pcr": idx.get("pcr"), "iv": idx.get("iv"), "vix": None, "delta": None}
            checklist = await run_checklist(uid, candidate, judgment, ctx)
            dte_days = (exp_dt.date() - datetime.now(timezone.utc).date()).days
            reality = _reality_check(
                regime=_regime_now,
                signal={"symbol": idx["symbol"], "side": idx["side"]},
                ctx={"ltp": idx.get("spot"),
                     "prevClose": idx.get("spot", 0) - (idx.get("change") or 0),
                     "pcr": idx.get("pcr")}, source="index-intel",
            )
            conv_pct = min(45, idx.get("confidence") or 0) if reality["stale"] else (idx.get("confidence") or 0)

            drivers = []
            for r in (idx.get("reasons") or [])[:3]:
                drivers.append({
                    "title": r.get("text"), "source": "Index Intelligence",
                    "score": 5 if r.get("tone") == "good" else (-5 if r.get("tone") == "bad" else 0),
                    "published": datetime.now(timezone.utc).isoformat(),
                })

            est_premium = float(idx.get("estPremium") or 0)
            signals.append({
                "id": f"{idx['symbol']}_{idx['side']}_{idx['bestStrike']}_{_idx_exp}",
                # Generator tag (2026-08-03) — carried onto the position and the
                # closed trade so P&L can be attributed PER GENERATOR. Everything
                # here pools into one strategy_id, which is why a losing component
                # can hide inside a winning strategy (and did). Tagged explicitly
                # rather than inferred: drivers[0].source is the NEWS OUTLET name
                # on news-driven signals, not the generator.
                "generator": "index-intel",
                "symbol": idx["symbol"], "side": idx["side"], "sector": "INDEX",
                "strike": idx["bestStrike"], "optionSymbol": option_symbol,
                "expiryISO": _idx_exp, "dte": dte_days,
                "underlyingLtp": idx.get("spot"),
                "estPremium": round(est_premium, 2),
                "lotSize": idx["lotSize"],
                "entry": round(est_premium, 2),
                "sl": round(est_premium * (1 - SL_PCT), 2),
                "target": round(est_premium * (1 + TARGET_PCT), 2),
                "tradeCost": round(est_premium * idx["lotSize"], 2),
                "conviction": round(idx.get("score") or 0, 2),
                "convictionPct": conv_pct, "success": conv_pct,
                "stale": reality["stale"], "staleReasons": reality["reasons"],
                "advisoryReasons": reality.get("advisory") or [],
                "pcr": idx.get("pcr"), "iv": idx.get("iv"),
                "ivRank": _classify_iv(idx["symbol"], idx.get("iv")),
                "drivers": drivers[:3],
                "gates": checklist["gates"],
                "gatesPassed": sum(1 for g in checklist["gates"] if g["pass"]),
                "gatesFailed": [{"id": g["id"], "name": g["name"], "reason": g["reason"]}
                                for g in checklist["failed"][:5]],
                "halts": h.get("reasons", []) if h["blocked"] else [],
                "source": "index-intel",
                "createdAt": datetime.now(timezone.utc).isoformat(),
            })

            # ── JOURNAL the index signal (moved here 2026-08-06) ──────────
            # The journal call was originally placed in the candidate loop
            # further up, which CANNOT contain index signals: `raw_candidates`
            # is built as
            #     [c for c in news_candidates if c.get("sector") != "INDEX"]
            # so index rows are filtered out by construction, and index signals
            # are not created until here — hundreds of lines later. The result
            # was a 42-column table that recorded ZERO rows while index signals
            # fired normally, i.e. exactly the report that was asked for was
            # silently empty. Journal where the signal actually exists.
            try:
                from . import index_journal as _ij2
                _jsym = idx["symbol"]
                _jspot = float(idx.get("spot") or 0)
                try:
                    _jok, _jwhy = _piv.check(_jsym, idx["side"], _jspot)
                except Exception:  # noqa: BLE001
                    _jok, _jwhy = True, None
                _jblk, _jbreason = False, None
                try:
                    from . import event_calendar as _jec
                    _jblk, _jbreason = _jec.blackout("FNO")
                except Exception:  # noqa: BLE001
                    pass
                _jnctx = {"bearing": None, "net": None, "items": []}
                try:
                    from . import index_news as _jinews
                    _jnctx = _jinews.context(_jsym, idx["side"], _news_items)
                except Exception:  # noqa: BLE001
                    pass
                _jout = "FIRED" if (_jok and not _jblk) else "BLOCKED"
                await _ij2.record(
                    symbol=_jsym, side=idx["side"], outcome=_jout,
                    generator="index-intel", conviction=conv_pct,
                    option_symbol=option_symbol, spot=_jspot,
                    chg_pct=float(idx.get("changePct") or 0) or None,
                    block_reason=(_jbreason if _jblk else (None if _jok else _jwhy)),
                    thesis=(drivers[0].get("title") if drivers else None),
                    strike=idx.get("bestStrike"), expiry=_idx_exp,
                    news_bearing=_jnctx.get("bearing"), news_net=_jnctx.get("net"),
                    news_items=_jnctx.get("items"),
                    event_blackout=_jblk, event_reason=_jbreason,
                    desk_bias=(_desk or {}).get("bias"),
                    desk_summary=(_desk or {}).get("summary"),
                    drivers=drivers[:3])
            except Exception as _je:  # noqa: BLE001 — journalling never blocks a signal
                log.warning("index_journal_failed", symbol=idx.get("symbol"),
                            err=str(_je)[:140])
        except Exception as e:
            log.warning("index_signal_skipped", symbol=idx.get("symbol"), err=str(e))

    # ── Stock signals via news-driven aggregation ─────────────────────
    # Fetch every candidate's quote+chain context — each is several
    # network calls to Samco (quote + expiry list + option chain).
    # Batched at config.trading.scan_batch_size (default 100) so peak
    # concurrent calls is bounded and Samco's gateway doesn't 429.
    # Exceptions from any one task are returned in-band so a single
    # bad symbol doesn't nuke the wave or its successors.
    from app.utils.batching import batched_gather
    cand_slice = candidates[:MAX_SIGNALS]
    ctx_results = await batched_gather(
        cand_slice, lambda c: _fetch_context(c["symbol"], c["side"]),
    )
    for cand, ctx_or_err in zip(cand_slice, ctx_results):
        try:
            if isinstance(ctx_or_err, BaseException):
                log.debug("context_fetch_failed", symbol=cand.get("symbol"),
                          err=str(ctx_or_err))
                continue
            ctx = ctx_or_err
            if not ctx:
                continue
            # Use the per-symbol expiry that _fetch_context resolved
            # from Samco's expiry_list (the upstream's own list of
            # tradeable contracts). Falls back to the local
            # weekly/monthly compute only if Samco was unreachable.
            eff_expiry_iso = (
                ctx.get("expiry")
                or (expiry_iso if ctx["isIndex"] else stock_expiry_iso)
            )
            exp_dt = datetime.fromisoformat(eff_expiry_iso)
            mon = exp_dt.strftime("%b").upper()
            year = exp_dt.strftime("%y")
            day = exp_dt.strftime("%d")
            option_symbol = (f"{cand['symbol']}{day}{mon}{year}{ctx['atm']}{cand['side']}"
                             if ctx["isIndex"]
                             else f"{cand['symbol']}{mon}{year}{ctx['atm']}{cand['side']}")
            est_premium = ctx["ltp"] * 0.02
            lot = ctx.get("lotSize") or _lot_size_for(cand["symbol"])
            candidate = {
                "symbol": cand["symbol"], "side": cand["side"],
                "optionSymbol": option_symbol, "strike": ctx["atm"],
                "expiryISO": eff_expiry_iso, "lotSize": lot, "premium": est_premium,
            }
            checklist = await run_checklist(uid, candidate, {},
                                            {"pcr": ctx.get("pcr"), "iv": ctx.get("iv"),
                                             "vix": None, "delta": None})
            dte_days = (exp_dt.date() - datetime.now(timezone.utc).date()).days
            raw_score = _score_signal(
                conviction=cand["conviction"], context=ctx, checklist=checklist,
                time_of_day=time_of_day, dte=dte_days,
            )
            reality = _reality_check(
                signal={"symbol": cand["symbol"], "side": cand["side"]}, ctx=ctx,
                regime=_regime_now,
            )
            conv_pct = min(45, raw_score) if reality["stale"] else raw_score
            iv_rank = _classify_iv(cand["symbol"], ctx.get("iv"))

            signals.append({
                "id": f"{cand['symbol']}_{cand['side']}_{ctx['atm']}_{eff_expiry_iso}",
                "generator": "bounce-news",   # see note at the index-intel signal
                "symbol": cand["symbol"], "side": cand["side"], "sector": cand.get("sector"),
                "strike": ctx["atm"], "optionSymbol": option_symbol,
                "expiryISO": eff_expiry_iso, "dte": dte_days,
                "underlyingLtp": ctx["ltp"],
                "estPremium": round(est_premium, 2),
                "lotSize": lot,
                "entry": round(est_premium, 2),
                "sl": round(est_premium * (1 - SL_PCT), 2),
                "target": round(est_premium * (1 + TARGET_PCT), 2),
                "tradeCost": round(est_premium * lot, 2),
                "conviction": round(cand["conviction"], 2),
                "convictionPct": conv_pct, "success": conv_pct,
                "stale": reality["stale"], "staleReasons": reality["reasons"],
                "advisoryReasons": reality.get("advisory") or [],
                "pcr": ctx.get("pcr"), "iv": ctx.get("iv"),
                "ivRank": iv_rank,
                # Corroboration — how many DISTINCT publications name this stock.
                # Carried on the signal so shadow.record_batch can persist it and
                # the question "does multi-source news trade better?" becomes a
                # query instead of an argument. RECORDED, NEVER GATED — see the
                # note in _aggregate_from_news.
                "newsSourceCount": int(cand.get("newsSourceCount") or 0),
                "newsSources": cand.get("newsSources") or [],
                # This dict is an explicit WHITELIST — a field set on `cand` in
                # _aggregate_from_news does not reach the trade unless it is
                # named here (the 2026-08-04 generator=NULL lesson, again).
                "newsAgeMin": cand.get("newsAgeMin"),
                "drivers": (cand.get("drivers") or [])[:3],
                "gates": checklist["gates"],
                "gatesPassed": sum(1 for g in checklist["gates"] if g["pass"]),
                "gatesFailed": [{"id": g["id"], "name": g["name"], "reason": g["reason"]}
                                for g in checklist["failed"][:5]],
                "halts": h.get("reasons", []) if h["blocked"] else [],
                "createdAt": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            log.warning("signal_skipped", symbol=cand.get("symbol"), side=cand.get("side"),
                        err=str(e))

    # ── Commodity (MCX) signals ──────────────────────────────────────
    # Folded into the same /api/signals payload so the frontend doesn't
    # need a second fetch. They're tagged segment="MCX" so the auto-
    # trader can route them through the Commodity Momentum strategy.
    # Tag the existing equity option signals with segment="FNO" so the
    # segment field is consistent across the whole signal list.
    for s in signals:
        s.setdefault("segment", "FNO")
        s.setdefault("instrumentType", "option")
        s.setdefault("exchange", "NFO")
    try:
        from . import commodity_signals
        commodity = await commodity_signals.generate_commodity_signals()
        signals.extend(commodity)
        log.info("commodity_signals_appended", count=len(commodity))
    except Exception as e:
        log.warning("commodity_signals_failed", err=str(e))

    signals.sort(key=lambda s: (1 if s.get("stale") else 0, -float(s.get("convictionPct") or 0)))
    payload = {
        "meta": {
            "generated": datetime.now(timezone.utc).isoformat(),
            "count": len(signals),
            "ms": int((datetime.now(timezone.utc) - t0).total_seconds() * 1000),
            "haltsBlocked": h["blocked"],
        },
        "signals": signals,
    }
    await _persist_signals(uid, payload)
    log.info("signals_generated", count=len(signals), ms=payload["meta"]["ms"])
    return payload


async def _persist_signals(uid: str, payload: dict[str, Any]) -> None:
    user_id = await users_data.ensure_user(uid)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO signals_cache (user_id, generated_at, raw_json, created_at)
           VALUES (:u, :g, :r, :t)
           ON DUPLICATE KEY UPDATE
             generated_at = VALUES(generated_at),
             raw_json = VALUES(raw_json),
             created_at = VALUES(created_at)""",
        {"u": user_id, "g": now, "r": json.dumps(payload), "t": now},
    )


async def get_signals(uid: str | None = None) -> dict[str, Any]:
    if not uid:
        return {"meta": {"generated": datetime.now(timezone.utc).isoformat(),
                          "count": 0, "ms": 0, "haltsBlocked": False},
                "signals": []}
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT raw_json FROM signals_cache WHERE user_id = :u",
        {"u": user_id},
    )
    if not row or not row.get("raw_json"):
        return {"meta": {"generated": datetime.now(timezone.utc).isoformat(),
                          "count": 0, "ms": 0, "haltsBlocked": False},
                "signals": []}
    try:
        payload = json.loads(row["raw_json"])
    except Exception:
        return {"meta": {"generated": datetime.now(timezone.utc).isoformat(),
                          "count": 0, "ms": 0, "haltsBlocked": False},
                "signals": []}
    return _drop_disabled_generators(payload)


# A KILLED GENERATOR MUST NOT KEEP FIRING FROM CACHE (2026-09-02).
#
# Disabling a generator gates its GENERATION, but `signals_cache` is a DB table
# that survives restarts — and `auto_trader` trades from the cache. So after the
# index pair was killed on 01-Sep, the backend rebooted at 09:22 on 02-Sep,
# auto_trader read the PRE-KILL cache, and nine index trades fired between
# 09:25 and 09:30 from generators that no longer exist:
#
#   09:25:18 AB10001 FINNIFTY29SEP2625950PE  index-intel
#   09:30:09 AB10001 NIFTY01SEP2624000PE     index-trend
#
# The window is "boot until the next full generation", which straddles the open —
# the worst possible time. Filtering on READ closes it for every consumer at
# once (auto_trader, the panel, the queue) rather than relying on each one to
# remember. `trend_signals.refresh_trend_signals_for` already clears IDXTREND_*
# on its own pass, but only for its own slice and only when it runs.
_DISABLED_GENERATORS = ("index-intel", "index-trend")


def _drop_disabled_generators(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip cached signals whose generator is switched off. Never raises."""
    if INDEX_TREND_GENERATORS_ON:
        return payload
    try:
        sigs = payload.get("signals") or []
        kept = [s for s in sigs
                if (s.get("generator") or "") not in _DISABLED_GENERATORS
                and not str(s.get("id") or "").startswith("IDXTREND_")]
        dropped = len(sigs) - len(kept)
        if dropped:
            log.info("cached_signals_dropped_disabled_generator",
                     dropped=dropped, kept=len(kept),
                     generators=list(_DISABLED_GENERATORS),
                     detail="stale pre-kill signals in signals_cache — a killed "
                            "generator was still tradable until the next generation")
            payload["signals"] = kept
            if isinstance(payload.get("meta"), dict):
                payload["meta"]["count"] = len(kept)
    except Exception:  # noqa: BLE001 — a filter must never break signal reads
        return payload
    return payload


async def get_signal_by_id(uid: str, signal_id: str) -> dict[str, Any] | None:
    payload = await get_signals(uid)
    return next((s for s in (payload.get("signals") or []) if s.get("id") == signal_id), None)
