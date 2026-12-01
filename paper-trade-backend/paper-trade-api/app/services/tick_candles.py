"""
Own-the-candles — build 1-minute OHLC bars from the live arya tick stream.

WHY
---
On 2026-08-05 Samco's `historicalChart` returned, for EVERY symbol including
valid stock tokens:

    {'historicalChart': {'cd': -1, 'msg': 'Internal Server Error', 'res': []}}

HTTP 200, so `samco3.candles()` mapped it to an empty list and nothing raised.
The bounce detector — the core of the strategy — simply stopped finding bounces,
the 1H trend gate reported "insufficient bars", and the whole thing read as a
quiet market. A single upstream endpoint could blind the strategy silently.

We already receive live ticks over gRPC for every token we hold or watch. Those
ticks ARE the market data; routing them into bars removes the dependency
entirely. It also covers instruments Samco's chart API never served at all —
spot indices (-21/-22/-101 return empty even when healthy) and MCX.

DESIGN
------
* A tick observer registered on `grpc.stream` receives (token, ltp) in the hot
  loop, so the aggregation is O(1) per tick and allocates nothing per tick.
* Bars are held in memory per token and flushed to `tick_candles` on minute
  rollover, so a restart keeps the day's history.
* `candles()` returns the SAME shape `bounce_detector` already consumes
  (`t` in UNIX ms, open/high/low/close/vol) so consumers swap sources without
  changing their logic.

HONEST LIMITS, stated because they matter for how this is used:
* Volume is a TICK COUNT, not traded quantity — the feed carries last price, not
  size. Any consumer gating on real volume must not use this field. The bounce
  detector's volume confirmation is one such place.
* Bars only exist from when the process started watching a token. There is no
  back-fill, so early-morning reads are thin by construction — which is exactly
  why the detectors already require a minimum bar count.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

import structlog

log = structlog.get_logger("tick-candles")

BUCKET_MS = 60_000                      # 1-minute bars
RETAIN_MIN = int(os.getenv("ITB_TICK_CANDLE_RETAIN_MIN", "600"))
ENABLED = os.getenv("ITB_TICK_CANDLES", "1") == "1"

# token -> {t: bucket_start_ms, open/high/low/close: float, vol: int}
_open_bar: dict[str, dict[str, Any]] = {}
# token -> list[bar], newest last. Bounded by RETAIN_MIN.
_bars: dict[str, list[dict[str, Any]]] = {}

_stats: dict[str, int] = {"ticks": 0, "bars": 0, "flush_errors": 0}

_DDL = """
CREATE TABLE IF NOT EXISTS tick_candles (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  token VARCHAR(64) NOT NULL,
  bucket_ms BIGINT NOT NULL,
  o DECIMAL(18,4) NOT NULL,
  h DECIMAL(18,4) NOT NULL,
  l DECIMAL(18,4) NOT NULL,
  c DECIMAL(18,4) NOT NULL,
  ticks INT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE KEY uq_tok_bucket (token, bucket_ms),
  KEY idx_tok_time (token, bucket_ms)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False
_pending_flush: list[dict[str, Any]] = []


def on_tick(token: str, ltp: float) -> None:
    """Fold one tick into its minute bucket. Called from the stream hot loop —
    must stay synchronous, allocation-light and non-raising."""
    if not ENABLED or not token or ltp <= 0:
        return
    now_ms = int(time.time() * 1000)
    bucket = now_ms - (now_ms % BUCKET_MS)
    bar = _open_bar.get(token)
    if bar is None or bar["t"] != bucket:
        if bar is not None:
            # Minute rolled over — close the previous bar and queue it.
            _bars.setdefault(token, []).append(bar)
            if len(_bars[token]) > RETAIN_MIN:
                del _bars[token][:-RETAIN_MIN]
            _pending_flush.append({"token": token, **bar})
            _stats["bars"] += 1
        _open_bar[token] = {"t": bucket, "open": ltp, "high": ltp,
                            "low": ltp, "close": ltp, "vol": 1}
        _stats["ticks"] += 1
        return
    if ltp > bar["high"]:
        bar["high"] = ltp
    if ltp < bar["low"]:
        bar["low"] = ltp
    bar["close"] = ltp
    bar["vol"] += 1
    _stats["ticks"] += 1


def candles(token: str, *, include_partial: bool = True) -> list[dict[str, Any]]:
    """1-minute bars for `token`, oldest first, in bounce_detector's shape.

    The in-progress minute is included by default: intraday the newest bar
    carries the most recent information, and excluding it would delay every
    reversal read by up to a minute.
    """
    out = list(_bars.get(token) or [])
    if include_partial:
        cur = _open_bar.get(token)
        if cur is not None:
            out.append(dict(cur))
    return out


def stats() -> dict[str, Any]:
    return {**_stats, "tokens": len(_open_bar),
            "bars_in_memory": sum(len(v) for v in _bars.values())}


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    from app.database import client as db
    await db.execute(_DDL)
    _ready = True


async def flush() -> int:
    """Persist completed bars. Called on a timer, never from the tick path —
    the hot loop must not touch the database."""
    if not _pending_flush:
        return 0
    batch, _pending_flush[:] = list(_pending_flush), []
    try:
        await _ensure()
        from app.database import client as db
        for b in batch:
            await db.execute(
                "INSERT INTO tick_candles (token, bucket_ms, o, h, l, c, ticks) "
                "VALUES (:t,:b,:o,:h,:l,:c,:n) "
                "ON DUPLICATE KEY UPDATE h=GREATEST(h,:h), l=LEAST(l,:l), "
                "c=:c, ticks=ticks+:n",
                {"t": b["token"], "b": b["t"], "o": b["open"], "h": b["high"],
                 "l": b["low"], "c": b["close"], "n": b["vol"]})
    except Exception as e:  # noqa: BLE001 — persistence is a bonus, bars live in memory
        _stats["flush_errors"] += 1
        log.warning("tick_candles_flush_failed", err=str(e)[:120], n=len(batch))
        return 0
    return len(batch)


async def load_today(token: str) -> list[dict[str, Any]]:
    """Bars persisted earlier today, for warming memory after a restart."""
    try:
        await _ensure()
        from app.database import client as db
        start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0,
                                                   microsecond=0)
        rows = await db.query(
            "SELECT bucket_ms, o, h, l, c, ticks FROM tick_candles "
            "WHERE token=:t AND bucket_ms >= :s ORDER BY bucket_ms",
            {"t": token, "s": int(start.timestamp() * 1000)})
    except Exception as e:  # noqa: BLE001
        log.warning("tick_candles_load_failed", token=token, err=str(e)[:110])
        return []
    return [{"t": int(r["bucket_ms"]), "open": float(r["o"]), "high": float(r["h"]),
             "low": float(r["l"]), "close": float(r["c"]), "vol": int(r["ticks"])}
            for r in rows]


