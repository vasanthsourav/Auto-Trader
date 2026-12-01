"""
MCX bounce + news — the house strategy, applied to commodities.

WHY
---
MCX was the one book NOT running the house strategy. Measured 2026-08-05, across
377 commodity trades ever taken, the generator breakdown was:

    unattributed   329
    mcx-momentum    48
    bounce-news      0      <- never
    index-*          0

`bounce_detector._scan_one` hardcodes `_fetch_candles(sym, "NSE")`, so no MCX
symbol ever reaches it, and `symbol_map`/`instruments` carry no commodity
mapping, so a crude-oil headline could never produce an MCX candidate. Commodity
trading was driven entirely by `mcx-momentum` — a momentum generator, i.e. the
trend-following orientation the house strategy explicitly rejects.

That matters because MCX is where the money went: the evening book (16:00-22:00
IST) ran 29 trades at a 17.2% win rate for -Rs 27,602, roughly 70% of all losses.

WHAT THIS ADDS
--------------
1. BOUNCE on commodities — the same contract as `bounce_detector`: an extended
   move from the session extreme, then a CONFIRMED reversal on two 5-minute
   closes, then the counter-trend side. Not a sign flip; the confirmation is the
   whole point.
2. NEWS on commodities — routed from the analyst's own judgement. It already
   returns a `commodity` category and an `affected` list, so no keyword mapping
   is invented here; the model decides which commodity a story bears on.

DATA
----
Bars come from `tick_candles`, built from the live arya tick stream. The broker
serves no chart data for commodities, and on the day this was written its chart
API was returning Internal Server Error for every instrument anyway. Bars exist
only from when a token was first watched, so this is thin early in a session and
says so rather than guessing.

THRESHOLDS
----------
Commodities move differently from both equities and indices. The stock detector
uses 1.5% and the index detector 0.5%; MCX sits between — crude routinely swings
2-3% intraday while gold moves under 1%. Per-commodity floors are therefore
scaled from a base, and the base is deliberately conservative: a bounce that
needs a bigger stretch fires less often and is easier to be right about.
"""

from __future__ import annotations

import os
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from .bounce_detector import _resample_to_5m

log = structlog.get_logger("mcx-bounce")

IST = ZoneInfo("Asia/Kolkata")

ENABLED = os.getenv("ITB_MCX_BOUNCE", "1") == "1"

# Base extension before a fade is considered. Scaled per commodity below.
DROP_PCT = float(os.getenv("ITB_MCX_BOUNCE_DROP_PCT", "1.0"))
RALLY_PCT = float(os.getenv("ITB_MCX_BOUNCE_RALLY_PCT", "1.0"))
MIN_BARS = int(os.getenv("ITB_MCX_BOUNCE_MIN_BARS", "4"))

# Relative intraday range by commodity, used to scale the base threshold. Crude
# and natural gas are the movers; the precious metals are far quieter, and
# applying crude's threshold to gold would mean it never triggers.
_VOL_SCALE: dict[str, float] = {
    "CRUDEOIL": 1.6, "CRUDEOILM": 1.6, "NATURALGAS": 2.0, "NATGASMINI": 2.0,
    "SILVER": 1.2, "SILVERM": 1.2, "SILVERMIC": 1.2,
    "GOLD": 0.7, "GOLDM": 0.7, "GOLDPETAL": 0.7,
    "COPPER": 1.0, "ZINC": 1.0, "LEAD": 1.0, "ALUMINIUM": 1.0, "NICKEL": 1.2,
    "MENTHAOIL": 1.2, "COTTON": 1.0,
}


def _thresholds(commodity: str) -> tuple[float, float]:
    k = (commodity or "").upper()
    s = _VOL_SCALE.get(k, 1.0)
    return DROP_PCT * s, RALLY_PCT * s


