"""
News analyst — reads a headline the way a market analyst would, not the way a
keyword list does.

WHY THIS EXISTS
---------------
`news._score_text` counts bull/bear words. Even after fixing its substring bug
(2026-08-05: "ban" matched inside "Bank", so EVERY banking headline scored
bearish and BANKNIFTY/FINNIFTY sentiment was corrupt by construction), a word
list cannot do the job:

    "RBI cuts repo rate by 25 bps"        -> 0   the most bullish macro event
                                                 for Indian equities, scored flat
    "Sun TV down for fifth straight session" -> 0  no listed word appears
    "Q1 profit rises 99% but margins compress" -> counts one bull word

Direction is not a function of vocabulary. It depends on WHAT happened, to WHOM,
whether it was expected, and over what horizon. That is analyst work.

WHAT IT PRODUCES
----------------
Per item: a category (corporate announcement, earnings, macro/policy, geopolitics,
commodity, regulatory, sector), the instruments genuinely affected, a direction
and magnitude, a time horizon, a confidence, and a one-line rationale. The
magnitude times the direction gives a `score` on the same scale the rest of the
pipeline already consumes, so this drops in as a replacement rather than a
parallel universe.

DISCIPLINE
----------
* The model may use ONLY the headline and summary given. It is told it cannot
  look anything up, and must return `neutral` with low confidence when the text
  does not support a directional call. An invented impact is worse than none —
  the whole reason this module exists is that confident-but-wrong scores were
  driving index signals.
* It must not invent instruments. If no listed Indian instrument is clearly
  implicated, `affected` is empty.
* Budget-aware and cached through the existing llm layer; on any failure the
  caller keeps the keyword score rather than losing the item.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

import structlog

log = structlog.get_logger("news-analyst")

ENABLED = os.getenv("ITB_NEWS_ANALYST", "1") == "1"

# Per-item cache, keyed by a hash of the headline+summary. The feed returns
# largely the SAME items every 5 minutes, so without this the analyst would
# re-judge hundreds of unchanged headlines all day and the budget would be gone
# by mid-morning. With it, only genuinely NEW text costs anything — which is what
# makes "analyse everything" affordable instead of having to pre-filter by
# keyword, and keyword pre-filtering is exactly what this module exists to
# replace.
_CACHE: dict[str, dict[str, Any]] = {}
CACHE_MAX = int(os.getenv("ITB_NEWS_ANALYST_CACHE", "4000"))
# How long a judgement stays reusable. A headline's meaning does not change;
# this is really a bound on table growth.
CACHE_DAYS = int(os.getenv("ITB_NEWS_ANALYST_CACHE_DAYS", "7"))


def _key(it: dict[str, Any]) -> str:
    raw = f"{it.get('title') or ''}||{it.get('summary') or ''}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()
BATCH = int(os.getenv("ITB_NEWS_ANALYST_BATCH", "8"))
# Ceiling per refresh cycle, not per feed. The cache means a steady state costs
# only the genuinely new headlines (typically a handful per 5-minute cycle); this
# bounds the FIRST run, when every item is new.
MAX_ITEMS = int(os.getenv("ITB_NEWS_ANALYST_MAX", "60"))
TIMEOUT_S = float(os.getenv("ITB_NEWS_ANALYST_TIMEOUT_S", "25"))

CATEGORIES = ("corporate_announcement", "earnings", "macro_policy",
              "geopolitics", "commodity", "regulatory", "sector", "other")

_PROMPT = """You are a sell-side market analyst covering Indian equities (NSE/BSE).
For each numbered news item, judge its likely effect on Indian share prices.

ABSOLUTE RULES
1. Use ONLY the text given. You cannot look anything up. You do not know today's
   prices, levels or what happened afterwards.
2. If the text does not support a directional call, return "neutral" with low
   confidence. A confident wrong answer is far worse than an honest neutral.
3. Do NOT invent instruments. List an instrument only if the text clearly
   implicates it. An empty list is correct and expected for generic items.
4. A RECAP or summary of what already happened is NOT predictive: category
   "other", neutral, confidence 0.1. This includes BOTH:
   (a) market summaries — "top gainers", "market wrap", "Sensex settles higher";
   (b) SINGLE-STOCK PRICE MOVES with no cause given — "X spurts 1.5%",
       "Y down for fifth straight session", "Z hits 52-week high".
   A price move is the EFFECT of news, not news itself. The move has already
   happened and is already in the price. Only treat it as directional if the
   text also states a CAUSE ("X spurts 8% after winning a Rs 900cr order") — and
   then judge the cause, not the move.

