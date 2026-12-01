"""
News aggregator for India + world markets. Python port of `src/core/news.js`.

Sources (all free, no API key):
  • ET Markets / Moneycontrol / Business Standard / Mint
  • CNBC World / Yahoo Finance / MarketWatch
  • Google News targeted queries (Nifty, RBI, Fed, crude, GIFT Nifty)
  • Samco corporate announcements (JSON)

Each item is scored:
  • impact   : 0..10  (keyword intensity × source weight)
  • sentiment: -1|0|+1 (bearish/neutral/bullish)
  • score    : sentiment × impact

Top high-impact items are then re-scored by Gemini (`llm.llm_json`)
to refine sentiment + impact. Skips silently when LLM_NEWS_ENABLED is
off or the daily budget is exhausted.

Persisted to MySQL `news_items` (used by `signals.py` to drive
news-derived candidates and by `gates.py` for negative-news blocking).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import datetime as _dt
from datetime import datetime, timezone
from typing import Any

import httpx
import structlog

from app.database import client as db
from . import llm as llm_mod
from . import instruments
from . import symbol_map

log = structlog.get_logger("news")


# ── Sources ────────────────────────────────────────────────────────────

SOURCES = [
    # India — markets & business
    {"name": "ET Markets",   "region": "IN",
     "url": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "weight": 3},
    {"name": "Moneycontrol", "region": "IN",
     "url": "https://www.moneycontrol.com/rss/marketsnews.xml", "weight": 3},
    {"name": "Business Std", "region": "IN",
     "url": "https://www.business-standard.com/rss/markets-106.rss", "weight": 3},
    {"name": "Mint Markets", "region": "IN",
     "url": "https://www.livemint.com/rss/markets", "weight": 3},
    # World — macro & markets
    {"name": "CNBC World",   "region": "WORLD",
     "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362", "weight": 3},
    {"name": "Yahoo Finance", "region": "WORLD",
     "url": "https://finance.yahoo.com/news/rssindex", "weight": 2},
    {"name": "MarketWatch",  "region": "WORLD",
     "url": "https://feeds.marketwatch.com/marketwatch/topstories/", "weight": 2},
    # Targeted Google News queries
    {"name": "GN: Nifty",    "region": "IN",
     "url": "https://news.google.com/rss/search?q=Nifty+Sensex&hl=en-IN&gl=IN", "weight": 2},
    {"name": "GN: RBI",      "region": "IN",
     "url": "https://news.google.com/rss/search?q=RBI+MPC+rate&hl=en-IN&gl=IN", "weight": 3},
    {"name": "GN: Fed",      "region": "WORLD",
     "url": "https://news.google.com/rss/search?q=US+Federal+Reserve+rate&hl=en-US&gl=US", "weight": 3},
    {"name": "GN: Crude",    "region": "WORLD",
     "url": "https://news.google.com/rss/search?q=crude+oil+price+today&hl=en&gl=US", "weight": 2},
    {"name": "GN: GiftNifty", "region": "WORLD",
     "url": "https://news.google.com/rss/search?q=Gift+Nifty+today&hl=en-IN&gl=IN", "weight": 2},
]


# ── Keyword lists (regex scoring) ──────────────────────────────────────

BEAR = [
    "war", "attack", "tension", "conflict", "strike", "ceasefire collapse", "geopolitic",
    "crash", "plunge", "sell-off", "selloff", "bearish", "decline", "slump", "tumble", "rout",
    "rate hike", "inflation surge", "inflation spike", "recession", "slowdown", "stagflation",
    "tariff", "sanction", "ban", "downgrade", "miss estimates", "guidance cut",
    "fraud", "scandal", "crisis", "bankruptcy", "default", "contagion",
    "oil spike", "crude surge", "dollar strength",
    "layoff", "job cut", "shutdown", "halt",
]
BULL = [
    "rate cut", "stimulus", "rally", "surge", "soar", "jump", "gain", "climb",
    "record high", "all-time high",
    "bullish", "breakout", "upgrade", "beat estimates", "record profit", "beats expectations",
    "deal", "agreement", "partnership", "merger", "acquisition", "stake",
    "fii buying", "dii inflow", "inflow",
    "crude fall", "dollar weakness",
    "easing", "dovish",
]
HIGH_IMPACT = [
    "rbi", "mpc", "fed", "fomc", "budget", "gdp", "cpi", "wpi", "ppi", "nfp", "payroll",
    "election", "war", "nuclear", "missile", "strike", "attack",
    "nifty", "sensex", "banknifty", "bank nifty",
]


# Word-boundary matcher (2026-08-05). `if w in t` was a SUBSTRING test, which
# made the scorer systematically wrong rather than merely noisy:
#
#   "RBL Bank Ltd spurts 1.5%"            -> -1  ("ban" matched inside "Bank")
#   "ICICI Bank ... top 8 largecap picks" -> -1  (same; a bullish pick read bearish)
#   "Banking stocks decline..."           -> -2  ("decline" plus a phantom "ban")
#
# EVERY headline containing "Bank" scored bearish, so BANKNIFTY and FINNIFTY
# sentiment was corrupt by construction. Multi-word entries stay as phrases;
# single words must match on their own boundaries.
_WORD_RE_CACHE: dict[str, "re.Pattern[str]"] = {}


def _term_hit(term: str, text: str) -> bool:
    """True when `term` appears in `text` as a word/phrase, not as a substring."""
    pat = _WORD_RE_CACHE.get(term)
    if pat is None:
        # \b around each end; internal spaces tolerate any whitespace run.
        body = r"\s+".join(re.escape(p) for p in term.split())
        pat = re.compile(rf"\b{body}\b", re.IGNORECASE)
        _WORD_RE_CACHE[term] = pat
    return bool(pat.search(text))


def _score_text(text: str) -> dict[str, Any]:
    t = (text or "").lower()
    bear = bull = impact = 0
    for w in BEAR:
        if _term_hit(w, t): bear += 1; impact += 1
    for w in BULL:
        if _term_hit(w, t): bull += 1; impact += 1
    for w in HIGH_IMPACT:
        if _term_hit(w, t): impact += 2
    sentiment = -1 if bear > bull else (1 if bull > bear else 0)
    impact = min(10, impact)
    return {"impact": impact, "sentiment": sentiment,
            "score": sentiment * impact, "matched": {"bear": bear, "bull": bull}}


# ── Minimal RSS 2.0 + Atom XML parser (no deps) ────────────────────────

_CDATA = re.compile(r"<!\[CDATA\[([\s\S]*?)\]\]>")
_TAG = re.compile(r"<[^>]+>")
_ITEM = re.compile(r"<item\b[\s\S]*?</item>|<entry\b[\s\S]*?</entry>", re.IGNORECASE)
_LINK_HREF = re.compile(r"<link[^>]*href=[\"']([^\"']+)[\"']", re.IGNORECASE)


def _strip_tags(s: str) -> str:
    if not s:
        return ""
    s = _CDATA.sub(r"\1", s)
    s = _TAG.sub("", s)
    return (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ").strip())


def _pick_tag(xml: str, tag: str) -> str:
    m = re.search(rf"<{tag}[^>]*>([\s\S]*?)</{tag}>", xml, re.IGNORECASE)
    return _strip_tags(m.group(1)) if m else ""


def _parse_rss(xml: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw in _ITEM.findall(xml):
        title = _pick_tag(raw, "title")
        if not title:
            continue
        link = _pick_tag(raw, "link")
        if not link:
            m = _LINK_HREF.search(raw)
            link = m.group(1) if m else ""
        desc = _pick_tag(raw, "description") or _pick_tag(raw, "summary") or _pick_tag(raw, "content")
        date = _pick_tag(raw, "pubDate") or _pick_tag(raw, "updated") or _pick_tag(raw, "published")
        items.append({"title": title, "link": link,
                      "description": desc[:300], "pubDate": date})
    return items


def _parse_pubdate(s: str) -> datetime:
    """Best-effort RFC 822 / ISO 8601 parser. Falls back to 'now'."""
    if not s:
        return datetime.now(timezone.utc)
    # Try several common shapes.
    for fmt in (
        "%a, %d %b %Y %H:%M:%S %z",          # RFC 822
        "%a, %d %b %Y %H:%M:%S %Z",          # RFC 822 with TZ name
        "%Y-%m-%dT%H:%M:%S%z",               # ISO 8601 with offset
        "%Y-%m-%dT%H:%M:%SZ",                # ISO 8601 UTC
        "%Y-%m-%d %H:%M:%S",                 # MySQL
    ):
        try:
            dt = datetime.strptime(s.strip(), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


# ── Source fetchers ────────────────────────────────────────────────────

_HEADERS = {"User-Agent": "india-trade-brain/1.0 (+news-monitor)"}


async def _fetch_source(client: httpx.AsyncClient, src: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        r = await client.get(src["url"], headers=_HEADERS, timeout=10.0)
        if r.status_code >= 400:
            return []
        items = _parse_rss(r.text)
    except Exception as e:
        log.warning("source_failed", source=src["name"], err=str(e))
        return []

    out: list[dict[str, Any]] = []
    weight = src["weight"]
    for it in items:
        sc = _score_text(f"{it['title']} {it['description']}")
        published = _parse_pubdate(it["pubDate"])
        out.append({
            "source": src["name"], "region": src["region"],
            "title": it["title"], "url": it["link"],
            "summary": it["description"],
            "published": published,
            "impact": sc["impact"] * (weight / 3),
            "sentiment": sc["sentiment"],
            "score": round(sc["score"] * (weight / 3) * 10) / 10,
            "symbol": None,
        })
    return out


async def _fetch_samco(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    try:
        today = datetime.now(timezone.utc).date().isoformat()
        url = f"https://news-ai.example.invalid/api/announcements?impact=High&date={today}"
        r = await client.get(url, timeout=10.0)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else []
    except Exception as e:
        log.warning("samco_corp_failed", err=str(e))
        return []
    items = data if isinstance(data, list) else (data.get("announcements") or [])
    out: list[dict[str, Any]] = []
    for a in items:
        text = f"{a.get('category', '')} {a.get('headline') or a.get('title', '')}"
        sc = _score_text(text)
        sentiment = (1 if a.get("sentiment") == "Positive"
                     else -1 if a.get("sentiment") == "Negative"
                     else sc["sentiment"])
        impact = max(sc["impact"], 4)
        out.append({
            "source": "Samco Corp", "region": "IN",
            "title": f"{a.get('symbol', '')}: {a.get('headline') or a.get('title', '')}".strip(),
            "url": a.get("url", ""),
            "summary": a.get("category", ""),
            "published": _parse_pubdate(a.get("date") or a.get("createdAt") or ""),
            "impact": impact, "sentiment": sentiment,
            "score": sentiment * impact,
            "symbol": a.get("symbol"),
        })
    return out


# ── LLM enhancement ────────────────────────────────────────────────────

_SENT_MAP = {"Bearish": -1, "bearish": -1,
             "Neutral": 0, "neutral": 0,
             "Bullish": 1, "bullish": 1}


async def _enhance_with_llm(items: list[dict[str, Any]]) -> int:
    """Re-score top 20 highest-|score| items with Gemini. Returns count enhanced."""
    if os.environ.get("LLM_NEWS_ENABLED", "1") != "1":
        return 0
    status = await llm_mod.get_status()
    if not status.get("available"):
        log.warning("llm_budget_exhausted")
        return 0
    candidates = [it for it in items if abs(it.get("score") or 0) >= 3]
    candidates.sort(key=lambda it: abs(it.get("score") or 0), reverse=True)
    candidates = candidates[:20]
    if not candidates:
        return 0
    enhanced = 0
    BATCH = 5
    for i in range(0, len(candidates), BATCH):
        batch = candidates[i:i + BATCH]
        results = await asyncio.gather(*(_score_one_with_llm(it) for it in batch),
                                        return_exceptions=True)
        for r in results:
            if isinstance(r, bool) and r:
                enhanced += 1
    if enhanced:
        log.info("llm_enhanced", count=enhanced, of=len(candidates))
    return enhanced


async def _score_one_with_llm(it: dict[str, Any]) -> bool:
    try:
        prompt = (
            "Score this Indian/world equity-market news for trade gating.\n"
            f"Title: {it['title']}\n"
            f"Source: {it['source']}\n"
            'Reply ONLY with JSON: {"impact": <0-10 number>, '
            '"sentiment": "Bearish"|"Neutral"|"Bullish", '
            '"reason": "<≤8 word phrase>"}\n'
            "Impact 0=ignore, 5=move 0.3-0.5%, 8=move >1%, 10=halt-trading event."
        )
        res = await llm_mod.llm_json(prompt, timeout_s=12)
        if not isinstance(res, dict):
            return False
        sent = _SENT_MAP.get(res.get("sentiment"), 0)
        imp = float(res.get("impact") or 0)
        if not (0 <= imp <= 10):
            return False
        # Blend: prefer LLM signal but never erase regex's high-impact flag.
        it["impact"] = max(it["impact"], imp)
        it["sentiment"] = sent
        it["score"] = round(sent * it["impact"], 1)
        it["llm_reason"] = res.get("reason")
        it["llm_scored"] = True
        return True
    except Exception:
        return False


# ── Symbol enrichment ──────────────────────────────────────────────────
# Match each scored item against the live F&O universe so we can stamp
# `news_items.symbol` for the highest-confidence match. signals.py uses
# this to seed news-driven candidates without re-running the matcher.

def _attach_symbol(it: dict[str, Any]) -> None:
    """Attach the headline's SUBJECT as `symbol`, and every match as `symbols`.

    Picking by confidence alone tagged the wrong stock on multi-stock stories
    (2026-09-24): "IRDAI paper impact: Insurance stocks crash - PB Fintech,
    HDFC Life ..." was tagged HDFCLIFE, because "HDFC"+"LIFE" scored two tokens
    while "PB Fintech" only reached POLICYBZR through the single weak token
    "FINTECH". PB Fintech was the subject and the stock that fell 33%; only 2 of
    8 headlines in that story ever reached POLICYBZR.

    Two changes fix that ordering:
      * the matcher now scores a VERBATIM full-name hit at 0.95, above any token
        combination (see instruments._build_matcher), and
      * ties break on POSITION — the subject of a headline is normally named
        first, so the earliest mention wins.

    TITLE BEATS SUMMARY. The title is matched on its own first; a name that
    appears only in the summary can no longer outrank the headline's subject.
    """
    if it.get("symbol"):
        return
    title = it.get("title") or ""
    summary = it.get("summary") or ""

    def _ranked(text: str) -> list[dict[str, Any]]:
        ms = instruments.find_candidates_in_text(text) if text else []
        # Highest confidence first, then earliest mention.
        ms.sort(key=lambda m: (-(m.get("confidence") or 0), m.get("pos", 10**6)))
        return ms

    title_matches = _ranked(title)
    matches = title_matches or _ranked(f"{title} {summary}")
    if not matches:
        return
    it["symbol"] = matches[0]["symbol"]
    # Every named symbol, subject first. A sector story names several stocks and
    # the old code threw all but one away, so nothing downstream could see that
    # a headline implicated five insurers.
    it["symbols"] = [m["symbol"] for m in matches]


# ── Persistence ────────────────────────────────────────────────────────

def _dedupe_key(it: dict[str, Any]) -> str:
    """Stable per-item key. Use URL when present, else hash of title."""
    if it.get("url"):
        return hashlib.sha256(it["url"].encode("utf-8")).hexdigest()[:32]
    return hashlib.sha256((it.get("title") or "").encode("utf-8")).hexdigest()[:32]


async def _persist(items: list[dict[str, Any]]) -> dict[str, int]:
    """Write items to `news_items`. Skip duplicates by `dedupe_key`. Returns counts."""
    inserted = skipped = 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for it in items:
        try:
            await db.execute(
                """INSERT INTO news_items
                     (dedupe_key, source, region, title, url, summary,
                      published_at, symbol, impact, sentiment, score,
                      llm_scored, llm_reason, raw_json, created_at)
                   VALUES
                     (:k, :src, :reg, :t, :u, :sm, :p, :sym, :imp, :sent,
                      :sc, :lsc, :lr, :raw, :ts)
                   ON DUPLICATE KEY UPDATE
                     impact = GREATEST(impact, VALUES(impact)),
                     score = VALUES(score),
                     sentiment = VALUES(sentiment),
                     symbol = COALESCE(VALUES(symbol), symbol),
                     llm_scored = VALUES(llm_scored),
                     llm_reason = VALUES(llm_reason)""",
                {
                    "k": _dedupe_key(it),
                    "src": it["source"], "reg": it.get("region"),
                    "t": (it.get("title") or "")[:512],
                    "u": (it.get("url") or "")[:1024],
                    "sm": (it.get("summary") or "")[:5000],
                    "p": it["published"].strftime("%Y-%m-%d %H:%M:%S"),
                    "sym": it.get("symbol"),
                    "imp": float(it.get("impact") or 0),
                    "sent": int(it.get("sentiment") or 0),
                    "sc": float(it.get("score") or 0),
                    "lsc": 1 if it.get("llm_scored") else 0,
                    "lr": (it.get("llm_reason") or "")[:255] or None,
                    "raw": json.dumps({k: v for k, v in it.items()
                                       if k != "published"}, default=str),
                    "ts": now,
                },
            )
            inserted += 1
        except Exception as e:
            skipped += 1
            log.warning("news_persist_failed", err=str(e), title=it.get("title"))
    return {"inserted": inserted, "skipped": skipped}


# ── Public API ─────────────────────────────────────────────────────────

async def refresh_feed() -> dict[str, Any]:
    """Refresh all RSS sources + Samco corp announcements, score, persist."""
    t0 = datetime.now(timezone.utc)
    # Single client across every RSS source + Samco news-AI. The
    # logged-client emits one request/response pair per feed so we can
    # see exactly which sources are slow / failing in a sweep.
    from app.utils.external_log import make_logged_client
    async with make_logged_client("news", timeout=12.0,
                                    follow_redirects=True) as client:
        batches = await asyncio.gather(
            *(_fetch_source(client, s) for s in SOURCES),
            _fetch_samco(client),
            return_exceptions=True,
        )
    items: list[dict[str, Any]] = []
    for b in batches:
        if isinstance(b, list):
            items.extend(b)

    # Dedupe by normalised title.
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for it in items:
        k = re.sub(r"\s+", " ", (it.get("title") or "").lower())[:100]
        if k in seen:
            continue
        seen.add(k)
        unique.append(it)

    # Keep only last 48h.
    cutoff = datetime.now(timezone.utc).timestamp() - 48 * 3600
    unique = [it for it in unique if it["published"].timestamp() >= cutoff]
    unique.sort(key=lambda it: it["published"], reverse=True)

    # Stamp symbols against the live F&O universe.
    for it in unique:
        _attach_symbol(it)

    # LLM enhancement — top 20 highest-|score| items.
    enhanced = await _enhance_with_llm(unique)

    # ANALYST PASS (2026-08-05). `_enhance_with_llm` only considers items whose
    # KEYWORD score is already >= 3, which structurally excludes the headlines
    # the keyword scorer cannot read at all — and those are the important ones:
    # "RBI cuts repo rate by 25 bps" scores 0 and was therefore never sent to a
    # model, despite being the single most market-moving line of its day.
    #
    # So this pass deliberately prioritises the BLIND SPOT: items that are
    # plainly market-relevant (index or macro terms) yet scored near zero. The
    # analyst reads them as an analyst would — category, direction, magnitude,
    # horizon — rather than counting bull and bear words.
    analysed = 0
    _brief = None
    try:
        from . import news_analyst as _na
        if _na.ENABLED:
            # EVERY item goes to the analyst — no keyword pre-filter. A keyword
            # gate deciding what is "worth reading" repeats the mistake this
            # replaces one layer up: the headlines the word list cannot read are
            # exactly the ones that matter ("RBI cuts repo rate" scores 0).
            # Affordable because news_analyst caches per item, so across a
            # 5-minute refresh cycle only genuinely NEW text costs tokens.
            analysed = await _na.enrich(unique)
            # The desk's overall read across everything crawled, stored on the
            # feed meta so signals and the report can cite it rather than each
            # re-deriving a view from the same items.
            try:
                _brief = await _na.brief(unique)
            except Exception:  # noqa: BLE001
                _brief = None
    except Exception as e:  # noqa: BLE001 — the feed must survive an analyst outage
        log.warning("news_analyst_pass_failed", err=str(e)[:120])

    counts = await _persist(unique)
    elapsed_ms = int((datetime.now(timezone.utc) - t0).total_seconds() * 1000)
    meta = {
        "analysed": analysed,
        "brief": _brief,
        "updated": datetime.now(timezone.utc).isoformat(),
        "sources": len(SOURCES) + 1,
        "count": len(unique),
        "llm_enhanced": enhanced,
        "inserted": counts["inserted"],
        "skipped": counts["skipped"],
        "fetch_ms": elapsed_ms,
    }
    log.info("news_refreshed", **meta)
    return {"meta": meta, "items": unique}


async def get_feed(window_hours: int = 4) -> dict[str, Any]:
    """Return cached news items within `window_hours`."""
    rows = await db.query(
        """SELECT title, summary, source, url, published_at, sentiment, score
           FROM news_items
           WHERE published_at >= DATE_SUB(UTC_TIMESTAMP(), INTERVAL :h HOUR)
           ORDER BY published_at DESC
           LIMIT 200""",
        {"h": int(window_hours)},
    )
    items = []
    for r in rows:
        pub = r.get("published_at")
        items.append({
            "title": r.get("title") or "",
            "summary": r.get("summary") or "",
            "source": r.get("source") or "",
            # Frontend expects `link`; column is `url`.
            "link": r.get("url") or "",
            # UTC-EXPLICIT (2026-08-05). `published_at` is stored in UTC
            # (the query filters on UTC_TIMESTAMP()), but MySQL hands back a
            # NAIVE datetime, so isoformat() emitted "2026-08-05T07:38:28" with
            # no zone. JavaScript's Date.parse treats that as LOCAL time, so the
            # dashboard read a UTC stamp as IST and showed fresh news as
            # "6h ago" — exactly the 5h30m offset. The feed was current the
            # whole time; only the label was wrong.
            "published": (pub.replace(tzinfo=_dt.timezone.utc).isoformat()
                          if hasattr(pub, "isoformat") and pub.tzinfo is None
                          else (pub.isoformat() if hasattr(pub, "isoformat") else pub)),
            "sentiment": r.get("sentiment"),
            "score": float(r.get("score") or 0),
        })
    # Restore the analyst judgement, which is not a stored column. Without this
    # every downstream news consumer sees bare rows and reports "no relevant
    # news" — see news_analyst.attach_cached for the full story.
    try:
        from . import news_analyst as _na
        _na.attach_cached(items)
    except Exception as e:  # noqa: BLE001 — the feed must survive an analyst outage
        log.debug("news_analyst_attach_failed", err=str(e)[:100])
    return {"updated": datetime.now(timezone.utc).isoformat(), "items": items}


# ── Symbol-map import wired here to avoid circular ──────────────────
# (signals.py imports symbol_map directly; news.py only needs the
# instruments matcher for symbol attachment, kept simple above.)
_ = symbol_map  # noqa: F401 — keep import side-effect-free
