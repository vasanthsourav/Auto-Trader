"""AI weekly coaching report (2026-07-06).

Turns the analyst's learned per-user edge map into a friendly weekly coach:
what you're doing WELL, and what to PRACTICE next. Rule-based first (always
works, fully per-user), with an optional warm AI narrative for Managed-AI
subscribers. Framed as practice/education — NEVER real-money advice.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.services import analyst, entitlements, llm, pnl

log = structlog.get_logger("coaching")

# bucket key -> (strength clause, focus sentence). The strength clause fills
# "You win X% {clause}"; the focus sentence stands alone before the stat, so
# it reads coherently even for "good-behaviour" buckets that underperform.
_LABELS = {
    "with_trend":      ("trading WITH the market trend",
                        "Even your with-trend setups need sharper entries and faster loss-cuts"),
    "against_trend":   ("catching counter-trend reversals",
                        "Counter-trend trades are bleeding — practise waiting for trend alignment"),
    "momentum_window": ("entering in the momentum windows",
                        "Be more selective in the momentum windows"),
    "lunch_window":    ("the quiet lunch session",
                        "The lunch lull (12–1) is a low-edge window — practise sitting it out"),
    "side_CE":         ("call (bullish) setups",
                        "Call setups are low-win in this regime — size them down"),
    "side_PE":         ("put (bearish) setups",
                        "Put setups are low-win in this regime — size them down"),
}

_STRONG = 55.0
_WEAK = 45.0
_MIN_N = 8

_UPSELL = ("Unlock your personal AI coach — a warm, plain-English note each week on "
           "exactly what to practise. Add Managed AI for ₹99/month.")


def _insights(prof: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    strengths: list[dict] = []
    focus: list[dict] = []
    for key, e in prof.items():
        wr = float(e.get("win_rate", 0.0))
        n = int(e.get("n", 0))
        if n < _MIN_N or key not in _LABELS:
            continue
        strong_txt, focus_txt = _LABELS[key]
        if wr >= _STRONG:
            strengths.append({"factor": key, "winRate": round(wr, 1), "n": n,
                              "text": f"You win {wr:.0f}% {strong_txt} ({n} trades). Keep leaning here."})
        elif wr < _WEAK:
            focus.append({"factor": key, "winRate": round(wr, 1), "n": n,
                          "text": f"{focus_txt} — only {wr:.0f}% wins here ({n} trades)."})
    strengths.sort(key=lambda x: -x["winRate"])
    focus.sort(key=lambda x: x["winRate"])
    return strengths[:4], focus[:4]


async def _week_summary(uid: str) -> dict[str, Any]:
    """Last-7-day realised P&L + trade count, from canonical money-math."""
    by_day = await pnl.closed_pnl_by_day(uid)
    last7 = by_day[-7:] if by_day else []
    net = round(sum(d["pnl"] for d in last7), 2)
    trades = sum(d["trades"] for d in last7)
    wins = sum(d["wins"] for d in last7)
    green = sum(1 for d in last7 if d["pnl"] > 0)
    return {"netPnl": net, "trades": trades,
            "winRatePct": round(wins / trades * 100, 1) if trades else 0.0,
            "greenDays": green, "days": len(last7)}


def _rule_narrative(week: dict, strengths: list[dict], focus: list[dict]) -> str:
    bits = []
    if week["trades"]:
        bits.append(f"This week you practised {week['trades']} trades across {week['days']} days "
                    f"({week['winRatePct']:.0f}% wins).")
    if strengths:
        bits.append("Strength: " + strengths[0]["text"])
    if focus:
        bits.append("Practise next: " + focus[0]["text"])
    if not strengths and not focus:
        bits.append("Not enough closed trades yet to spot your patterns — keep practising and "
                    "your coach will have more to say next week.")
    return " ".join(bits)


async def weekly_report(uid: str) -> dict[str, Any]:
    prof = await analyst.edge_profile(uid)
    strengths, focus = _insights(prof)
    week = await _week_summary(uid)

    ai = await entitlements.has_addon(uid, "managed_ai")
    narrative = _rule_narrative(week, strengths, focus)

    if ai and (strengths or focus):
        try:
            s = "; ".join(x["text"] for x in strengths) or "no standout strengths yet"
            f = "; ".join(x["text"] for x in focus) or "no clear leaks yet"
            prompt = (
                "You are a warm, direct trading COACH writing a short weekly note to a student "
                "who practises on a PAPER simulator (no real money). Using ONLY the data below, "
                "return STRICT JSON {\"note\":\"<=55 words\"} that praises one specific strength and "
                "names one specific thing to PRACTISE next. Be encouraging and concrete. This is "
                "practice/education — NEVER tell them to buy or sell anything with real money.\n\n"
                f"THIS WEEK: {week['trades']} trades, {week['winRatePct']:.0f}% wins, "
                f"net {week['netPnl']:+.0f} (paper).\nSTRENGTHS: {s}\nTO PRACTISE: {f}\n\nJSON:")
            out = await llm.llm_json(prompt, timeout_s=12)
            if isinstance(out, dict) and out.get("note"):
                narrative = str(out["note"])[:600]
        except Exception as e:  # noqa: BLE001 — coaching must never break; fall back to rules
            log.info("coaching_llm_fallback", err=str(e)[:80])

    return {
        "ai": ai,
        "week": week,
        "strengths": strengths,
        "focus": focus,
        "narrative": narrative,
        "upsell": None if ai else _UPSELL,
    }
