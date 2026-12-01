"""Bulk historical bar loader, backing the candle_history cache.

Used when Samco's restricted ``historicalChart`` can't serve the window the
backtest engine asked for. yfinance covers NSE / BSE / global symbols out of
the box; for NSE we append ``.NS`` (e.g. RELIANCE → RELIANCE.NS) and index
tickers map to Yahoo's index codes (NIFTY → ^NSEI, BANKNIFTY → ^NSEBANK).

The loader is idempotent on (symbol, timeframe, t) — re-running for an
overlapping range overwrites the rows.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger(__name__)

# Yahoo ticker map for Indian indices that yfinance recognises only under
# their `^` symbols.
_INDEX_TICKERS = {
    "NIFTY": "^NSEI",
    "NIFTY50": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "FINNIFTY": "^CNXFIN",
    "NIFTYNEXT50": "^NSMIDCP",
    "SENSEX": "^BSESN",
}

# Common company-name → NSE-ticker aliases. yfinance keys NSE equities by
# their official short symbol (RELIANCE.NS, INFY.NS, …) — a user who
# types "INFOSYS" or "BHARTI" or "SBI" hits 404. Normalise here before
# appending the .NS suffix.
_NAME_TO_NSE = {
    "INFOSYS":          "INFY",
    "BHARTI":           "BHARTIARTL",
    "BHARTIAIRTEL":     "BHARTIARTL",
    "AIRTEL":           "BHARTIARTL",
    "SBI":              "SBIN",
    "STATEBANK":        "SBIN",
    "STATEBANKOFINDIA": "SBIN",
    "HDFC":             "HDFCBANK",
    "ICICI":            "ICICIBANK",
    "AXIS":             "AXISBANK",
    "KOTAK":            "KOTAKBANK",
    "BAJAJFINANCE":     "BAJFINANCE",
    "BAJAJFINSERV":     "BAJAJFINSV",
    "HUL":              "HINDUNILVR",
    "HINDUSTANUNILEVER": "HINDUNILVR",
    "LT":               "LT",
    "LARSEN":           "LT",
    "MARUTISUZUKI":     "MARUTI",
    "NESTLE":           "NESTLEIND",
    "POWERGRID":        "POWERGRID",
    "ADANI":            "ADANIENT",
    "ADANIENTERPRISES": "ADANIENT",
    "COALINDIA":        "COALINDIA",
    "ULTRATECH":        "ULTRACEMCO",
    "TATASTEEL":        "TATASTEEL",
    "TATAMOTORS":       "TATAMOTORS",
    "TATAPOWER":        "TATAPOWER",
    "WIPRO":            "WIPRO",
    "DRREDDY":          "DRREDDY",
    "SUNPHARMA":        "SUNPHARMA",
    "TITAN":            "TITAN",
    "ASIANPAINT":       "ASIANPAINT",
    "NTPC":             "NTPC",
    "ITC":              "ITC",
    "ONGC":             "ONGC",
    "BPCL":             "BPCL",
    "INDUSINDBANK":     "INDUSINDBK",
    "GRASIM":           "GRASIM",
    "HCLTECH":          "HCLTECH",
    "INFY":             "INFY",
    "RELIANCE":         "RELIANCE",
    "TCS":              "TCS",
}

# Map ITB timeframe strings → yfinance `interval` strings.
_INTERVAL_MAP = {
    "1m":  "1m",
    "5m":  "5m",
    "15m": "15m",
    "30m": "30m",
    "60m": "60m",
    "1h":  "60m",
    "1d":  "1d",
    "1D":  "1d",
    "1wk": "1wk",
    "1mo": "1mo",
}


def _yahoo_ticker(symbol: str) -> str:
    """Convert a user-supplied symbol to yfinance's ticker form.
    Resolves common company-name aliases (INFOSYS → INFY, SBI → SBIN, …)
    before appending the .NS suffix so chat prompts in plain English
    still hit the right Yahoo ticker."""
    sym = symbol.upper().strip()
    if sym in _INDEX_TICKERS:
        return _INDEX_TICKERS[sym]
    # If user already gave a fully-qualified Yahoo ticker (RELIANCE.NS,
    # ITC.BO, etc.), trust them.
    if "." in sym:
        return sym
    # Apply alias map (no-op for symbols that are already the NSE ticker).
    sym = _NAME_TO_NSE.get(sym, sym)
    return f"{sym}.NS"


def _to_epoch_ms(ts: Any) -> int:
    """pandas Timestamp / datetime → epoch ms (UTC)."""
    if hasattr(ts, "to_pydatetime"):
        ts = ts.to_pydatetime()
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return int(ts.timestamp() * 1000)
    return 0


async def load_yahoo(symbol: str, timeframe: str, start: str, end: str) -> list[dict[str, Any]]:
    """Fetch bars from yfinance and return them in the engine's OHLCV shape.
    Does NOT persist — caller decides whether to cache. ``start`` / ``end``
    are ISO YYYY-MM-DD."""
    import yfinance  # imported lazily so app boot doesn't pay the cost

    interval = _INTERVAL_MAP.get(timeframe, "1d")
    ticker = _yahoo_ticker(symbol)
    # yfinance returns a pandas DataFrame. progress=False suppresses tqdm.
    # auto_adjust=True applies splits/dividends so the OHLC matches the
    # adjusted price series — desirable for backtests so signals don't fire
    # off raw split-day gaps.
    # Wrap in the external-call log so this shows up in the same stream
    # as Samco / RSS / LLM-gateway calls. yfinance hides the real HTTP
    # URL — use a synthetic ``yfinance:`` URI that carries the args.
    from app.utils.external_log import log_external_call
    async with log_external_call(
        "yfinance", method="GET",
        url=f"yfinance:{ticker}?interval={interval}&start={start}&end={end}",
    ) as _h:
        df = yfinance.download(
            ticker, start=start, end=end, interval=interval,
            progress=False, auto_adjust=True, threads=False,
        )
        _h.ok(resp_bytes=(len(df) if df is not None else 0),
              extra={"bars": (len(df) if df is not None else 0)})
    if df is None or df.empty:
        log.info("data_loader_empty", symbol=symbol, ticker=ticker,
                  interval=interval, start=start, end=end)
        return []

    # yfinance returns either a single-level DataFrame (one ticker) or a
    # MultiIndex when multiple tickers were requested. We only ever ask for
    # one, but the column tuple is sometimes (col, ticker) — handle both.
    def col(name: str):
        if (name, ticker) in df.columns:
            return df[(name, ticker)]
        if name in df.columns:
            return df[name]
        # Try lower/upper variants
        for c in df.columns:
            top = c[0] if isinstance(c, tuple) else c
            if str(top).lower() == name.lower():
                return df[c]
        return None

    open_s = col("Open"); high_s = col("High"); low_s = col("Low")
    close_s = col("Close"); vol_s = col("Volume")
    if open_s is None or close_s is None:
        return []

    bars: list[dict[str, Any]] = []
    for ts, _ in df.iterrows():
        try:
            o = float(open_s.loc[ts]); h = float(high_s.loc[ts])
            lo = float(low_s.loc[ts]); c = float(close_s.loc[ts])
            v = float(vol_s.loc[ts]) if vol_s is not None else 0.0
        except Exception:  # noqa: BLE001 — skip any malformed row
            continue
        if not (o > 0 and c > 0):
            continue
        bars.append({
            "t": _to_epoch_ms(ts),
            "open": o, "high": h, "low": lo, "close": c, "vol": v,
        })
    log.info("data_loader_yahoo_ok", symbol=symbol, ticker=ticker,
              interval=interval, start=start, end=end, bars=len(bars))
    return bars


async def cache_bars(symbol: str, timeframe: str, bars: list[dict[str, Any]],
                     source: str = "yfinance") -> int:
    """Upsert bars into ``candle_history``. Returns count inserted/updated."""
    if not bars:
        return 0
    # MySQL accepts INSERT … ON DUPLICATE KEY UPDATE; SQLAlchemy text query
    # bound parameters keep this safe from injection.
    n = 0
    for b in bars:
        await db.execute(
            """INSERT INTO candle_history (symbol, timeframe, t, o, h, l, c, vol, source)
                VALUES (:sym, :tf, :t, :o, :h, :l, :c, :v, :src)
                ON DUPLICATE KEY UPDATE
                    o = VALUES(o), h = VALUES(h), l = VALUES(l), c = VALUES(c),
                    vol = VALUES(vol), source = VALUES(source),
                    loaded_at = CURRENT_TIMESTAMP""",
            {"sym": symbol.upper(), "tf": timeframe,
             "t": int(b["t"]),
             "o": float(b["open"]), "h": float(b["high"]),
             "l": float(b["low"]),  "c": float(b["close"]),
             "v": int(b.get("vol", 0) or 0), "src": source},
        )
        n += 1
    return n


async def get_cached(symbol: str, timeframe: str,
                      start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    rows = await db.query(
        """SELECT t, o, h, l, c, vol FROM candle_history
            WHERE symbol = :sym AND timeframe = :tf
                AND t >= :s AND t <= :e
            ORDER BY t""",
        {"sym": symbol.upper(), "tf": timeframe, "s": start_ms, "e": end_ms},
    )
    return [{
        "t": int(r["t"]),
        "open": float(r["o"]), "high": float(r["h"]),
        "low":  float(r["l"]), "close": float(r["c"]),
        "vol":  float(r.get("vol") or 0),
    } for r in rows]


async def ensure_loaded(symbol: str, timeframe: str,
                         start_iso: str, end_iso: str) -> int:
    """If the cache doesn't cover the requested window, top it up from
    yfinance. Returns the number of bars present in cache for that window
    after the (potential) load."""
    start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    end_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)

    existing = await db.query_one(
        """SELECT COUNT(*) AS n, MIN(t) AS lo, MAX(t) AS hi FROM candle_history
            WHERE symbol = :sym AND timeframe = :tf AND t >= :s AND t <= :e""",
        {"sym": symbol.upper(), "tf": timeframe, "s": start_ms, "e": end_ms},
    )
    existing_n = int((existing or {}).get("n") or 0)
    lo = (existing or {}).get("lo")
    hi = (existing or {}).get("hi")

    # Crude coverage check: if we already have rows within ~1 day of both
    # the start and end of the requested window, treat as covered.
    one_day_ms = 24 * 3600 * 1000
    covered = (
        existing_n > 0
        and lo is not None and hi is not None
        and (start_ms - int(lo)) < one_day_ms
        and (int(hi) - end_ms) > -one_day_ms
    )
    if covered:
        return existing_n

    # Need to fetch. Use ISO date (YYYY-MM-DD) for yfinance.
    start_date = start_dt.date().isoformat()
    # yfinance `end` is EXCLUSIVE — bump by one day so end_iso is included.
    end_date = (end_dt + timedelta(days=1)).date().isoformat()
    bars = await load_yahoo(symbol, timeframe, start_date, end_date)
    if bars:
        await cache_bars(symbol, timeframe, bars)
    # Re-count after load.
    after = await db.query_one(
        """SELECT COUNT(*) AS n FROM candle_history
            WHERE symbol = :sym AND timeframe = :tf AND t >= :s AND t <= :e""",
        {"sym": symbol.upper(), "tf": timeframe, "s": start_ms, "e": end_ms},
    )
    return int((after or {}).get("n") or 0)