def detect(c5m: list[dict[str, Any]], commodity: str) -> dict[str, Any] | None:
    """A confirmed commodity bounce, or None.

    Mirrors the equity and index detectors exactly: extension from the session
    extreme, then TWO closes turning back against it. The side is COUNTER to the
    extended move.
    """
    if not c5m or len(c5m) < MIN_BARS:
        return None
    highs = [c["high"] for c in c5m]
    lows = [c["low"] for c in c5m]
    closes = [c["close"] for c in c5m]
    day_high, day_low = max(highs), min(lows)
    if day_high <= 0 or day_low <= 0:
        return None
    ltp = closes[-1]
    last, prev, prev2 = closes[-1], closes[-2], closes[-3]
    drop_need, rally_need = _thresholds(commodity)

    drawdown = ((day_high - ltp) / day_high) * 100.0
    rally = ((ltp - day_low) / day_low) * 100.0

    # Sold off, now turning UP on two closes -> buy the bounce (CE).
    if drawdown >= drop_need and last > prev2 and prev > prev2:
        rev = ((last - prev2) / prev2 * 100.0) if prev2 else 0.0
        return {
            "type": "mcx_bounce_back", "side": "CE",
            "drawdownPct": round(drawdown, 2), "reversalPct": round(rev, 3),
            "refLevel": round(day_low, 2), "currentPx": round(ltp, 2),
            "threshold": round(drop_need, 2),
            "conviction": round(min(85.0, 50.0 + drawdown * 8.0 + rev * 6.0), 2),
            "reason": (f"{commodity} fell {drawdown:.2f}% off the session high "
                       f"(needs {drop_need:.2f}%), then 2 closes turning up "
                       f"({rev:+.2f}%) — buying the bounce"),
        }

    # Rallied, now rolling OVER on two closes -> fade it (PE).
    if rally >= rally_need and last < prev2 and prev < prev2:
        rev = ((prev2 - last) / prev2 * 100.0) if prev2 else 0.0
        return {
            "type": "mcx_bounce_down", "side": "PE",
            "rallyPct": round(rally, 2), "reversalPct": round(rev, 3),
            "refLevel": round(day_high, 2), "currentPx": round(ltp, 2),
            "threshold": round(rally_need, 2),
            "conviction": round(min(85.0, 50.0 + rally * 8.0 + rev * 6.0), 2),
            "reason": (f"{commodity} rallied {rally:.2f}% off the session low "
                       f"(needs {rally_need:.2f}%), then 2 closes rolling over "
                       f"(-{rev:.2f}%) — fading the move"),
        }
    return None


def news_context(commodity: str, side: str,
                 items: list[dict[str, Any]]) -> dict[str, Any]:
    """News bearing on a commodity, taken from the ANALYST's own judgement.

    No keyword mapping: the analyst already returns a `commodity` category and
    the instruments a story affects, so a crude headline reaches CRUDEOIL because
    the model said so, not because a regex matched the word "oil". Items it did
    not judge are ignored rather than guessed at.
    """
    key = (commodity or "").upper()
    rel = []
    for it in items or []:
        a = it.get("analyst")
        if not isinstance(a, dict) or not a.get("analyst"):
            continue
        score = float(a.get("score") or 0)
        if abs(score) < 2.0:
            continue
        affected = [str(x).upper() for x in (a.get("affected") or [])]
        named = any(key in x or x in key for x in affected)
        # A commodity or geopolitical read moves the complex even when no
        # specific contract is named — an attack on a tanker moves crude.
        broad = a.get("category") in ("commodity", "geopolitics")
        if not (named or broad):
            continue
        rel.append({"title": (it.get("title") or "")[:200],
                    "source": it.get("source") or "", "score": round(score, 2),
                    "match": "named" if named else a.get("category"),
                    "why": a.get("why") or ""})
    if not rel:
        return {"bearing": "none", "net": 0.0, "items": [], "drivers": []}
    rel.sort(key=lambda x: -abs(x["score"]))
    rel = rel[:5]
    net = sum(x["score"] for x in rel)
    want_positive = (side or "").upper() == "CE"
    bearing = ("mixed" if abs(net) < 2.0
               else ("supports" if (net > 0) == want_positive else "contradicts"))
    drivers = [{"title": f"News bearing on {commodity}: {bearing} "
                         f"({len(rel)} item(s), net {net:+.1f} vs {side})",
                "source": "News context", "score": round(net, 2)}]
    drivers += [{"title": x["title"], "source": x["source"], "score": x["score"]}
                for x in rel]
    return {"bearing": bearing, "net": round(net, 2), "items": rel,
            "drivers": drivers}