HOW TO JUDGE
- corporate_announcement: orders, capex, M&A, fundraising, management change,
  buyback. Weigh size against the company.
- earnings: judge against EXPECTATION where stated. Profit up on collapsing
  margins is not bullish. "Beats" matters more than "rises".
- macro_policy: RBI rate decisions, inflation, GDP, budget, liquidity. A repo
  RATE CUT is broadly bullish for equities and especially for banks and
  rate-sensitives. A HIKE is the reverse.
- geopolitics: war, sanctions, tariffs, shipping disruption. Usually risk-off for
  equities; crude-linked events move energy and commodities the other way.
- commodity: crude, gold, metals. State which side benefits — a crude fall helps
  Indian equities broadly and hurts upstream oil producers.
- regulatory: bans, penalties, approvals, policy for a sector.

For EACH item return an object:
{"i": <item number>,
 "category": one of {{CATEGORIES}},
 "direction": "bullish" | "bearish" | "neutral",
 "magnitude": 0-10 integer (expected size of the price effect; 0 if neutral),
 "horizon": "intraday" | "days" | "weeks",
 "affected": [instrument or index names explicitly implied, may be empty],
 "confidence": 0.0-1.0,
 "why": one short clause, max 18 words, naming the mechanism]}

Return ONLY: {"items": [ ... ]}

NEWS ITEMS
{{ITEMS}}"""


def _fallback(it: dict[str, Any]) -> dict[str, Any]:
    """Keep the existing keyword score when the analyst cannot run."""
    return {
        "category": "other", "direction": "neutral", "magnitude": 0,
        "horizon": "days", "affected": [], "confidence": 0.0,
        "why": "analyst unavailable — keyword score retained",
        "score": float(it.get("score") or 0), "analyst": False,
    }


def _to_score(d: dict[str, Any]) -> float:
    """Direction x magnitude, damped by confidence, on the pipeline's scale."""
    mag = float(d.get("magnitude") or 0)
    conf = float(d.get("confidence") or 0)
    sign = {"bullish": 1.0, "bearish": -1.0}.get(str(d.get("direction")), 0.0)
    return round(sign * mag * max(0.0, min(1.0, conf)), 2)


# ── Durable per-item cache ────────────────────────────────────────────────
# `_CACHE` is process-local, so every restart threw away every judgement and the
# whole feed was re-analysed from scratch. On 2026-08-06 the process started 7
# times and the day burned 1,142 model calls against a 20-rupee cap, exhausting
# it by 17:00 — which silently stops the news analyst AND the trade learner.
#
# The generic llm_cache_entries table cannot help here: it keys on the whole
# prompt, and items are sent in batches of 8, so one new headline changes the
# batch and misses the cache for the other seven. Caching must be PER ITEM,
# keyed on the content hash — which is exactly what `_CACHE` does, it just
# needed to outlive the process.
_DB_READY = False


