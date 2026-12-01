"""Samco reco reports — proxy + shaper for the recows.example.invalid service.

The upstream endpoint returns a "tabular" payload: dataList[0] is the
header row, dataList[1:] are data rows. We re-shape it into a list of
objects with snake_case keys + numeric coercion so the frontend can
just `.map(c => …)` without parallel-array indexing.

Upstream is currently public + CORS-open, but we proxy through this
backend so adding caching / auth / log inspection stays single-place
if the upstream contract ever tightens.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import structlog

log = structlog.get_logger("samco-reports")

UPSTREAM_URL = (
    "https://recows.example.invalid/reco/report/getReport/"
    "getAllRecoStatsByCategoryAndStrategy"
)

# Map upstream header labels → snake_case keys. Hardcoded (not auto-
# kebab-cased) so a single relabel upstream surfaces here as a key
# error instead of silently producing a different key.
_HEADER_TO_KEY: dict[str, str] = {
    "id": "id",
    "Category Name": "category_name",
    "strategy_id": "strategy_id",
    "Total Recos": "total_recos",
    "Open Recos": "open_recos",
    "Closed Recos": "closed_recos",
    "Total Profit Recos": "total_profit_recos",
    "Total Loss Recos": "total_loss_recos",
    "Win Rate %": "win_rate_pct",
    "Average Gains %": "average_gains_pct",
    "Annualized Average Gains %": "annualized_average_gains_pct",
    "Average Holding Period": "average_holding_period",
    "Open Profit Recos": "open_profit_recos",
    "Open Loss Recos": "open_loss_recos",
    "Closed Profit Recos": "closed_profit_recos",
    "Closed Loss Recos": "closed_loss_recos",
    "Total Avg Profit Recos": "total_avg_profit_pct",
    "Total Avg Loss Recos": "total_avg_loss_pct",
    "Open Avg Profit Recos": "open_avg_profit_pct",
    "Open Avg Loss Recos": "open_avg_loss_pct",
    "Closed Avg Profit Recos": "closed_avg_profit_pct",
    "Closed Avg Loss Recos": "closed_avg_loss_pct",
}

# Which keys are integer counts vs decimal percentages. Anything not
# listed stays a string (defensive against new columns).
_INT_KEYS = {
    "id", "strategy_id",
    "total_recos", "open_recos", "closed_recos",
    "total_profit_recos", "total_loss_recos",
    "open_profit_recos", "open_loss_recos",
    "closed_profit_recos", "closed_loss_recos",
}
_FLOAT_KEYS = {
    "win_rate_pct", "average_gains_pct", "annualized_average_gains_pct",
    "average_holding_period",
    "total_avg_profit_pct", "total_avg_loss_pct",
    "open_avg_profit_pct", "open_avg_loss_pct",
    "closed_avg_profit_pct", "closed_avg_loss_pct",
}


def _coerce(key: str, raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    try:
        if key in _INT_KEYS:
            return int(float(raw))
        if key in _FLOAT_KEYS:
            return float(raw)
    except (TypeError, ValueError):
        return None
    return raw


def _shape(data_list: list[list[Any]]) -> list[dict[str, Any]]:
    """dataList[0] = headers, dataList[1:] = rows → list[dict]."""
    if not data_list or not isinstance(data_list[0], list):
        return []
    headers = data_list[0]
    keys = [_HEADER_TO_KEY.get(h, h) for h in headers]
    out: list[dict[str, Any]] = []
    for row in data_list[1:]:
        obj: dict[str, Any] = {}
        for i, k in enumerate(keys):
            obj[k] = _coerce(k, row[i] if i < len(row) else None)
        out.append(obj)
    return out


def _default_window(days_back: int) -> tuple[str, str]:
    """Return (startDate, endDate) strings in the upstream's format
    'YYYY-MM-DD HH:MM:SS' — startDate at 00:00:00 days_back ago, end at
    yesterday 23:59:59 so the window is closed-bar and comparable run-
    to-run. days_back=7 reproduces the example payload."""
    today = datetime.now(timezone.utc).date()
    end = today - timedelta(days=1)
    start = end - timedelta(days=max(0, days_back - 1))
    return (
        f"{start.isoformat()} 00:00:00",
        f"{end.isoformat()} 23:59:59",
    )


async def get_reco_category_stats(*,
                                   days_back: int = 7,
                                   page_no: int = 0,
                                   page_size: int = 10,
                                   ) -> dict[str, Any]:
    start_date, end_date = _default_window(days_back)
    body = {
        "startDate": start_date,
        "endDate": end_date,
        "pageNo": page_no,
        "pageSize": page_size,
    }

    try:
        from app.utils.external_log import make_logged_client
        async with make_logged_client("recows", timeout=15.0) as cx:
            resp = await cx.post(UPSTREAM_URL, json=body)
        resp.raise_for_status()
        payload = resp.json()
    except httpx.HTTPError as e:
        log.warning("recows_fetch_failed", err=str(e),
                    start=start_date, end=end_date)
        return {
            "ok": False, "error": str(e),
            "categories": [], "rowCnt": 0,
            "window": {"startDate": start_date, "endDate": end_date},
        }

    categories = _shape(payload.get("dataList") or [])
    return {
        "ok": True,
        "categories": categories,
        "rowCnt": int(payload.get("rowCnt") or len(categories)),
        "window": {"startDate": start_date, "endDate": end_date},
        "upstreamTimestamp": payload.get("currentTimeStamp"),
    }
