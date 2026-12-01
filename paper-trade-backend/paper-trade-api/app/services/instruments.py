"""
F&O instrument universe — dynamic, Samco-backed.
Python port of `src/core/instruments.js` (Standing Directive 2026-05-06).

Single source of truth for "which underlyings is the system allowed to scan".
Stored in MySQL `fno_universe`; refreshed via `refresh_universe()` once per
IST trading day or on demand.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("instruments")

TTL_S = 23 * 60 * 60  # 23h

ALWAYS_PRESENT = [
    {"symbol": "NIFTY", "name": "NIFTY 50", "isIndex": True},
    {"symbol": "BANKNIFTY", "name": "NIFTY BANK", "isIndex": True},
]

_RE_FUT = re.compile(r"^(.+?)\d{2}[A-Z]{3}FUT$")

_mem_cache: dict[str, Any] | None = None
_refresh_lock = asyncio.Lock()


async def _samco_search(_exchange: str, _search_symbol_name: str) -> list[dict[str, Any]]:
    """Universe-refresh probe — was Trade API ``/eqDervSearch/search``.

    Disabled 2026-05-12 when the Trade API was decommissioned. Samco 3.0
    has no equivalent "list-all-futures" endpoint exposed to clients —
    the official mobile app uses an internal scrip-master file that
    isn't part of the public surface.

    Returning ``[]`` makes ``_fetch_underlyings()`` produce an empty
    refresh, which the caller falls back from to the persisted
    ``fno_universe`` row. As long as the cache was populated at least
    once (it has been — ~200 underlyings live in MySQL), every consumer
    keeps working. Manual reseed via a one-off script when Samco
    publishes a scrip-master endpoint.
    """
    log.debug("samco_search_disabled_post_trade_api_removal")
    return []


def _underlying_of_fut(trading_symbol: str) -> str | None:
    m = _RE_FUT.match(trading_symbol or "")
    return m.group(1) if m else None


async def _fetch_underlyings() -> list[str]:
    futs = await _samco_search("NFO", "FUT")
    out: set[str] = set()
    for r in futs:
        if r.get("instrument") not in ("FUTSTK", "FUTIDX"):
            continue
        u = _underlying_of_fut(r.get("tradingSymbol", ""))
        if u:
            out.add(u)
    # Samco's Trade API was decommissioned 2026-05-12; the stub above
    # returns []. Fall back to the curated NSE F&O seed list so the
    # news-text matcher can still recognise stock candidates. Without
    # this, every signal collapses onto the two ALWAYS_PRESENT indices
    # and the auto-trader can never propose a single-stock option.
    if not out:
        from .fno_universe_seed import NSE_FNO_SEED
        out.update(sym for sym, _name, _is_idx in NSE_FNO_SEED)
        # …and union the LIVE ScripMaster stock-option underlyings
        # (2026-08-12): the seed had rotted 61 names behind reality
        # (DMART, JIOFIN, SWIGGY, …), so news about an unlisted-in-seed
        # F&O stock could never become a candidate. Names added here get
        # their ticker as display name until the seed catches up.
        from .fno_universe_seed import scrip_stock_option_underlyings
        live = scrip_stock_option_underlyings()
        if live:
            out.update(live)
    return sorted(out)


async def _fetch_name(symbol: str) -> str | None:
    try:
        rows = await _samco_search("NSE", symbol)
    except Exception:
        return None
    for r in rows:
        if r.get("tradingSymbol") == f"{symbol}-EQ":
            return r.get("scripDescription")
    return None


async def _load_from_db() -> dict[str, Any] | None:
    rows = await db.query(
        "SELECT symbol, name, is_index, generated_at FROM fno_universe ORDER BY symbol",
    )
    if not rows:
        return None
    gen_at = rows[0].get("generated_at")
    return {
        "generatedAt": gen_at.isoformat() if hasattr(gen_at, "isoformat") else gen_at,
        "underlyings": [
            {"symbol": r["symbol"], "name": r["name"], "isIndex": bool(r["is_index"])}
            for r in rows
        ],
    }


async def _is_fresh() -> bool:
    row = await db.query_one(
        "SELECT MAX(generated_at) AS g FROM fno_universe",
    )
    g = row.get("g") if row else None
    if not isinstance(g, datetime):
        return False
    if g.tzinfo is None:
        g = g.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - g).total_seconds() < TTL_S


async def refresh_universe() -> dict[str, Any]:
    symbols = await _fetch_underlyings()
    # Seed map for display name + index flag when Samco's name lookup is
    # disabled. Without this every fallback row would store the bare
    # symbol as the "name" and miss SENSEX from the index set.
    from .fno_universe_seed import NSE_FNO_SEED
    seed_by_sym = {sym: (name, is_idx) for sym, name, is_idx in NSE_FNO_SEED}

    BATCH = 8
    named: list[dict[str, Any]] = []
    for i in range(0, len(symbols), BATCH):
        batch = symbols[i:i + BATCH]
        results = await asyncio.gather(*(_fetch_name(s) for s in batch),
                                        return_exceptions=True)
        for sym, name_res in zip(batch, results):
            seed_name, seed_is_idx = seed_by_sym.get(sym, (None, False))
            name = (name_res if isinstance(name_res, str) else None) or seed_name
            is_index = seed_is_idx or sym in {
                "NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX",
            }
            named.append({"symbol": sym, "name": name or sym, "isIndex": is_index})

    for idx in ALWAYS_PRESENT:
        if not any(u["symbol"] == idx["symbol"] for u in named):
            named.append(idx)
    named.sort(key=lambda u: u["symbol"])

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute("DELETE FROM fno_universe", {})
    for u in named:
        await db.execute(
            """INSERT INTO fno_universe (symbol, name, is_index, generated_at)
               VALUES (:s, :n, :i, :g)""",
            {"s": u["symbol"], "n": u["name"],
             "i": 1 if u["isIndex"] else 0, "g": now},
        )

    universe = {"generatedAt": now, "underlyings": named}
    global _mem_cache
    _mem_cache = universe
    invalidate_matcher()  # text-matcher cache is now stale vs the new universe
    log.info("universe_refreshed", count=len(named))
    return universe


async def get_fno_universe(*, refresh: bool = False) -> dict[str, Any]:
    global _mem_cache
    if refresh:
        async with _refresh_lock:
            return await refresh_universe()
    if _mem_cache and not refresh:
        return _mem_cache
    cached = await _load_from_db()
    if cached and await _is_fresh():
        _mem_cache = cached
        invalidate_matcher()  # rebuild matcher against the freshly-loaded set
        return cached
    async with _refresh_lock:
        if _mem_cache and await _is_fresh():
            return _mem_cache
        try:
            return await refresh_universe()
        except Exception as e:
            log.error("universe_refresh_failed", err=str(e))
            if cached:
                return cached
            return {"generatedAt": None, "underlyings": ALWAYS_PRESENT}


def get_fno_universe_sync() -> dict[str, Any]:
    """Last-loaded in-memory snapshot. Never triggers a refresh."""
    if _mem_cache:
        return _mem_cache
    return {"generatedAt": None, "underlyings": ALWAYS_PRESENT}


def is_fno(symbol: str) -> bool:
    sym = (symbol or "").upper()
    return any(u["symbol"] == sym for u in get_fno_universe_sync()["underlyings"])


def list_underlyings() -> list[dict[str, Any]]:
    return list(get_fno_universe_sync()["underlyings"])


# ── News-text → candidate symbols ──────────────────────────────────────

_STOPWORDS = {
    "LIMITED", "LTD", "INDIA", "INDIAN", "CO", "COMPANY", "CORPORATION", "CORP",
    "INC", "PVT", "PRIVATE", "THE", "AND", "OF", "NEW", "GROUP", "HOLDINGS",
    "INDUSTRIES", "ENTERPRISES", "BANK", "FINANCE", "FINANCIAL", "SERVICES",
    "POWER", "STEEL", "CEMENT", "AUTO", "MOTORS", "TECH", "TECHNOLOGIES",
    "INFRA", "BUILDERS", "CHEMICALS", "PHARMA", "PHARMACEUTICAL",
    "PHARMACEUTICALS", "GAS", "OIL", "PETROLEUM", "PRODUCTS", "PAINTS",
    "FOODS", "METALS", "METAL", "ENERGY", "CAPITAL", "CONSUMER", "PAPER",
    "PORTS", "SEZ", "SOLUTIONS", "SOLUTION", "INDUSTRIAL", "HOUSING",
    "HEALTHCARE", "HEALTH", "HOSPITAL", "HOSPITALS", "CONSULTANCY",
    "BREWERIES", "GLOBAL", "INTERNATIONAL", "NATIONAL", "WORLD", "BHARAT",
}


_matcher_index: dict[str, Any] | None = None
_TOKEN_RE = re.compile(r"[^A-Z&]+")


def _squash(s: str) -> str:
    """Uppercase and drop every non-alphanumeric, so "PB Fintech" -> "PBFINTECH"."""
    return re.sub(r"[^A-Z0-9]+", "", (s or "").upper())


# Minimum length for a squashed full-name phrase to be indexed. Short names
# squash into fragments that appear inside unrelated words, so they stay
# token-only.
_MIN_PHRASE_LEN = 6


def _build_matcher() -> dict[str, Any]:
    by_token: dict[str, set[str]] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    # FULL-NAME PHRASE INDEX (2026-09-25). The token index alone cannot see a
    # company whose name carries a short word: name tokens need len >= 4, and
    # the symbol itself is the only other key. So "PB Fintech" (NSE: POLICYBZR)
    # indexed ONLY as "FINTECH" — one weak token — while "HDFC Life" indexed as
    # both "HDFC" and "LIFE".
    #
    # On 2026-09-24 that mis-attributed the whole IRDAI story. In
    # "IRDAI paper impact: Insurance stocks crash - PB Fintech, HDFC Life ..."
    # POLICYBZR scored 1 (confidence 0.55) and HDFCLIFE scored 2 (0.85), so the
    # item was tagged HDFCLIFE even though PB Fintech was the SUBJECT and the
    # stock that fell 33%. Only 2 of 8 headlines in that story reached POLICYBZR.
    #
    # A verbatim full-name hit is the strongest evidence available, so it is
    # indexed separately and scored above any token combination.
    by_phrase: dict[str, str] = {}
    for u in get_fno_universe_sync()["underlyings"]:
        sym = u["symbol"].upper()
        by_symbol[sym] = u
        if len(sym) >= 3:
            by_token.setdefault(sym, set()).add(u["symbol"])
        name = (u.get("name") or "").upper()
        for t in _TOKEN_RE.split(name):
            if len(t) < 4 or t in _STOPWORDS:
                continue
            by_token.setdefault(t, set()).add(u["symbol"])
        squashed = _squash(name)
        # Keep the FIRST symbol to claim a phrase: two underlyings sharing a
        # squashed name would otherwise silently overwrite each other.
        if len(squashed) >= _MIN_PHRASE_LEN and squashed not in by_phrase:
            by_phrase[squashed] = u["symbol"]
    return {"byToken": by_token, "bySymbol": by_symbol, "byPhrase": by_phrase}


def invalidate_matcher() -> None:
    global _matcher_index
    _matcher_index = None


def _ensure_matcher() -> dict[str, Any]:
    global _matcher_index
    if _matcher_index is None:
        _matcher_index = _build_matcher()
    return _matcher_index


def find_candidates_in_text(text: str) -> list[dict[str, Any]]:
    if not text:
        return []
    upper = text.upper()
    idx = _ensure_matcher()
    by_token = idx["byToken"]
    by_symbol = idx["bySymbol"]
    by_phrase = idx.get("byPhrase") or {}
    hits: dict[str, dict[str, Any]] = {}
    for tok in _TOKEN_RE.split(upper):
        if len(tok) < 3:
            continue
        matches = by_token.get(tok)
        if not matches:
            continue
        # Earliest mention wins ties later, so remember where this token sits.
        _at = upper.find(tok)
        for sym in matches:
            prev = hits.setdefault(sym, {"tokens": set(), "score": 0,
                                         "pos": _at if _at >= 0 else 10**6,
                                         "phrase": False})
            prev["tokens"].add(tok)
            prev["score"] += 2 if tok == sym else 1
            if 0 <= _at < prev["pos"]:
                prev["pos"] = _at

    # Verbatim full-name pass — beats any token combination.
    squashed_text = _squash(upper)
    if squashed_text:
        for phrase, sym_orig in by_phrase.items():
            at = squashed_text.find(phrase)
            if at < 0:
                continue
            sym = sym_orig.upper()
            prev = hits.setdefault(sym, {"tokens": set(), "score": 0,
                                         "pos": 10**6, "phrase": False})
            prev["phrase"] = True
            prev["tokens"].add(phrase)
            # Position is measured in the SQUASHED string here; it is only ever
            # compared against other positions for ordering, and a phrase hit
            # outranks tokens on confidence first, so the mixed basis cannot
            # change which symbol is chosen.
            if at < prev["pos"]:
                prev["pos"] = at

    out = []
    for sym, h in hits.items():
        u = by_symbol.get(sym)
        if not u:
            continue
        if h.get("phrase"):
            confidence = 0.95          # the name appeared verbatim
        elif sym in h["tokens"] or h["score"] >= 2:
            confidence = 0.85
        else:
            confidence = 0.55
        out.append({
            "symbol": sym, "name": u["name"], "isIndex": bool(u.get("isIndex")),
            "confidence": confidence, "matched": list(h["tokens"]),
            # Character offset of the earliest mention. The SUBJECT of a headline
            # is normally named first, so callers picking ONE symbol out of a
            # multi-stock story should prefer the smallest `pos` among equally
            # confident matches.
            "pos": h.get("pos", 10**6),
        })
    return out
