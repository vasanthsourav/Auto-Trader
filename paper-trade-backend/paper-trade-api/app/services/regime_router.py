"""Regime router (2026-07-20) — route trades to the regime that suits them.

The core strategy is *bounce* (mean-reversion / counter-trend). That bleeds when
the market trends, which is exactly the 23%-win-rate leak. This router tags each
candidate as **with-trend**, **counter-trend**, or **range** given the live
regime, so we can (a) show it, (b) SHADOW-measure whether trend-aligned entries
actually win more, and (c) — once proven — make it a hard gate.

SHADOW-FIRST: this only tags and records. It blocks nothing until the report
(`report(uid)`) shows aligned entries beat counter-trend ones over a real sample.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("regime-router")

_INDEX = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY", "BANKEX"}

_DDL = """
CREATE TABLE IF NOT EXISTS regime_shadow (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL,
  trade_id VARCHAR(64),
  symbol VARCHAR(40),
  side VARCHAR(4),
  regime VARCHAR(16),
  alignment VARCHAR(12),
  trend_pct DECIMAL(6,2),
  fired_at DATETIME NOT NULL,
  INDEX idx_user_fired (user_id, fired_at),
  INDEX idx_trade (trade_id)
)
"""


def align(side: str | None, regime: str) -> tuple[str, str]:
    """(alignment, reason) for a CE/PE trade under `regime`.
    alignment ∈ {with_trend, counter_trend, range, neutral}."""
    s = (side or "").upper()
    if regime == "TRENDING_UP":
        return ("with_trend", "with the uptrend") if s == "CE" else ("counter_trend", "fighting the uptrend")
    if regime == "TRENDING_DOWN":
        return ("with_trend", "with the downtrend") if s == "PE" else ("counter_trend", "fighting the downtrend")
    if regime in ("RANGE", "MIXED"):
        return "range", "range-bound — mean-reversion fits"
    if regime == "VOLATILE":
        return "neutral", "volatile — be selective"
    return "neutral", "regime unknown"


async def current() -> dict[str, Any]:
    """The live regime classification (cached 60s in the regime module)."""
    try:
        from app.services import regime as _regime
        return await _regime.classify()
    except Exception as e:  # noqa: BLE001
        log.info("regime_classify_failed", err=str(e)[:80])
        return {"regime": "UNKNOWN", "trend_pct": 0.0, "confidence": 0}


async def verdict(symbol: str, side: str, cls: dict[str, Any] | None = None) -> dict[str, Any]:
    cls = cls or await current()
    reg = cls.get("regime", "UNKNOWN")
    a, reason = align(side, reg)
    return {"regime": reg, "trendPct": cls.get("trend_pct"), "alignment": a, "reason": reason}


async def _ensure_schema() -> None:
    await db.execute(_DDL, {})


async def record(uid: str, trade_id: str | None, symbol: str, side: str,
                 cls: dict[str, Any] | None = None) -> None:
    """Log a fired trade's regime alignment for later win-rate scoring. Best-effort."""
    try:
        from app.repositories import users as users_data
        cls = cls or await current()
        reg = cls.get("regime", "UNKNOWN")
        a, _ = align(side, reg)
        await _ensure_schema()
        user_id = await users_data.ensure_user(uid)
        await db.execute(
            "INSERT INTO regime_shadow (user_id, trade_id, symbol, side, regime, "
            "alignment, trend_pct, fired_at) VALUES (:u,:tid,:sym,:sd,:rg,:al,:tp,:ts)",
            {"u": user_id, "tid": (trade_id or "")[:64], "sym": (symbol or "")[:40],
             "sd": (side or "")[:4], "rg": reg[:16], "al": a[:12],
             "tp": float(cls.get("trend_pct") or 0),
             "ts": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")})
    except Exception as e:  # noqa: BLE001
        log.info("regime_record_failed", err=str(e)[:80])


async def report(uid: str) -> dict[str, Any]:
    """Win rate + expectancy by alignment, joining shadow rows to trade outcomes.
    The proof gate: does trading WITH the trend beat fighting it?"""
    try:
        await _ensure_schema()
        rows = await db.query(
            "SELECT s.alignment, s.regime, t.pnl FROM regime_shadow s "
            "JOIN users u ON u.id=s.user_id "
            "LEFT JOIN paper_trades t ON t.id = s.trade_id AND t.user_id = s.user_id "
            "WHERE u.samco_uid=:u AND t.pnl IS NOT NULL", {"u": uid})
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:100], "buckets": {}}
    buckets: dict[str, dict[str, Any]] = {}
    for r in rows:
        a = r.get("alignment") or "neutral"
        b = buckets.setdefault(a, {"n": 0, "wins": 0, "pnl": 0.0})
        pnl = float(r["pnl"])
        b["n"] += 1
        b["wins"] += 1 if pnl > 0 else 0
        b["pnl"] += pnl
    for a, b in buckets.items():
        b["winRate"] = round(b["wins"] / b["n"] * 100, 1) if b["n"] else 0
        b["expectancy"] = round(b["pnl"] / b["n"], 0) if b["n"] else 0
    wt = buckets.get("with_trend", {})
    ct = buckets.get("counter_trend", {})
    verdict_txt = "insufficient data"
    if wt.get("n", 0) >= 5 and ct.get("n", 0) >= 5:
        verdict_txt = ("with-trend wins more — routing helps"
                       if wt.get("winRate", 0) > ct.get("winRate", 0) + 5
                       else "no clear edge from trend-alignment yet")
    return {"buckets": buckets, "verdict": verdict_txt,
            "sample": sum(b["n"] for b in buckets.values())}