async def _ensure_store() -> None:
    global _DB_READY
    if _DB_READY:
        return
    from app.database import client as db
    await db.execute("""
        CREATE TABLE IF NOT EXISTS news_analyst_cache (
          item_key   CHAR(40) NOT NULL PRIMARY KEY,
          verdict    JSON NOT NULL,
          created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
          INDEX (created_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    _DB_READY = True


async def _load_cached(keys: list[str]) -> dict[str, dict[str, Any]]:
    """Judgements already made for these content hashes. Never raises."""
    if not keys:
        return {}
    try:
        await _ensure_store()
        from app.database import client as db
        rows = await db.query(
            "SELECT item_key, verdict FROM news_analyst_cache "
            "WHERE item_key IN :ks AND created_at >= DATE_SUB(NOW(), INTERVAL :d DAY)",
            {"ks": tuple(keys), "d": CACHE_DAYS})
        out = {}
        for r in rows:
            try:
                v = r["verdict"]
                out[r["item_key"]] = json.loads(v) if isinstance(v, str) else v
            except Exception:  # noqa: BLE001
                pass
        return out
    except Exception as e:  # noqa: BLE001 — a cache miss must never break analysis
        log.debug("news_analyst_cache_read_failed", err=str(e)[:100])
        return {}


async def _store_cached(key: str, rec: dict[str, Any]) -> None:
    try:
        await _ensure_store()
        from app.database import client as db
        await db.execute(
            "INSERT INTO news_analyst_cache (item_key, verdict) VALUES (:k, :v) "
            "ON DUPLICATE KEY UPDATE verdict = VALUES(verdict)",
            {"k": key, "v": json.dumps(rec, default=str)})
    except Exception as e:  # noqa: BLE001
        log.debug("news_analyst_cache_write_failed", err=str(e)[:100])


async def analyse(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Analyst read for each item, in the same order. Never raises.

    Returns one dict per input item; items the analyst could not process keep
    their keyword score via `_fallback`, flagged `analyst: False` so downstream
    consumers can tell a judged item from an unjudged one.
    """
    out: list[dict[str, Any]] = [_fallback(it) for it in items]
    if not ENABLED or not items:
        return out

    # Serve cached reads first; only genuinely new text reaches the model.
    todo: list[tuple[int, dict[str, Any]]] = []
    for i, it in enumerate(items):
        hit = _CACHE.get(_key(it))
        if hit is not None:
            out[i] = dict(hit)
        else:
            todo.append((i, it))
    # Anything the in-memory cache missed may still have been judged BEFORE the
    # last restart. Warm from the durable store before spending a model call.
    if todo:
        _warm = await _load_cached([_key(it) for _, it in todo])
        if _warm:
            _still: list[tuple[int, dict[str, Any]]] = []
            for i, it in todo:
                rec = _warm.get(_key(it))
                if rec is not None:
                    out[i] = dict(rec)
                    _CACHE[_key(it)] = dict(rec)
                else:
                    _still.append((i, it))
            log.info("news_analyst_cache_warm", restored=len(todo) - len(_still),
                     still_new=len(_still))
            todo = _still
    if not todo:
        return out
    work = todo[:MAX_ITEMS]
    try:
        from . import llm
    except Exception:  # noqa: BLE001
        return out

    for start in range(0, len(work), BATCH):
        chunk = work[start:start + BATCH]
        listing = "\n".join(
            f"{n + 1}. {(it.get('title') or '')[:200]}"
            + (f"  |  {(it.get('summary') or '')[:180]}" if it.get("summary") else "")
            for n, (_, it) in enumerate(chunk))
        prompt = (_PROMPT
                  .replace("{{CATEGORIES}}", json.dumps(list(CATEGORIES)))
                  .replace("{{ITEMS}}", listing))
        try:
            res = await llm.llm_json(prompt, timeout_s=TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 — budget, key, timeout
            log.info("news_analyst_unavailable", err=str(e)[:120],
                     batch=f"{start}-{start + len(chunk)}")
            break            # no point retrying the remaining batches
        if not isinstance(res, dict):
            continue
        for d in (res.get("items") or []):
            try:
                pos = int(d.get("i", 0)) - 1
            except (TypeError, ValueError):
                continue
            if not (0 <= pos < len(chunk)):
                continue
            idx, src = chunk[pos]
            cat = str(d.get("category") or "other")
            rec = {
                "category": cat if cat in CATEGORIES else "other",
                "direction": str(d.get("direction") or "neutral"),
                "magnitude": int(float(d.get("magnitude") or 0)),
                "horizon": str(d.get("horizon") or "days"),
                "affected": [str(x)[:40] for x in (d.get("affected") or [])][:6],
                "confidence": float(d.get("confidence") or 0),
                "why": str(d.get("why") or "")[:140],
                "analyst": True,
            }
            rec["score"] = _to_score(rec)
            out[idx] = rec
            if len(_CACHE) < CACHE_MAX:
                _CACHE[_key(src)] = dict(rec)
            await _store_cached(_key(src), rec)   # survives the next restart
    return out


def attach_cached(items: list[dict[str, Any]]) -> int:
    """Re-attach analyst judgements to items loaded from the DATABASE.

    `enrich()` decorates items in memory, but `_persist` has no column for the
    judgement, so anything read back via `news.get_feed()` arrives WITHOUT an
    `analyst` key. Every consumer of the analyst read — `index_news`,
    `mcx_bounce` — requires that key and silently returns "no relevant news"
    without it, which is how the index news bearing came back empty on
    2026-08-05 despite the analyst running correctly.

    The cache is keyed on title+summary, exactly the fields `get_feed` returns,
    so the judgement can be restored without a schema migration and without
    re-billing the model. It is process-local: after a restart, items stay bare
    until the next 5-minute refresh re-populates it. That degrades to
    price-only, which is the correct failure direction.
    """
    n = 0
    for it in items or []:
        if it.get("analyst"):
            continue
        hit = _CACHE.get(_key(it))
        if hit:
            it["analyst"] = dict(hit)
            n += 1
    return n


async def enrich(items: list[dict[str, Any]]) -> int:
    """Overwrite each item's `score`/`sentiment` in place with the analyst read.

    Returns how many were actually judged. Items the analyst could not reach keep
    their keyword score untouched, so a partial run degrades rather than blanks
    the feed.
    """
    reads = await analyse(items)
    n = 0
    for it, r in zip(items, reads):
        if not r.get("analyst"):
            continue
        it["score"] = r["score"]
        it["sentiment"] = (1 if r["score"] > 0 else -1 if r["score"] < 0 else 0)
        it["analyst"] = r
        n += 1
    if n:
        log.info("news_analyst_enriched", judged=n, total=len(items))
    return n


# ── Market brief ─────────────────────────────────────────────────────────────
# Per-item scores answer "what does this headline mean". They do not answer the
# question a trader actually asks first: "given everything crawled in the last
# few hours, what is the market's situation?" That is a synthesis, and it is the
# analyst's job too — the same reason a desk publishes a morning note rather than
# a spreadsheet of individual stories.

_BRIEF_PROMPT = """You are the head of research at an Indian equities desk.
Below are news items already judged individually by your analysts, each with a
category, direction and magnitude.

Write the desk's read for RIGHT NOW.

RULES
1. Use ONLY these items. You cannot look anything up and you do not know current
   index levels or what happens next.
2. Say plainly when the news is mixed or thin. "No clear directional read" is a
   legitimate and often correct answer — do not manufacture a view.
3. Name the specific items driving your conclusion. A claim with no item behind
   it is not allowed.
4. Indian market context: a repo rate cut helps banks and rate-sensitives; a
   crude spike hurts importers and helps upstream; rupee weakness helps IT
   exporters and hurts importers.

Return ONLY:
{"bias": "bullish"|"bearish"|"neutral"|"mixed",
 "confidence": 0.0-1.0,
 "summary": "2-3 sentences a trader can act on, naming the drivers",
 "themes": ["short theme label", ...max 4],
 "indices": {"NIFTY": "bullish|bearish|neutral", "BANKNIFTY": "...",
             "FINNIFTY": "...", "SENSEX": "..."},
 "risks": ["what would invalidate this read", ...max 3]}

ITEMS
{{ITEMS}}"""


async def brief(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The desk's overall read across everything crawled. None when unavailable.

    Built only from items the analyst actually judged — an unjudged item has no
    verified meaning, and feeding raw keyword scores into a synthesis would
    reintroduce exactly the noise this module removes.
    """
    if not ENABLED or not items:
        return None
    judged = [it for it in items
              if isinstance(it.get("analyst"), dict) and it["analyst"].get("analyst")]
    if not judged:
        return None
    judged.sort(key=lambda it: -abs(float(it["analyst"].get("score") or 0)))
    listing = "\n".join(
        f"- [{it['analyst'].get('category')}] "
        f"{it['analyst'].get('direction')} mag={it['analyst'].get('magnitude')} "
        f"conf={it['analyst'].get('confidence')} :: {(it.get('title') or '')[:150]}"
        for it in judged[:25])
    try:
        from . import llm
        res = await llm.llm_json(_BRIEF_PROMPT.replace("{{ITEMS}}", listing),
                                 timeout_s=TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        log.info("news_brief_unavailable", err=str(e)[:120])
        return None
    if not isinstance(res, dict) or not res.get("summary"):
        return None
    out = {
        "bias": str(res.get("bias") or "neutral"),
        "confidence": float(res.get("confidence") or 0),
        "summary": str(res.get("summary"))[:600],
        "themes": [str(x)[:60] for x in (res.get("themes") or [])][:4],
        "indices": {k: str(v) for k, v in (res.get("indices") or {}).items()},
        "risks": [str(x)[:120] for x in (res.get("risks") or [])][:3],
        "basedOn": len(judged),
    }
    log.info("news_brief", bias=out["bias"], conf=out["confidence"],
             items=out["basedOn"], themes=out["themes"])
    return out
