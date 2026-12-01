"""Built-in strategy templates — BRD 4.2.1 Path A.

Each template is a curated rule-tree skeleton plus user-tunable
parameters. ``list_templates()`` returns the catalogue for the UI;
``materialise(template_id, params)`` produces a strategy ``rules`` dict
ready to drop into ``strategies.rules_json``.

Adding a new template = adding one entry to ``_TEMPLATES`` below. The
executor doesn't need to know about specific templates — it just walks
the rule tree returned by ``materialise``.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any


# Each template entry is a dict with:
#   id            — stable identifier, also used as strategies.type
#                   (e.g. "template:ma_crossover")
#   name          — display name
#   description   — one-paragraph blurb for the catalogue
#   defaults      — default values for every tunable parameter
#   params_schema — UI hints: {name: {type, label, min, max, step, options?}}
#   build         — callable(params) → rules dict for the engine

def _ma_crossover_build(p: dict[str, Any]) -> dict[str, Any]:
    fast = int(p.get("fast_period") or 9)
    slow = int(p.get("slow_period") or 21)
    timeframe = p.get("timeframe") or "5m"
    universe = p.get("universe") or ["NIFTY"]
    side = (p.get("side") or "CE").upper()
    return {
        "universe": list(universe),
        "timeframe": timeframe,
        "lookback_bars": max(slow * 4, 100),
        "side": side,
        "entry": {
            "logic": "AND",
            "conditions": [
                {"type": "crossover",
                 "fast": {"indicator": "ema", "period": fast},
                 "slow": {"indicator": "ema", "period": slow},
                 "direction": "above" if side == "CE" else "below"},
            ],
        },
        "exit": {
            "logic": "OR",
            "conditions": [
                {"type": "crossover",
                 "fast": {"indicator": "ema", "period": fast},
                 "slow": {"indicator": "ema", "period": slow},
                 "direction": "below" if side == "CE" else "above"},
                {"type": "stop_loss", "pct": float(p.get("sl_pct") or 1.5)},
                {"type": "target",    "pct": float(p.get("target_pct") or 3.0)},
            ],
        },
    }


def _rsi_mean_rev_build(p: dict[str, Any]) -> dict[str, Any]:
    period = int(p.get("rsi_period") or 14)
    oversold = float(p.get("oversold") or 30)
    overbought = float(p.get("overbought") or 70)
    timeframe = p.get("timeframe") or "15m"
    universe = p.get("universe") or ["RELIANCE", "TCS", "HDFCBANK"]
    side = (p.get("side") or "CE").upper()
    threshold = oversold if side == "CE" else overbought
    op = "<" if side == "CE" else ">"
    exit_threshold = 50.0  # neutral RSI for exit
    exit_op = ">" if side == "CE" else "<"
    return {
        "universe": list(universe),
        "timeframe": timeframe,
        "lookback_bars": max(period * 5, 100),
        "side": side,
        "entry": {
            "logic": "AND",
            "conditions": [
                {"type": "compare",
                 "left": {"indicator": "rsi", "period": period},
                 "op": op, "right": threshold},
            ],
        },
        "exit": {
            "logic": "OR",
            "conditions": [
                {"type": "compare",
                 "left": {"indicator": "rsi", "period": period},
                 "op": exit_op, "right": exit_threshold},
                {"type": "stop_loss", "pct": float(p.get("sl_pct") or 1.5)},
                {"type": "target",    "pct": float(p.get("target_pct") or 3.0)},
            ],
        },
    }


_TEMPLATES: dict[str, dict[str, Any]] = {
    "template:ma_crossover": {
        "id": "template:ma_crossover",
        "name": "Moving Average Crossover",
        "description": (
            "Enter when the fast EMA crosses above the slow EMA "
            "(bullish, side=CE) or below (bearish, side=PE). Exit on "
            "the opposite cross or when SL/target hits."
        ),
        "defaults": {
            "fast_period": 9, "slow_period": 21,
            "timeframe": "5m",
            "universe": ["NIFTY"],
            "side": "CE",
            "sl_pct": 1.5, "target_pct": 3.0,
        },
        "params_schema": {
            "fast_period": {"type": "int", "label": "Fast EMA period",
                             "min": 2, "max": 100, "step": 1},
            "slow_period": {"type": "int", "label": "Slow EMA period",
                             "min": 5, "max": 200, "step": 1},
            "timeframe":   {"type": "select", "label": "Timeframe",
                             "options": ["1m", "5m", "15m", "1h", "1d"]},
            "universe":    {"type": "symbols", "label": "Symbols (one per line)"},
            "side":        {"type": "select", "label": "Direction bias",
                             "options": ["CE", "PE"]},
            "sl_pct":      {"type": "float", "label": "Stop-loss %",
                             "min": 0.1, "max": 30, "step": 0.1},
            "target_pct":  {"type": "float", "label": "Target %",
                             "min": 0.1, "max": 50, "step": 0.1},
        },
        "build": _ma_crossover_build,
    },
    "template:rsi_mean_reversion": {
        "id": "template:rsi_mean_reversion",
        "name": "RSI Mean Reversion",
        "description": (
            "Enter when RSI dips below the oversold level (bullish) or "
            "rises above overbought (bearish). Exit when RSI returns "
            "to the 50 line or SL/target hits."
        ),
        "defaults": {
            "rsi_period": 14, "oversold": 30, "overbought": 70,
            "timeframe": "15m",
            "universe": ["RELIANCE", "TCS", "HDFCBANK"],
            "side": "CE",
            "sl_pct": 1.5, "target_pct": 3.0,
        },
        "params_schema": {
            "rsi_period":  {"type": "int", "label": "RSI period",
                             "min": 2, "max": 50, "step": 1},
            "oversold":    {"type": "float", "label": "Oversold threshold",
                             "min": 5, "max": 50, "step": 1},
            "overbought":  {"type": "float", "label": "Overbought threshold",
                             "min": 50, "max": 95, "step": 1},
            "timeframe":   {"type": "select", "label": "Timeframe",
                             "options": ["5m", "15m", "1h", "1d"]},
            "universe":    {"type": "symbols", "label": "Symbols"},
            "side":        {"type": "select", "label": "Direction bias",
                             "options": ["CE", "PE"]},
            "sl_pct":      {"type": "float", "label": "Stop-loss %",
                             "min": 0.1, "max": 30, "step": 0.1},
            "target_pct":  {"type": "float", "label": "Target %",
                             "min": 0.1, "max": 50, "step": 0.1},
        },
        "build": _rsi_mean_rev_build,
    },
}


def list_templates() -> list[dict[str, Any]]:
    """Return the catalogue (without the ``build`` callable) for UI."""
    return [
        {k: v for k, v in t.items() if k != "build"}
        for t in _TEMPLATES.values()
    ]


def get_template(template_id: str) -> dict[str, Any] | None:
    return _TEMPLATES.get(template_id)


def materialise(template_id: str,
                params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve a template + user params → concrete rules dict."""
    tpl = _TEMPLATES.get(template_id)
    if not tpl:
        raise ValueError(f"unknown template: {template_id!r}")
    merged = deepcopy(tpl["defaults"])
    if params:
        merged.update(params)
    return tpl["build"](merged)
