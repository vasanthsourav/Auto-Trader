"""Rule-tree schema + evaluator for template strategies (BRD 4.2.1 Path A).

A strategy's rules live in ``strategies.rules_json`` as a structured
condition tree. The evaluator walks the tree on each bar window and
returns ``{signal, confidence, reasons}``.

Rule JSON shape
---------------
::

  {
    "universe": ["RELIANCE"],            # symbols to evaluate
    "timeframe": "5m",                   # 1m | 5m | 15m | 1h | 1d
    "lookback_bars": 60,                 # how many bars to load
    "entry": {                           # condition tree
      "logic": "AND",                    # AND | OR
      "conditions": [
        {"type": "crossover",
         "fast": {"indicator": "ema", "period": 9},
         "slow": {"indicator": "ema", "period": 21},
         "direction": "above"},          # above | below
        {"type": "compare",
         "left":  {"indicator": "rsi", "period": 14},
         "op": ">", "right": 50}
      ]
    },
    "exit": {                            # mirror of entry, or "..."
      "logic": "OR",
      "conditions": [
        {"type": "compare",
         "left": {"indicator": "rsi", "period": 14},
         "op": "<", "right": 30},
        {"type": "stop_loss", "pct": 1.5},
        {"type": "target",    "pct": 3.0},
        {"type": "time_exit", "minutes_after_entry": 60}
      ]
    },
    "side": "CE"                         # CE | PE — translation for F&O segment
  }

Indicator references inside a condition default to the closing-price
series; ``{"price": true}`` swaps to "current bar's close" directly.

The evaluator is intentionally synchronous + pure. Candle loading + IO
happens in ``template_executor``; this file is testable in isolation.
"""

from __future__ import annotations

from typing import Any, Sequence

from . import indicators as ind


# ── Series resolution ─────────────────────────────────────────────────


def _resolve_series(spec: dict[str, Any],
                    bars: Sequence[dict]) -> list[float | None]:
    """Resolve an indicator reference (or the raw price series) to a
    list-of-floats aligned 1:1 with ``bars``."""
    if not isinstance(spec, dict):
        # Numeric literal — broadcast across all bars
        try:
            v = float(spec)
            return [v] * len(bars)
        except (TypeError, ValueError):
            return [None] * len(bars)
    if spec.get("price"):
        return [float(b.get("close") or 0) for b in bars]
    name = (spec.get("indicator") or "").lower()
    field = spec.get("field", "close")
    period = int(spec.get("period") or 14)
    if name == "sma":
        return ind.sma(bars, period, field=field)
    if name == "ema":
        return ind.ema(bars, period, field=field)
    if name == "rsi":
        return ind.rsi(bars, period, field=field)
    if name == "atr":
        return ind.atr(bars, period)
    if name == "highest":
        # Rolling max — for breakout rules. Defaults to the 'high' field
        # which is what a Donchian / ORB pattern conventionally uses.
        return ind.highest(bars, period, field=spec.get("field", "high"))
    if name == "lowest":
        return ind.lowest(bars, period, field=spec.get("field", "low"))
    if name == "opening_range":
        # Session-aware: returns today's opening-range high (or low)
        # for every bar AFTER the opening window has closed. ORB rules
        # use this as the breakout reference:
        #   { "type": "compare",
        #     "left":  { "price": true },
        #     "op":    ">",
        #     "right": { "indicator": "opening_range",
        #                "minutes": 15, "side": "high" } }
        return ind.opening_range(
            bars,
            minutes=int(spec.get("minutes") or 15),
            session_start_min=int(spec.get("session_start_min") or 9 * 60 + 15),
            side=str(spec.get("side") or "high"),
        )
    if name == "constant":
        return [float(spec.get("value") or 0)] * len(bars)
    raise ValueError(f"unknown indicator: {name!r}")


# ── Single-condition evaluator ────────────────────────────────────────


_COMPARE_OPS = {
    ">":  lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<":  lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: abs(a - b) < 1e-9,
    "!=": lambda a, b: abs(a - b) >= 1e-9,
}


