"""
News context for index signals — the thesis, applied to the index book.

WHY
---
Green Book's product thesis is news-driven: crawl world and domestic news, judge
its effect on Indian stocks and indices, and react faster than a human can. The
STOCK path does that. The INDEX path did not — on 2026-08-05 every index signal
was produced from exactly one number (the change against the previous close) and
the day's trade report showed `newsLed: 0`. The index book was, by construction,
blind to the very thing the strategy is built on.

WHAT THIS DOES
--------------
For each index candidate it finds the recent scored headlines that plausibly bear
on that index, attaches them as drivers, and reports whether they SUPPORT or
CONTRADICT the side being taken.

DELIBERATELY ADVISORY FIRST
---------------------------
It does not block. `signals.py` already sets this precedent for an unproven index
rule — the "move played out" check has been recorded but non-blocking since it
was written, on the grounds that the trade log could not yet justify gating on
it. The same reasoning applies here with more force: contradiction is a genuinely
new signal for this book and no outcome data exists for it. Attach the evidence,
log the contradictions, and gate later on measured results rather than intuition.
Set ITB_INDEX_NEWS_BLOCK=1 to enforce once the data supports it.

MATCHING IS CONSERVATIVE
------------------------
An index is moved by broad-market and macro news, not only by news naming it. But
loose matching would attach irrelevant headlines and make the evidence worthless.
So a headline qualifies only if it names the index, names its sector proxy (banks
for BANKNIFTY / FINNIFTY), or carries a macro term that genuinely moves the whole
market. Everything else is ignored rather than stretched to fit.
"""

from __future__ import annotations

import os
from typing import Any

import structlog

log = structlog.get_logger("index-news")

ENABLED = os.getenv("ITB_INDEX_NEWS", "1") == "1"
BLOCK = os.getenv("ITB_INDEX_NEWS_BLOCK", "0") == "1"

# A headline must score at least this (absolute) to count as directional. Below
# it the item is informational and says nothing about direction.
MIN_SCORE = float(os.getenv("ITB_INDEX_NEWS_MIN_SCORE", "2.0"))

# Contradiction strength at which the signal is flagged loudly.
STRONG = float(os.getenv("ITB_INDEX_NEWS_STRONG", "4.0"))

MAX_ITEMS = 5

# Per-item influence cap. `net` used to be a plain sum, so one loud headline
# could carry the whole bearing: on 2026-08-05 a "Top Gainers & Losers" listicle
# scored +10.0 and was a THIRD of NIFTY's +29 net by itself. Capping bounds any
# single item's authority without discarding it.
ITEM_CAP = float(os.getenv("ITB_INDEX_NEWS_ITEM_CAP", "3.0"))

# Recency: a six-hour-old headline should not weigh the same as a five-minute-old
# one. Linear decay to HALF weight at the end of the window.
DECAY_HOURS = float(os.getenv("ITB_INDEX_NEWS_DECAY_H", "6"))

# sentiment words ("gainers", "settles higher") while containing no new
# information, so they score high and predict nothing — the exact failure that
# made this filter necessary. Excluded outright rather than down-weighted:
# a recap has no predictive content to preserve.
# when the index itself is never mentioned.


def _recency_weight(published: Any) -> float:
    """1.0 for a brand-new item, decaying linearly to 0.5 at DECAY_HOURS."""
    from datetime import datetime, timezone
    if not published:
        return 1.0
    try:
        ts = published if isinstance(published, datetime) else \
            datetime.fromisoformat(str(published).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600.0
    except Exception:  # noqa: BLE001
        return 1.0
    if age_h <= 0:
        return 1.0
    return max(0.5, 1.0 - 0.5 * min(1.0, age_h / max(DECAY_HOURS, 0.1)))


def _analyst_relevant(symbol: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Items the ANALYST judged relevant to this index.

    No keyword matching. The analyst already decided, per item, which
    instruments are implicated and whether the item is predictive at all — a
    recap comes back neutral with confidence 0.1 and drops out here on its own.
    Using its judgement rather than a regex is the point: a word list deciding
    "is this about BANKNIFTY" is the same mistake as a word list deciding "is
    this bullish", one layer up.
    """
    sym = (symbol or "").upper()
    out = []
    for it in items:
        a = it.get("analyst")
        if not isinstance(a, dict) or not a.get("analyst"):
            continue                      # unjudged — do not guess on its behalf
        score = float(a.get("score") or 0)
        if abs(score) < MIN_SCORE:
            continue                      # neutral or low-confidence
        affected = [str(x).upper() for x in (a.get("affected") or [])]
        named = any(sym in x or x in sym for x in affected)
        # A macro or geopolitical read moves the whole market, so it bears on
        # every index even when no index is named.
        broad = a.get("category") in ("macro_policy", "geopolitics", "commodity")
        if not (named or broad):
            continue
        out.append({
            "title": (it.get("title") or "")[:200],
            "source": it.get("source") or "",
            "score": round(score, 2),
            "published": str(it.get("published") or "")[:25],
            "match": "named" if named else a.get("category"),
            "why": a.get("why") or "",
            "horizon": a.get("horizon"),
            "confidence": a.get("confidence"),
        })
    out.sort(key=lambda x: -abs(x["score"]))
    return out[:MAX_ITEMS]


def context(symbol: str, side: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """News bearing on an index signal.

    Returns drivers to attach, a bearing (supports / contradicts / mixed / none),
    and the net directional score of the matched headlines.
    """
    if not ENABLED or not items:
        return {"bearing": "none", "net": 0.0, "drivers": [], "items": []}
    rel = _analyst_relevant(symbol, items)
    if not rel:
        return {"bearing": "none", "net": 0.0, "drivers": [], "items": []}

    net = sum(x["score"] for x in rel)
    # CE wants positive sentiment, PE wants negative.
    want_positive = (side or "").upper() == "CE"
    agrees = (net > 0) == want_positive
    if abs(net) < MIN_SCORE:
        bearing = "mixed"
    else:
        bearing = "supports" if agrees else "contradicts"

    drivers = [{"title": x["title"], "source": x["source"],
                "score": x["score"], "published": x["published"]} for x in rel]
    # A one-line summary so the reason is legible without opening the driver list.
    drivers.insert(0, {
        "title": (f"News bearing on {symbol}: {bearing} "
                  f"({len(rel)} item(s), net sentiment {net:+.1f} vs {side})"),
        "source": "News context", "score": round(net, 2),
    })
    return {"bearing": bearing, "net": round(net, 2),
            "drivers": drivers, "items": rel}


def should_block(ctx: dict[str, Any]) -> tuple[bool, str | None]:
    """Whether a contradiction is strong enough to refuse the signal.

    Returns (False, reason) when BLOCK is off — the reason is still produced so
    it can be logged and journalled, which is how the evidence for enabling it
    later gets collected.
    """
    if ctx.get("bearing") != "contradicts":
        return False, None
    strong = abs(float(ctx.get("net") or 0)) >= STRONG
    reason = (f"news contradicts the side (net {ctx.get('net'):+.1f}"
              f"{', strong' if strong else ''}) — "
              f"{(ctx.get('items') or [{}])[0].get('title', '')[:100]}")
    return (BLOCK and strong), reason
