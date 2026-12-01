"""Model-training pipeline foundation (2026-07-13).

The system already collects the raw material for a real predictive model — every
closed trade carries its decision-time features (raw_json) and its outcome
(pnl). This turns that into (1) a clean LABELED DATASET for offline training and
(2) an offline FEATURE-IMPORTANCE report: win-rate + expectancy sliced by each
feature, ranked by how far it deviates from the base rate. That report is the
first, dependency-free "model" — it says which setups/regimes/times/underlyings
actually predict wins — and it's the export a heavier model (logistic reg /
gradient boosting) would train on next. No new capture hooks, no ML deps.
"""

from __future__ import annotations

import json
from statistics import mean
from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("model_pipeline")


def _hour_bucket(t: Any) -> str:
    try:
        h = t.hour
    except Exception:  # noqa: BLE001
        return "?"
    if h < 10:
        return "open(9-10)"
    if h < 12:
        return "morning(10-12)"
    if h < 14:
        return "lunch(12-14)"
    if h < 16:
        return "afternoon(14-16)"
    return "mcx-evening(16+)"


def _conv_bucket(c: Any) -> str:
    try:
        c = float(c)
    except (TypeError, ValueError):
        return "?"
    return "100" if c >= 99 else "80-99" if c >= 80 else "60-80" if c >= 60 else "<60"


def _features(row: dict[str, Any]) -> dict[str, Any]:
    """Decision-time features for one closed trade, from columns + raw_json."""
    raw: dict[str, Any] = {}
    try:
        raw = json.loads(row.get("raw_json") or "{}") or {}
    except Exception:  # noqa: BLE001
        raw = {}
    sym = str(row.get("symbol") or "")
    seg = "MCX" if (str(row.get("exchange") or "").upper() == "MCX"
                    or sym.upper().endswith("_MFO")) else "FNO"
    und = (raw.get("underlying") or raw.get("name") or sym.split(" ")[0]).upper()
    side = (row.get("side") or raw.get("side") or "").upper()
    return {
        "segment": seg,
        "underlying": und,
        "side": side if side in ("CE", "PE") else (raw.get("side") or "?"),
        "setup": (raw.get("setup") or raw.get("factor") or raw.get("strategy") or "?"),
        "regime": (raw.get("regime") or "?"),
        "convBucket": _conv_bucket(raw.get("conviction")),
        "hourBucket": _hour_bucket(row.get("entry_time")),
        "exitReason": row.get("exit_reason") or "?",
    }


async def build_dataset(uid: str, limit: int = 5000) -> list[dict[str, Any]]:
    """Labeled samples: {features..., win, pnl}. The training export."""
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT symbol, exchange, side, entry_time, exit_reason, pnl, raw_json
           FROM paper_trades WHERE user_id = :u AND pnl IS NOT NULL
             AND excluded_from_learning = 0
           ORDER BY exit_time DESC LIMIT :n""", {"u": user_id, "n": int(limit)})
    out = []
    for r in rows:
        pnl = float(r["pnl"] or 0)
        out.append({**_features(r), "win": 1 if pnl > 0 else 0, "pnl": round(pnl, 2)})
    return out


async def feature_report(uid: str, min_n: int = 8) -> dict[str, Any]:
    """Offline eval — win-rate + expectancy by each feature value, ranked by
    deviation from the base rate. The dependency-free 'which features predict
    wins' model."""
    data = await build_dataset(uid)
    n = len(data)
    if not n:
        return {"samples": 0, "features": {}}
    base_wr = 100.0 * sum(d["win"] for d in data) / n

    features = ["segment", "underlying", "side", "setup", "regime",
                "convBucket", "hourBucket", "exitReason"]
    report: dict[str, Any] = {}
    for f in features:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for d in data:
            buckets.setdefault(str(d[f]), []).append(d)
        rows = []
        for val, items in buckets.items():
            if len(items) < min_n:
                continue
            wr = 100.0 * sum(i["win"] for i in items) / len(items)
            rows.append({
                "value": val, "n": len(items),
                "winRate": round(wr, 1),
                "edgeVsBase": round(wr - base_wr, 1),
                "avgPnl": round(mean(i["pnl"] for i in items), 0),
                "totalPnl": round(sum(i["pnl"] for i in items), 0),
            })
        rows.sort(key=lambda x: -abs(x["edgeVsBase"]))
        if rows:
            report[f] = rows
    return {"samples": n, "baseWinRatePct": round(base_wr, 1), "features": report}