def _eval_condition(cond: dict[str, Any], bars: Sequence[dict],
                     ctx: dict[str, Any]) -> tuple[bool, str]:
    """Evaluate one condition on the latest bar. Returns ``(met, reason)``.

    ``ctx`` carries open-position context for exit-rule predicates that
    care about entry price / time:
        {"entry_price": float, "entry_t": int, "now_t": int}
    """
    if not bars:
        return False, "no bars"
    idx = len(bars) - 1
    ctype = cond.get("type")

    if ctype == "crossover":
        a = _resolve_series(cond.get("fast") or {}, bars)
        b = _resolve_series(cond.get("slow") or {}, bars)
        direction = cond.get("direction", "above")
        hit = (ind.crossed_above(a, b, idx) if direction == "above"
               else ind.crossed_below(a, b, idx))
        if hit:
            # Format defensively — `fast`/`slow` can be either an
            # indicator-spec dict OR a bare numeric literal (e.g. RSI
            # crosses_below 30). Calling .get() on an int crashes; the
            # exception used to be swallowed by the per-symbol catch
            # and produced a phantom "0 trades / 0 bars" backtest.
            def _label(side):
                ref = cond.get(side)
                if isinstance(ref, dict):
                    return (f"{ref.get('indicator', '?')}"
                            f"({ref.get('period', '?')})")
                return str(ref)
            return True, f"crossover: {_label('fast')} {direction} {_label('slow')}"
        return False, "no crossover"

    if ctype == "compare":
        op = cond.get("op", ">")
        left = _resolve_series(cond.get("left") or {}, bars)
        right = _resolve_series(cond.get("right") or 0, bars)
        lv, rv = left[idx], right[idx]
        if lv is None or rv is None:
            return False, "insufficient data"
        if _COMPARE_OPS[op](lv, rv):
            return True, f"{lv:.2f} {op} {rv:.2f}"
        return False, f"{lv:.2f} not {op} {rv:.2f}"

    if ctype == "stop_loss":
        pct = float(cond.get("pct") or 0)
        ep = ctx.get("entry_price")
        if not ep:
            return False, "no entry_price ctx"
        ltp = float(bars[idx].get("close") or 0)
        loss_pct = (ep - ltp) / ep * 100  # positive = loss for a long
        if loss_pct >= pct:
            return True, f"SL hit: drawdown {loss_pct:.2f}% ≥ {pct}%"
        return False, f"drawdown {loss_pct:.2f}% < {pct}%"

    if ctype == "target":
        pct = float(cond.get("pct") or 0)
        ep = ctx.get("entry_price")
        if not ep:
            return False, "no entry_price ctx"
        ltp = float(bars[idx].get("close") or 0)
        gain_pct = (ltp - ep) / ep * 100
        if gain_pct >= pct:
            return True, f"target hit: gain {gain_pct:.2f}% ≥ {pct}%"
        return False, f"gain {gain_pct:.2f}% < {pct}%"

    if ctype == "time_exit":
        ep_t = ctx.get("entry_t")
        if not ep_t:
            return False, "no entry_t ctx"
        now_t = ctx.get("now_t") or bars[idx].get("t") or 0
        mins = (now_t - ep_t) / 60000
        threshold = float(cond.get("minutes_after_entry") or 0)
        if mins >= threshold:
            return True, f"held {mins:.0f}min ≥ {threshold}min"
        return False, f"held {mins:.0f}min < {threshold}min"

    return False, f"unknown condition type: {ctype!r}"


# ── Public: evaluate the entry-rule tree ──────────────────────────────


def evaluate(tree: dict[str, Any], bars: Sequence[dict],
             ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """Evaluate the rule tree on ``bars`` (newest last).

    Returns ``{met: bool, reasons: [str], confidence: float}``. Confidence
    is a rough 0-100 score: 100 if every leaf is satisfied, lower if some
    sibling-OR conditions weren't (e.g. 2 of 3 OR conditions met → ~67).
    """
    ctx = ctx or {}
    if not tree or not bars:
        return {"met": False, "reasons": ["empty tree or bars"], "confidence": 0}

    conditions = tree.get("conditions") or []
    logic = (tree.get("logic") or "AND").upper()
    results: list[tuple[bool, str]] = [
        _eval_condition(c, bars, ctx) for c in conditions
    ]
    if not results:
        return {"met": False, "reasons": ["no conditions"], "confidence": 0}
    hits = sum(1 for r in results if r[0])
    total = len(results)
    met = (hits == total) if logic == "AND" else (hits >= 1)
    return {
        "met": met,
        "reasons": [r[1] for r in results],
        "hit_count": hits,
        "total": total,
        "confidence": round(hits / total * 100, 2),
    }