async def scan(commodities: list[str],
               news_items: list[dict[str, Any]] | None = None
               ) -> list[dict[str, Any]]:
    """Confirmed commodity bounces, each carrying its news bearing. Never raises."""
    if not ENABLED:
        return []
    out: list[dict[str, Any]] = []
    from . import tick_candles as tc

    # Resolve the front-month tokens and (re-)subscribe them here rather than
    # only at startup. Token lookup needs a BOUND SESSION, which does not exist
    # when the process boots — the first attempt logs `tick_candles_mcx_no_tokens`
    # and there would otherwise never be a second one, leaving commodities with
    # no bars at all. Doing it on every scan is idempotent, self-heals after a
    # restart, and picks up contract ROLLOVER for free: when the front month
    # changes, the new token is watched on the next pass without a redeploy.
    resolved: dict[str, str] = {}
    for name in commodities:
        try:
            t = await _token_for(name)
            if t:
                resolved[name] = t
        except Exception:  # noqa: BLE001
            pass
    if resolved:
        try:
            from app.services.grpc import stream
            stream.subscribe(sorted(set(resolved.values())), owner="tick-candles:mcx")
        except Exception as e:  # noqa: BLE001 — bars are best-effort
            log.warning("mcx_watch_subscribe_failed", err=str(e)[:110])
    else:
        log.info("mcx_bounce_no_tokens_resolved", n=len(commodities))
        return []

    for name in commodities:
        try:
            tok = resolved.get(name)
            if not tok:
                continue
            bars = tc.candles(tok)
            c5m = _resample_to_5m(bars)
            if len(c5m) < MIN_BARS:
                log.debug("mcx_bounce_insufficient", commodity=name,
                          bars_1m=len(bars), bars_5m=len(c5m), need=MIN_BARS)
                continue
            hit = detect(c5m, name)
            if not hit:
                continue
            ctx = news_context(name, hit["side"], news_items or [])
            hit["drivers"] = [{"title": hit["reason"], "source": "MCX bounce",
                               "score": 0}] + ctx["drivers"]
            hit["newsBearing"] = ctx["bearing"]
            hit["newsNet"] = ctx["net"]
            out.append({"symbol": name, "generator": "mcx-bounce", **hit})
            log.info("mcx_bounce_found", commodity=name, side=hit["side"],
                     conviction=hit["conviction"], news=ctx["bearing"])
        except Exception as e:  # noqa: BLE001 — one commodity must not kill the scan
            log.warning("mcx_bounce_failed", commodity=name, err=str(e)[:110])
    return out


async def _token_for(name: str) -> str | None:
    """The front-month future token whose ticks we aggregate for `name`."""
    try:
        from . import commodity_signals as cs
        return await cs._active_future_token(name)
    except Exception as e:  # noqa: BLE001
        log.debug("mcx_token_lookup_failed", commodity=name, err=str(e)[:90])
        return None


async def watch_tokens(commodities: list[str]) -> list[str]:
    """Tokens to subscribe so bars accumulate. Called at startup — without this
    there are no commodity bars to detect on, because the tick stream only
    carries what is explicitly watched."""
    toks = []
    for name in commodities:
        t = await _token_for(name)
        if t:
            toks.append(t)
    return toks
