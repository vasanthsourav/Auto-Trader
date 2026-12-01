"""News-flip alerts — surface counter-direction news that hits while a
position is open, so the user can decide to exit or scale down.

Read-only. Does NOT auto-square-off (per user directive 2026-05-11:
"don't auto-exit, just flag"). The monitor.py service still owns
SL / target / trail / EOD exit logic.

Flow per call:
  1. Pull open paper-positions for `uid`.
  2. Pull recent scored news (last 2 hours, score magnitude ≥ FLIP_MIN_SCORE).
  3. For each position, scan news items whose extracted underlying matches.
  4. If news direction conflicts with held side, emit a NewsFlipAlert.

Output is the Pydantic NewsFlipAlert schema so /api/positions can attach
typed alerts without untyped dicts crossing the controller boundary.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import structlog

from . import news as news_mod
from . import symbol_map
from app.repositories import positions as positions_data
from app.schemas import NewsFlipAlert, NewsFlipConflict

log = structlog.get_logger("news_flip")

# Only news items whose absolute LLM-rescored sentiment ≥ FLIP_MIN_SCORE
# count as a "high-impact" flip signal. Lower threshold here than for
# entry-side news (which already needs score≥3 to surface as a candidate).
FLIP_MIN_SCORE = 2.0
WINDOW_HOURS = 2


def _extract_underlying(option_symbol: str) -> str | None:
    """Pull the underlying ticker out of an option symbol like
    OILMAY26460PE → OIL. Returns None for an unparseable string.
    """
    if not option_symbol:
        return None
    # Strip CE/PE suffix.
    base = option_symbol[:-2] if option_symbol[-2:] in ("CE", "PE") else option_symbol
    # The first contiguous run of letters before a digit is the underlying.
    m = re.match(r"^([A-Z&\-]+?)(\d.*)?$", base)
    return m.group(1) if m else None


async def detect_for_uid(uid: str) -> list[NewsFlipAlert]:
    """Return a list of NewsFlipAlert; empty when no positions or no conflicts."""
    open_positions = await positions_data.list_open(uid)
    if not open_positions:
        return []

    feed = await news_mod.get_feed(WINDOW_HOURS)
    items = feed.get("items") or []
    items = [it for it in items if abs(float(it.get("score") or 0)) >= FLIP_MIN_SCORE]
    if not items:
        return []

    alerts: list[NewsFlipAlert] = []
    for pos in open_positions:
        opt_sym = pos.get("symbol")
        held_side = pos.get("side")
        if not opt_sym or held_side not in ("CE", "PE"):
            continue
        underlying = _extract_underlying(opt_sym)
        if not underlying:
            continue

        conflicts: list[NewsFlipConflict] = []
        for it in items:
            text = f"{it.get('title', '')} {it.get('summary', '')}"
            cands = symbol_map.extract_candidates(text, float(it.get("score") or 0))
            for c in cands:
                if c["symbol"] != underlying or c["side"] == held_side:
                    continue
                conflicts.append(NewsFlipConflict(
                    title=it.get("title"),
                    source=it.get("source"),
                    score=float(it.get("score") or 0),
                    link=it.get("link"),
                    published=it.get("published"),
                    newsSide=c["side"],
                ))
                break

        if not conflicts:
            continue

        # De-dupe identical titles, keep the strongest score per title.
        seen: dict[str, NewsFlipConflict] = {}
        for c in conflicts:
            key = (c.title or "")[:80]
            if key not in seen or abs(c.score) > abs(seen[key].score):
                seen[key] = c
        top_conflicts = sorted(seen.values(), key=lambda x: -abs(x.score))[:3]
        max_score = max(abs(c.score) for c in top_conflicts)

        alerts.append(NewsFlipAlert(
            symbol=opt_sym,
            underlying=underlying,
            heldSide=held_side,
            qty=pos.get("qty"),
            unrealised=pos.get("unrealised"),
            severity="high" if max_score >= 4 else "medium",
            conflicts=top_conflicts,
            suggestion=(
                f"Counter-direction news on {underlying} — "
                f"consider tightening SL or exiting the {held_side} leg."
            ),
            detectedAt=datetime.now(timezone.utc).isoformat(),
        ))

    if alerts:
        log.info("news_flip_alerts", uid=uid, count=len(alerts),
                 symbols=[a.underlying for a in alerts])
    return alerts