# Spot-index tokens are subscribed unconditionally (2026-08-05). Samco serves
# NO candles for these — the negative tokens return an empty payload even when
# the chart API is healthy — so the tick stream is the ONLY way to get index
# bars. Four tokens is negligible feed load, and without them the index bounce
# detector can never run.
INDEX_TOKENS = [t.strip() for t in
                os.getenv("ITB_INDEX_TICK_TOKENS", "-21,-22,-29,-101").split(",")
                if t.strip()]


MCX_WATCH = os.getenv("ITB_MCX_TICK_WATCH", "1") == "1"


async def _subscribe_mcx() -> None:
    """Subscribe MCX front-month futures once a session is available."""
    try:
        from . import commodity_universe as cu
        from . import mcx_bounce
        from app.services.grpc import stream
        toks = await mcx_bounce.watch_tokens(cu.primary_symbols())
        if toks:
            stream.subscribe(toks, owner="tick-candles:mcx")
            log.info("tick_candles_mcx_subscribed", n=len(toks), tokens=toks[:6])
        else:
            log.info("tick_candles_mcx_no_tokens")
    except Exception as e:  # noqa: BLE001 — never break the tick pipeline
        log.warning("tick_candles_mcx_subscribe_failed", err=str(e)[:120])


def install() -> None:
    """Register the tick observer and subscribe the indices. Idempotent."""
    if not ENABLED:
        log.info("tick_candles_disabled")
        return
    from app.services.grpc import stream
    stream.add_tick_observer(on_tick)
    if INDEX_TOKENS:
        try:
            stream.subscribe(INDEX_TOKENS, owner="tick-candles:index")
            log.info("tick_candles_index_subscribed", tokens=INDEX_TOKENS)
        except Exception as e:  # noqa: BLE001 — never block startup
            log.warning("tick_candles_index_subscribe_failed", err=str(e)[:110])

    # MCX front-month futures (2026-08-05). Commodities have no broker chart
    # data at all, so the tick stream is the ONLY way to get bars for them —
    # exactly as with spot indices. Ten tokens; resolving them needs a bound
    # session, so it is deferred to a task rather than blocking startup.
    if MCX_WATCH:
        import asyncio as _aio
        try:
            _aio.get_running_loop().create_task(_subscribe_mcx())
        except RuntimeError:
            log.info("tick_candles_mcx_deferred")  # no loop yet; scheduler will retry
    log.info("tick_candles_installed", retain_min=RETAIN_MIN)
