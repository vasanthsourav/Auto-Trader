"""
AI enrichment for the per-position advisory — narrative + news bearing.

STRICTLY AN ENRICHMENT LAYER. `position_advice.py` owns the HOLD / TRIM / EXIT
verdict and keeps owning it: that decision sits beside real money, so it must be
reproducible, auditable after the fact, and free to compute on every poll. This
module only adds prose and news context on top. It can never change a verdict.

Why this split, in one sentence: an LLM asked "should I hold?" will produce a
confident answer whether or not it has grounds, and manufactured confidence is
the exact failure this whole feature exists to cure (63% of closed live trades
were exited by hand, outside the system).

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
It does not answer "is there a macro event coming?" — the single most valuable
question for the MCX evening book, which loses money at a 17% win rate largely
because nothing here knows an EIA inventory print or a US data release is
imminent. `app/services/llm.py` has NO web or tool access; it is prompt-in,
text-out. Asked about tonight's calendar it would answer from training data and
invent a plausible schedule. A fabricated "no major events expected" is worse
than silence. That gap needs an economic-calendar feed, not a prompt, and is
tracked separately.

Every fact the model is allowed to state is passed to it in the prompt. The
system instruction forbids outside knowledge, and news claims must map to a
headline we actually hold and can show the user.
"""

from __future__ import annotations

import os
import time
from typing import Any

import structlog

log = structlog.get_logger("position-research")

# Hours of news history to consider relevant to an open intraday position.
NEWS_WINDOW_H = int(os.getenv("ITB_RESEARCH_NEWS_HOURS", "6"))
MAX_HEADLINES = int(os.getenv("ITB_RESEARCH_MAX_HEADLINES", "6"))

# Cache keyed by (positionId, verdict). Re-running the model on an unchanged
# position every few minutes burns budget to regenerate the same paragraph; a
# verdict flip is the moment the narrative genuinely needs rewriting.
CACHE_TTL_S = float(os.getenv("ITB_RESEARCH_CACHE_TTL_S", "900"))
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _headlines_for(underlying: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recent scored headlines naming this underlying, newest first."""
    u = (underlying or "").upper()
    if not u:
        return []
    out = []
    for it in items:
        sym = (it.get("symbol") or "").upper()
        title = (it.get("title") or "")
        if sym == u or u in title.upper():
            out.append({"title": title[:180],
                        "source": it.get("source") or "",
                        "score": it.get("score"),
                        "published": str(it.get("published") or "")[:19]})
    return out[:MAX_HEADLINES]


async def research_one(pos: dict[str, Any],
                       advice: dict[str, Any],
                       news_items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Narrative + news bearing for one position, or None when unavailable.

    None is a normal outcome — no AI key connected, daily budget exhausted, a
    timeout, a malformed reply. The caller shows the deterministic advisory on
    its own in that case, which is complete and useful without this.
    """
    pid = str(advice.get("positionId") or pos.get("id") or "")
    ckey = f"{pid}::{advice.get('verdict')}"
    hit = _CACHE.get(ckey)
    if hit and (time.time() - hit[0]) < CACHE_TTL_S:
        return hit[1]

    try:
        from . import news_flip
        underlying = news_flip._extract_underlying(str(pos.get("symbol") or "")) or ""
    except Exception:  # noqa: BLE001
        underlying = ""
    heads = _headlines_for(underlying, news_items)

    facts = "\n".join(f"- {r['text']}" for r in (advice.get("reasons") or []))
    head_txt = ("\n".join(
        f"- [{h['source']}] {h['title']} (sentiment {h['score']})" for h in heads)
        or "- (no recent headlines on this underlying)")

    prompt = (
        "You explain an OPEN options position to the retail trader holding it.\n"
        "\n"
        "ABSOLUTE RULES:\n"
        "1. Use ONLY the facts and headlines given below. You have no other "
        "information and must not imply that you do.\n"
        "2. Never mention scheduled events, economic data releases, inventory "
        "reports, or any price/level that is not listed below. You cannot see a "
        "calendar. Inventing one would mislead someone risking real money.\n"
        "3. Do not give a buy/sell/hold instruction — the verdict is decided "
        "elsewhere and is shown to the user already. Explain the situation.\n"
        "4. If the facts are thin, say plainly that there is little to add.\n"
        "\n"
        f"POSITION: {advice.get('symbol')}\n"
        f"SYSTEM VERDICT (already shown to the user): {advice.get('verdict')} — "
        f"{advice.get('headline')}\n"
        f"\nFACTS THE ENGINE HOLDS:\n{facts}\n"
        f"\nRECENT HEADLINES ON {underlying or 'this underlying'}:\n{head_txt}\n"
        "\nWrite 2-3 calm sentences (max 65 words) explaining where this trade "
        "stands and what, if anything, the headlines mean for it. No hype, no "
        "advice, plain English.\n"
        'Return JSON: {"narrative": "...", "newsBearing": '
        '"supports|contradicts|neutral|none"}'
    )

    try:
        from . import llm
        out = await llm.llm_json(prompt, timeout_s=15)
    except Exception as e:  # noqa: BLE001 — no key, budget spent, timeout, etc.
        log.info("research_unavailable", symbol=advice.get("symbol"), err=str(e)[:120])
        return None
    if not isinstance(out, dict):
        return None
    narrative = (out.get("narrative") or "").strip()
    if not narrative:
        return None

    bearing = (out.get("newsBearing") or "none").lower()
    if bearing not in ("supports", "contradicts", "neutral", "none"):
        bearing = "none"
    # A bearing claim is only meaningful if we actually hold headlines to back
    # it — otherwise the model inferred it from nothing.
    if not heads:
        bearing = "none"

    res = {
        "positionId": pid,
        "narrative": narrative,
        "newsBearing": bearing,
        # Returned so the UI can show the user exactly what the narrative was
        # built from. Claims the user can check are the point of this feature.
        "headlines": heads,
        "ai": True,
    }
    _CACHE[ckey] = (time.time(), res)
    return res


async def research_all(positions: list[dict[str, Any]],
                       advice: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrichment for each advised position. Fetches the news feed once for the
    whole batch rather than per position."""
    if not advice:
        return []
    try:
        from . import news as news_mod
        feed = await news_mod.get_feed(NEWS_WINDOW_H)
        items = feed.get("items") or []
    except Exception:  # noqa: BLE001 — news outage must not block the panel
        items = []

    by_id = {str(p.get("id")): p for p in positions}
    out: list[dict[str, Any]] = []
    for a in advice:
        pos = by_id.get(str(a.get("positionId")))
        if not pos:
            continue
        try:
            r = await research_one(pos, a, items)
        except Exception as e:  # noqa: BLE001
            log.warning("research_failed", symbol=a.get("symbol"), err=str(e))
            r = None
        if r:
            out.append(r)
    return out
