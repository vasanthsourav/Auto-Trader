"""Pure-function technical indicators over OHLCV bar lists.

Bar shape (matches ``samco3.candles`` output):
    {"t": int, "open": float, "high": float, "low": float,
     "close": float, "vol": float}

All functions take a list of bars (newest last) and return a list of
indicator values aligned to the same length. The first ``period-1``
values are ``None`` (insufficient data) so callers can index by bar
position without padding logic.

Kept dependency-free (no numpy/pandas) — these run inside the FastAPI
event loop on small windows (≤500 bars typically). Performance is fine
without the heavy lifts; keeps the cold-start + memory profile light.
"""

from __future__ import annotations

from typing import Sequence


Bar = dict
"""Type alias — a single OHLCV bar with the keys above."""


# ── Simple Moving Average ──────────────────────────────────────────────


def sma(bars: Sequence[Bar], period: int,
        field: str = "close") -> list[float | None]:
    """Simple moving average of ``field`` over ``period`` bars.

    Returns one value per bar, with ``None`` for indices 0..period-2.
    """
    if period <= 0:
        raise ValueError("period must be > 0")
    out: list[float | None] = [None] * len(bars)
    if len(bars) < period:
        return out
    rolling = 0.0
    for i, b in enumerate(bars):
        rolling += float(b.get(field) or 0)
        if i >= period:
            rolling -= float(bars[i - period].get(field) or 0)
        if i >= period - 1:
            out[i] = rolling / period
    return out


# ── Exponential Moving Average ─────────────────────────────────────────


def ema(bars: Sequence[Bar], period: int,
        field: str = "close") -> list[float | None]:
    """Exponential moving average. Seeded from the first ``period``-bar
    SMA so the first valid EMA matches the SMA convention used by most
    charting tools."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    k = 2.0 / (period + 1)
    # Seed: SMA of first `period` bars.
    seed = sum(float(bars[i].get(field) or 0) for i in range(period)) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, n):
        price = float(bars[i].get(field) or 0)
        prev = (price - prev) * k + prev
        out[i] = prev
    return out


# ── Relative Strength Index (Wilder smoothing) ─────────────────────────


def rsi(bars: Sequence[Bar], period: int = 14,
        field: str = "close") -> list[float | None]:
    """RSI with Wilder's smoothing — the convention TradingView, Samco,
    and Investopedia agree on. Returns 0-100 values."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(bars)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        change = float(bars[i].get(field) or 0) - float(bars[i - 1].get(field) or 0)
        if change > 0: gains += change
        else: losses -= change
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        out[period] = 100.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - (100.0 / (1.0 + rs))
    for i in range(period + 1, n):
        change = float(bars[i].get(field) or 0) - float(bars[i - 1].get(field) or 0)
        gain = max(change, 0.0)
        loss = -min(change, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


# ── Average True Range (Wilder) ────────────────────────────────────────


def atr(bars: Sequence[Bar], period: int = 14) -> list[float | None]:
    """Average True Range, Wilder smoothing. Reads ``high``, ``low``,
    ``close`` from each bar."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(bars)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    trs: list[float] = [0.0]  # first bar has no prev close → TR undefined
    for i in range(1, n):
        h = float(bars[i].get("high") or 0)
        l = float(bars[i].get("low") or 0)
        pc = float(bars[i - 1].get("close") or 0)
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    # Wilder: seed with first `period` TRs averaged, then smooth.
    seed = sum(trs[1:period + 1]) / period
    out[period] = seed
    prev = seed
    for i in range(period + 1, n):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


# ── Rolling extrema (highest / lowest) ─────────────────────────────────


def highest(bars: Sequence[Bar], period: int,
            field: str = "high") -> list[float | None]:
    """Rolling max of ``field`` over the last ``period`` bars (inclusive
    of the current bar). Used as the price reference for breakout-style
    rules — e.g. ``close > highest(20, 'high')`` is the classic
    Donchian-channel breakout.

    Returns ``None`` for indices 0..period-2 to match the SMA/EMA
    warmup convention.
    """
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    for i in range(period - 1, n):
        window = bars[i - period + 1: i + 1]
        out[i] = max(float(b.get(field) or 0) for b in window)
    return out


def lowest(bars: Sequence[Bar], period: int,
           field: str = "low") -> list[float | None]:
    """Rolling min of ``field`` over the last ``period`` bars. Mirror of
    ``highest``; used for the bearish breakout side."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    for i in range(period - 1, n):
        window = bars[i - period + 1: i + 1]
        out[i] = min(float(b.get(field) or 0) for b in window)
    return out


# ── Session-aware opening range ────────────────────────────────────────

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")


def _ist_date_and_minute(bar: Bar) -> tuple[str, int]:
    """Map a bar's epoch-ms timestamp ``t`` to (YYYY-MM-DD-IST, minute-of-day-IST).
    Used to slice bars into per-session windows for opening-range math.
    NSE session is 09:15-15:30 IST; an IST date partition matches the
    natural trading-day boundary."""
    ts = int(bar.get("t") or 0)
    if ts <= 0:
        return ("", 0)
    dt = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc).astimezone(_IST)
    return (dt.strftime("%Y-%m-%d"), dt.hour * 60 + dt.minute)


