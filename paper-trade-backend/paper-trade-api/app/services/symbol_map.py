"""
News-text → option-side candidate extractor. Python port of
`src/core/symbol-map.js`.

Wraps `instruments.find_candidates_in_text` and converts each match into
an `{symbol, sector, side, confidence}` candidate. Side is inferred from
the news item's sentiment score: positive → CE, negative → PE.
"""

from __future__ import annotations

from typing import Any

from . import instruments


def extract_candidates(text: str, sentiment_score: float = 0) -> list[dict[str, Any]]:
    """Return a list of candidate trade ideas implied by `text`.

    Each item: {symbol, sector, side, confidence}. Index symbols always
    surface as INDEX sector regardless of news source.
    """
    if not text:
        return []
    matches = instruments.find_candidates_in_text(text)
    side = "CE" if sentiment_score > 0 else ("PE" if sentiment_score < 0 else None)
    if not side:
        return []
    out = []
    for m in matches:
        out.append({
            "symbol": m["symbol"],
            "sector": "INDEX" if m.get("isIndex") else "STOCK",
            "side": side,
            "confidence": float(m.get("confidence") or 0.5),
        })
    return out
