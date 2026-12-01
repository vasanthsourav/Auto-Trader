"""Daily date×symbol OHLCV panel for the Alpha Zoo factor engine.

Assembles wide ``pd.DataFrame`` panels (index = trading date, columns =
NSE equity symbol) from the ``candle_history`` daily bars, backfilling any
missing history from yfinance via :mod:`app.services.data_loader`.

This is a **shadow-only analytics read path** — it never places, sizes, or
gates a real trade. The Alpha Zoo factors consume the returned panel dict.

Panel keys produced: open / high / low / close / volume / vwap / amount.
``vwap`` is the daily typical price (h+l+c)/3 and ``amount`` is close*volume —
proxies sufficient for daily cross-sectional factor ranking (we have no true
intraday VWAP at 1D resolution).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import structlog

from app.services import data_loader, instruments

log = structlog.get_logger("factor_panel")

# A factor needs warmup history; qlib158 tails run deepest. Keep a comfortable
# lookback so even the longest windows have data, and drop thin series.
_MIN_BARS = 60


async def equity_symbols() -> list[str]:
    """NSE cash-equity underlyings (F&O names minus the indices).

    Warms the universe cache first so this is correct even in a freshly
    started process (the in-memory cache is cold until refreshed)."""
    uni = await instruments.get_fno_universe(refresh=False)
    out = {
        (u.get("symbol") or "").strip().upper()
        for u in uni.get("underlyings", [])
        if not u.get("isIndex")
    }
    out.discard("")
    return sorted(out)


async def build_panel(
    *,
    lookback_days: int = 320,
    end_iso: str | None = None,
    symbols: list[str] | None = None,
    backfill: bool = True,
) -> dict[str, pd.DataFrame]:
    """Return an OHLCV+ panel dict of wide DataFrames.

    Args:
        lookback_days: calendar-day history window (≈0.7× is trading days).
        end_iso: inclusive end date (YYYY-MM-DD); defaults to today (UTC).
        symbols: explicit symbol list; defaults to the equity universe.
        backfill: if True, top up missing bars from yfinance per symbol.
    """
    end_dt = (
        datetime.now(timezone.utc)
        if not end_iso
        else datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    )
    start_dt = end_dt - timedelta(days=lookback_days)
    start_iso = start_dt.date().isoformat()
    end_date_iso = end_dt.date().isoformat()
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)

    syms = symbols if symbols is not None else await equity_symbols()
    series: dict[str, pd.DataFrame] = {}
    loaded = 0
    for sym in syms:
        try:
            if backfill:
                await data_loader.ensure_loaded(sym, "1d", start_iso, end_date_iso)
            bars = await data_loader.get_cached(sym, "1d", start_ms, end_ms)
        except Exception as exc:  # one bad symbol must not sink the panel
            log.warning("factor_panel_symbol_failed", symbol=sym, err=str(exc))
            continue
        if len(bars) < _MIN_BARS:
            continue
        df = pd.DataFrame(bars)
        df["date"] = pd.to_datetime(df["t"], unit="ms").dt.normalize()
        df = (
            df.drop_duplicates("date", keep="last")
            .set_index("date")
            .sort_index()[["open", "high", "low", "close", "vol"]]
        )
        series[sym] = df
        loaded += 1

    if not series:
        log.warning("factor_panel_empty", requested=len(syms))
        return {}

    def _wide(col: str) -> pd.DataFrame:
        return pd.DataFrame({s: d[col] for s, d in series.items()}).sort_index()

    close = _wide("close")
    high = _wide("high")
    low = _wide("low")
    open_ = _wide("open")
    volume = _wide("vol")
    vwap = (high + low + close) / 3.0
    amount = close * volume

    log.info(
        "factor_panel_built",
        symbols=close.shape[1],
        bars=close.shape[0],
        asof=str(close.index[-1].date()) if len(close.index) else None,
    )
    return {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "vwap": vwap,
        "amount": amount,
    }