def opening_range(bars: Sequence[Bar], minutes: int = 15,
                  session_start_min: int = 9 * 60 + 15,
                  side: str = "high") -> list[float | None]:
    """For each bar, return the high (or low) of THAT bar's session's
    opening ``minutes`` window. Powers ORB-style rules:

        compare(close > opening_range(15, 'high'))   # breakout long
        compare(close < opening_range(15, 'low'))    # breakout short

    Returns a series aligned 1:1 with ``bars``:
      • Bars BEFORE the opening window has been fully formed (still
        inside or before the first ``minutes`` of the session) are
        None — no breakout reference exists yet.
      • Bars AFTER the window carry that session's opening high/low.

    ``session_start_min`` is minutes from IST midnight (09:15 → 555).
    Override for MCX / non-NSE sessions. Bars outside any session window
    fall back to None.
    """
    if minutes <= 0 or side not in {"high", "low"}:
        return [None] * len(bars)
    n = len(bars)
    out: list[float | None] = [None] * n
    # Walk bars once, partitioning by IST trading-day. For each day,
    # collect bars that fall inside [session_start, session_start+minutes)
    # → that's the opening range. Then back-fill the out[] entries for
    # every bar AFTER the window closes within the same day.
    window_end_min = session_start_min + minutes
    sessions: dict[str, dict[str, float | None]] = {}
    bar_keys: list[tuple[str, int]] = [_ist_date_and_minute(b) for b in bars]
    for i, (day, mom) in enumerate(bar_keys):
        if not day:
            continue
        if session_start_min <= mom < window_end_min:
            slot = sessions.setdefault(day, {"high": None, "low": None})
            h = float(bars[i].get("high") or 0)
            lo = float(bars[i].get("low") or 0)
            slot["high"] = h if slot["high"] is None else max(slot["high"], h)
            slot["low"] = lo if slot["low"] is None else min(slot["low"], lo)
    # Pass two: each bar that's AT OR AFTER window_end_min in its day
    # gets the session's opening high/low.
    for i, (day, mom) in enumerate(bar_keys):
        if not day or mom < window_end_min:
            continue
        slot = sessions.get(day)
        if slot:
            out[i] = slot.get(side)
    return out


# ── Crossover helpers ──────────────────────────────────────────────────


def crossed_above(a: Sequence[float | None],
                   b: Sequence[float | None], idx: int) -> bool:
    """True iff series ``a`` crossed above ``b`` between bar ``idx-1``
    and ``idx``. Returns False if either bar's values are None."""
    if idx <= 0 or idx >= len(a) or idx >= len(b):
        return False
    a_prev, a_now = a[idx - 1], a[idx]
    b_prev, b_now = b[idx - 1], b[idx]
    if None in (a_prev, a_now, b_prev, b_now):
        return False
    return a_prev <= b_prev and a_now > b_now


def crossed_below(a: Sequence[float | None],
                   b: Sequence[float | None], idx: int) -> bool:
    if idx <= 0 or idx >= len(a) or idx >= len(b):
        return False
    a_prev, a_now = a[idx - 1], a[idx]
    b_prev, b_now = b[idx - 1], b[idx]
    if None in (a_prev, a_now, b_prev, b_now):
        return False
    return a_prev >= b_prev and a_now < b_now
