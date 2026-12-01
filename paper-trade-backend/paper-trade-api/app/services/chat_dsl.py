"""Python port of the chat-side DSL translator.

When the samco-chat UI's "Save strategy" button persists a rule directly
to ITB (bypassing the backtest runner that already pre-translates), we
need to derive ITB's structured entry/exit trees on the server so the
strategy is forward-test-ready immediately. Mirrors the JS translator in
``samco-chat-api/samco-api/itb-backtest-runner.mjs``.

Supports the same chat-DSL surface:
  • crossover patterns — ``sma(50) crosses_above sma(200)``, ``close
    crosses_below ema(20)``, ``rsi(14) crosses_below 30``
  • compare patterns — ``close > sma(50)``, ``rsi(14) < 30``
  • risk knobs — ``stop_loss.pct``, ``take_profit.pct``, ``time_stop.max_bars``

Untranslatable ``when`` strings are dropped; the corresponding strategy
will scan but not produce signals until the DSL gains a literal evaluator.
"""

from __future__ import annotations

import re
from typing import Any

_INDICATOR_RE = re.compile(r"^(sma|ema|rsi|atr)\s*\(\s*(\d+(?:\.\d+)?)\s*\)$", re.I)
_CROSSOVER_RE = re.compile(r"^(.+?)\s+crosses[\s_](above|below)\s+(.+)$", re.I)
_COMPARE_RE = re.compile(r"^(.+?)\s*(>=|<=|>|<|==|!=)\s*(.+)$")
_PRICE_FIELDS = {"close", "open", "high", "low"}


def _parse_operand(raw: Any) -> Any:
    """Parse one side of a comparison/crossover.
    Returns a number, a {field} dict, or an {indicator, period} dict.
    Returns None for unparseable input."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    # Numeric literal
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return float(s)
    # Price field
    if s.lower() in _PRICE_FIELDS:
        return {"field": s.lower()}
    # Indicator(period)
    m = _INDICATOR_RE.match(s)
    if m:
        return {"indicator": m.group(1).lower(),
                "period": int(float(m.group(2)))}
    return None


def _to_series_ref(op: Any) -> Any:
    """Wrap an operand into ITB's series-reference shape. Numeric literals
    become ``{indicator:'constant', value:N}`` so every operand is a dict —
    defends against any downstream formatter that calls .get() on operands."""
    if op is None:
        return None
    if isinstance(op, (int, float)):
        return {"indicator": "constant", "value": float(op)}
    if isinstance(op, dict) and "field" in op:
        return {"price": True, "field": op["field"]}
    if isinstance(op, dict) and op.get("indicator"):
        return {"indicator": op["indicator"], "period": op.get("period"),
                "field": "close"}
    return None


def _translate_when(when: str) -> dict[str, Any] | None:
    """Convert a chat-DSL ``when`` string into a condition node, or None
    if the string can't be parsed."""
    if not when or not isinstance(when, str):
        return None
    s = re.sub(r"\s+", " ", when).strip()
    # crossover
    m = _CROSSOVER_RE.match(s)
    if m:
        left = _parse_operand(m.group(1))
        right = _parse_operand(m.group(3))
        if left is None or right is None:
            return None
        return {
            "type": "crossover",
            "fast": _to_series_ref(left),
            "slow": _to_series_ref(right),
            "direction": m.group(2).lower(),
        }
    # compare
    m = _COMPARE_RE.match(s)
    if m:
        left = _parse_operand(m.group(1))
        right = _parse_operand(m.group(3))
        if left is None or right is None:
            return None
        return {
            "type": "compare",
            "op": m.group(2),
            "left": _to_series_ref(left),
            "right": _to_series_ref(right),
        }
    return None


def _build_tree(clauses: list[dict[str, Any]] | None,
                 default_logic: str) -> dict[str, Any]:
    """Compile a list of chat entry/exit clauses into a single condition
    tree. Each clause can carry a ``when`` string and/or risk-knob fields
    (stop_loss / take_profit / time_stop)."""
    conditions: list[dict[str, Any]] = []
    for c in (clauses or []):
        if isinstance(c, dict):
            when = c.get("when")
            if isinstance(when, str):
                node = _translate_when(when)
                if node:
                    conditions.append(node)
            sl = c.get("stop_loss") or {}
            if sl.get("pct") is not None:
                conditions.append({"type": "stop_loss", "pct": float(sl["pct"])})
            tp = c.get("take_profit") or {}
            if tp.get("pct") is not None:
                conditions.append({"type": "target", "pct": float(tp["pct"])})
            ts = c.get("time_stop") or {}
            if ts.get("max_bars") is not None:
                # Approximate bars → minutes assuming 5m default; refine
                # once `timeframe` is plumbed through.
                conditions.append({
                    "type": "time_exit",
                    "minutes_after_entry": int(ts["max_bars"]) * 5,
                })
    return {"logic": default_logic, "conditions": conditions}


def translate_chat_rule(rule: dict[str, Any]) -> dict[str, Any] | None:
    """Return an ``itb_overlay``-shaped dict (universe / timeframe /
    entry / exit) derived from a samco-chat ``StrategyRule``, or None
    when there's nothing meaningful to translate."""
    if not isinstance(rule, dict):
        return None
    entry = _build_tree(rule.get("entries"), "AND")
    exit_tree = _build_tree(rule.get("exits"), "OR")
    if not entry["conditions"] and not exit_tree["conditions"]:
        return None
    universe = (rule.get("universe") or {})
    symbols_raw = universe.get("symbols") if isinstance(universe, dict) else None
    flat_universe = [
        s.get("symbol") for s in (symbols_raw or [])
        if isinstance(s, dict) and s.get("symbol")
    ]
    return {
        "universe": flat_universe,
        "timeframe": (universe.get("timeframe") if isinstance(universe, dict) else None) or "1d",
        "entry": entry,
        "exit": exit_tree,
    }
