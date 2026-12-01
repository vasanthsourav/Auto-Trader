"""Why it traded, why it didn't — one day's entry decisions, explained.

Joins three records the engine already keeps:
  * shadow_trades    every candidate (one row per contract per day): which rule
                     refused it, and what it WOULD have done under the shadow's
                     simple exit rule (its own stop/target or end of day);
  * strategy_signals the human-readable reason for each decision;
  * paper_trades     what actually happened to the ones that were taken, with
                     the news that drove them.

The per-rule summary answers the question that matters for every gate: on
this day, did it block losers (worth keeping) or winners (costing money)?
"""
from __future__ import annotations

import json
from typing import Any


def _f(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _headlines(meta_json: Any, limit: int = 3) -> list[str]:
    try:
        meta = json.loads(meta_json) if isinstance(meta_json, str) else (meta_json or {})
    except ValueError:
        return []
    out = []
    for d in meta.get("drivers") or []:
        if isinstance(d, dict):
            txt = d.get("headline") or d.get("title") or d.get("text") or d.get("summary")
        else:
            txt = str(d)
        if txt:
            out.append(str(txt)[:200])
    return out[:limit]


MARGIN_PCT = 5.0


def verdict(n_resolved: int, avg_pct: float | None, baseline_avg: float | None) -> str:
    """Plain-language read of one rule's refusals, judged AGAINST the candidates
    that were taken, both scored by the same shadow exit rule — so a strong or
    weak day lifts both sides equally and only the rule's selection shows."""
    if n_resolved < 3 or avg_pct is None:
        return "too few to judge"
    if baseline_avg is None:
        return "no taken trades to compare with"
    delta = avg_pct - baseline_avg
    if delta <= -MARGIN_PCT:
        return "blocked weaker trades than it took"
    if delta >= MARGIN_PCT:
        return "blocked better trades than it took"
    return "about the same as what it took"


def build(shadow_rows: list[dict[str, Any]], reasons: dict[str, dict[str, Any]],
          trades: list[dict[str, Any]],
          open_positions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    by_sym: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        by_sym.setdefault(str(t.get("symbol") or ""), []).append(t)
    open_by_sym = {str(p.get("symbol") or ""): p for p in open_positions or []}

    items: list[dict[str, Any]] = []
    rules: dict[str, dict[str, Any]] = {}
    for r in shadow_rows:
        sym = str(r.get("option_sym") or "")
        taken = bool(r.get("taken"))
        rule = r.get("gate") or (None if taken else "not chosen")
        why = reasons.get(sym) or {}
        item: dict[str, Any] = {
            "time": r.get("time"), "underlying": r.get("underlying"), "contract": sym,
            "side": r.get("side"), "conviction": _f(r.get("conviction")),
            "regime": r.get("regime"), "niftyChgPct": _f(r.get("nifty_chg")),
            "newsSources": r.get("news_sources"),
            "decision": "taken" if taken else "refused", "rule": rule,
            "reason": why.get("reason_text") or why.get("reason_code"),
        }
        if taken and by_sym.get(sym):
            tr = by_sym[sym][0]
            entry, exit_ = _f(tr.get("entry_price")), _f(tr.get("exit_price"))
            item["outcome"] = {
                "kind": "actual", "pnl": _f(tr.get("pnl")), "exitReason": tr.get("exit_reason"),
                "pnlPct": round((exit_ / entry - 1) * 100, 2) if entry and exit_ else None,
                "generator": tr.get("generator")}
            item["news"] = _headlines(tr.get("meta_json"))
        elif taken and sym in open_by_sym:
            op = open_by_sym[sym]
            entry, ltp = _f(op.get("entry_price")), _f(op.get("ltp"))
            item["outcome"] = {"kind": "open", "pnl": _f(op.get("unrealised")),
                               "pnlPct": round((ltp / entry - 1) * 100, 2) if entry and ltp else None,
                               "generator": op.get("generator")}
            item["news"] = _headlines(op.get("meta_json"))
        elif r.get("status") and r.get("status") != "open":
            item["outcome"] = {"kind": "would-have", "pnlPct": _f(r.get("pnl_pct")),
                               "win": None if r.get("win") is None else bool(r.get("win")),
                               "exitReason": r.get("exit_reason")}
        else:
            item["outcome"] = {"kind": "pending"}
        items.append(item)

        if not taken:
            g = rules.setdefault(rule, {"rule": rule, "refused": 0, "resolved": 0, "wins": 0, "sumPct": 0.0})
            g["refused"] += 1
            pct = item["outcome"].get("pnlPct") if item["outcome"]["kind"] == "would-have" else None
            if pct is not None:
                g["resolved"] += 1
                g["sumPct"] += pct
                g["wins"] += 1 if item["outcome"].get("win") else 0

    # Baseline: the TAKEN candidates scored by the same shadow rule.
    base = [_f(r.get("pnl_pct")) for r in shadow_rows
            if r.get("taken") and r.get("status") not in (None, "open") and r.get("pnl_pct") is not None]
    baseline = round(sum(base) / len(base), 2) if base else None
    summary = []
    for g in rules.values():
        n = g["resolved"]
        win = round(100 * g["wins"] / n, 1) if n else None
        avg = round(g["sumPct"] / n, 2) if n else None
        summary.append({"rule": g["rule"], "refused": g["refused"], "resolved": n,
                        "wouldHaveWonPct": win, "wouldHaveAvgPct": avg,
                        "verdict": verdict(n, avg, baseline)})
    summary.sort(key=lambda s: -s["refused"])
    taken = [i for i in items if i["decision"] == "taken"]
    return {"items": items, "rules": summary,
            "takenBaseline": {"resolved": len(base), "wouldHaveAvgPct": baseline},
            "counts": {"candidates": len(items), "taken": len(taken),
                       "refused": len(items) - len(taken)},
            "note": ("'Would have' outcomes use the shadow's simple exit rule (its own stop "
                     "and target, else the day's close), not the live exit engine. Each rule is "
                     "judged against the taken candidates scored the same way.")}
