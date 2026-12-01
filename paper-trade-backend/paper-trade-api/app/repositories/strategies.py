"""Data-access layer for the strategies framework.

Pure SQL — no business logic. Service callers in
``app/services/strategies.py`` and ``app/services/allocation.py`` own
lifecycle rules + validation. This file just shuttles rows to/from
``strategies`` + ``strategy_signals``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.database import client as db


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _as_utc_iso(v: Any) -> Any:
    """Serialize a TIMESTAMP/DATETIME read back from MySQL as an
    explicit-UTC ISO string. ``fired_at`` and friends are written by
    ``_now()`` (UTC naive); without the ``Z`` suffix the browser parses
    them as local time and shifts the displayed clock by the local
    offset (5.5h for IST), making "5 min ago" look like "6h ago"."""
    if v is None:
        return None
    if isinstance(v, datetime):
        # MySQL returns naive datetimes; the value we wrote was UTC, so
        # attach UTC and emit ISO 8601 with Z.
        d = v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(v)
    # Strings from older code paths land here — append Z so JS parses UTC.
    return s if s.endswith("Z") or "+" in s else s.replace(" ", "T") + "Z"


def _row_to_dict(r: dict[str, Any]) -> dict[str, Any]:
    """Decode JSON columns + coerce decimals to floats. Output matches
    the ``Strategy`` Pydantic schema shape (snake-case keys, since
    that's what the schema names use).

    ``realised_pnl`` / ``unrealised_pnl`` / ``trade_count`` / ``wins`` /
    ``losses`` / ``win_rate_pct`` are LIVE values derived from
    ``paper_trades`` + ``paper_positions`` when the row was fetched by
    ``list_for_user`` / ``get_by_id`` (those add ``live_*`` / count
    aliases via JOIN). If those aliases aren't present, fall back to the
    cached ``strategies.realised_pnl`` / ``unrealised_pnl`` columns —
    but those drift and shouldn't be trusted; the source of truth is
    the trade/position tables.
    """
    rules = {}
    rms_overrides = {}
    if r.get("rules_json"):
        try: rules = json.loads(r["rules_json"])
        except Exception: rules = {}
    if r.get("rms_overrides_json"):
        try: rms_overrides = json.loads(r["rms_overrides_json"])
        except Exception: rms_overrides = {}
    # Live-derived metrics from the JOIN take precedence; cache columns
    # are the fallback for paths that bypass the JOIN.
    realised = (r["live_realised_pnl"] if "live_realised_pnl" in r
                else r.get("realised_pnl") or 0)
    unrealised = (r["live_unrealised_pnl"] if "live_unrealised_pnl" in r
                  else r.get("unrealised_pnl") or 0)
    trades = int(r.get("trade_count") or 0)
    wins = int(r.get("wins") or 0)
    losses = int(r.get("losses") or 0)
    decided = wins + losses
    win_rate = round(wins / decided * 100, 2) if decided else 0.0
    return {
        "id": r["id"],
        "user_id": r["user_id"],
        "name": r["name"],
        "description": r.get("description"),
        "type": r["type"],
        "segment": r["segment"],
        "status": r["status"],
        "allocation_mode": r["allocation_mode"],
        "allocation_value": float(r.get("allocation_value") or 0),
        # Per-strategy total deployment cap (BRD 4.2.3 extension).
        # NULL means "no cap" — only the per-trade allocation_value
        # (in fixed_rupee mode) and the system buying-power gate
        # constrain firing. Set via /api/allocation/{id} {total_budget}.
        "total_budget_inr": (float(r["total_budget_inr"])
                              if r.get("total_budget_inr") is not None else None),
        "current_capital": float(r.get("current_capital") or 0),
        "peak_capital": float(r.get("peak_capital") or 0),
        "realised_pnl": float(realised),
        "unrealised_pnl": float(unrealised),
        "trade_count": trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate,
        "open_positions": int(r.get("open_positions") or 0),
        "max_drawdown_pct": float(r.get("max_drawdown_pct") or 0),
        "dd_baseline_at": r.get("dd_baseline_at"),
        "rules": rules,
        "rms_overrides": rms_overrides,
        "source_prompt": r.get("source_prompt"),
        "llm_version": r.get("llm_version"),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "paused_at": r.get("paused_at"),
        "stopped_at": r.get("stopped_at"),
    }


# Single SELECT that pulls every strategy column plus live roll-ups
# from paper_trades + paper_positions. The cached
# strategies.realised_pnl / unrealised_pnl columns are intentionally
# IGNORED here (kept in the schema only for back-compat); permanent
# fix per the user's "no patches, single source of truth" directive.
_LIST_WITH_LIVE_METRICS_SQL = """
SELECT s.id, s.user_id, s.name, s.description, s.type, s.segment,
       s.status, s.allocation_mode, s.allocation_value, s.total_budget_inr,
       s.current_capital,
       s.peak_capital, s.realised_pnl, s.unrealised_pnl, s.max_drawdown_pct,
       s.dd_baseline_at,
       s.rules_json, s.rms_overrides_json, s.source_prompt, s.llm_version,
       s.created_at, s.updated_at, s.paused_at, s.stopped_at,
       COALESCE(t.realised_pnl,    0) AS live_realised_pnl,
       COALESCE(t.trade_count,     0) AS trade_count,
       COALESCE(t.wins,            0) AS wins,
       COALESCE(t.losses,          0) AS losses,
       COALESCE(p.open_unrealised, 0) AS live_unrealised_pnl,
       COALESCE(p.open_n,          0) AS open_positions
  FROM strategies s
  LEFT JOIN (
        SELECT strategy_id,
               SUM(pnl)                                   AS realised_pnl,
               COUNT(*)                                   AS trade_count,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END)   AS wins,
               SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END)   AS losses
          FROM paper_trades
         WHERE strategy_id IS NOT NULL
         GROUP BY strategy_id
       ) t ON t.strategy_id = s.id
  LEFT JOIN (
        SELECT strategy_id,
               SUM(unrealised) AS open_unrealised,
               COUNT(*)        AS open_n
          FROM paper_positions
         WHERE status = 'OPEN' AND strategy_id IS NOT NULL
         GROUP BY strategy_id
       ) p ON p.strategy_id = s.id
"""


async def list_for_user(user_id: int,
                        status: str | None = None,
                        include_deleted: bool = False) -> list[dict[str, Any]]:
    sql = _LIST_WITH_LIVE_METRICS_SQL + " WHERE s.user_id = :u"
    params: dict[str, Any] = {"u": user_id}
    if status:
        sql += " AND s.status = :s"
        params["s"] = status
    elif not include_deleted:
        # Soft-deleted rows stay in the table (so historical backtests +
        # audit links keep resolving) but are hidden from the default
        # listing. Pass include_deleted=True for admin / recovery paths.
        sql += " AND s.status != 'deleted'"
    sql += " ORDER BY s.id"
    rows = await db.query(sql, params)
    return [_row_to_dict(r) for r in rows]


async def get_by_id(strategy_id: int) -> dict[str, Any] | None:
    rows = await db.query(
        _LIST_WITH_LIVE_METRICS_SQL + " WHERE s.id = :id",
        {"id": strategy_id})
    return _row_to_dict(rows[0]) if rows else None


async def get_by_name(user_id: int, name: str) -> dict[str, Any] | None:
    rows = await db.query(
        _LIST_WITH_LIVE_METRICS_SQL + " WHERE s.user_id = :u AND s.name = :n LIMIT 1",
        {"u": user_id, "n": name})
    return _row_to_dict(rows[0]) if rows else None


async def create(user_id: int, fields: dict[str, Any]) -> int:
    """Insert a new strategy row. Returns the new id."""
    now = _now()
    return await db.insert(
        """INSERT INTO strategies
             (user_id, name, description, type, segment, status,
              allocation_mode, allocation_value, current_capital,
              peak_capital, realised_pnl, unrealised_pnl, max_drawdown_pct,
              rules_json, rms_overrides_json, source_prompt, llm_version,
              created_at, updated_at)
           VALUES (:u, :n, :d, :t, :seg, :st, :am, :av, 0, 0, 0, 0, 0,
                   :rj, :ro, :sp, :lv, :now, :now)""",
        {
            "u": user_id,
            "n": fields["name"],
            "d": fields.get("description"),
            "t": fields.get("type", "manual"),
            "seg": fields.get("segment", "FNO"),
            "st": fields.get("status", "active"),
            "am": fields.get("allocation_mode", "percent"),
            "av": float(fields.get("allocation_value") or 0),
            "rj": json.dumps(fields.get("rules") or {}),
            "ro": json.dumps(fields.get("rms_overrides") or {}),
            "sp": fields.get("source_prompt"),
            "lv": fields.get("llm_version"),
            "now": now,
        },
    )


async def patch(strategy_id: int, fields: dict[str, Any]) -> None:
    """Partial update. Keys not in ``fields`` are untouched. JSON-typed
    fields ('rules', 'rms_overrides') are serialised on write."""
    if not fields:
        return
    sets: list[str] = []
    params: dict[str, Any] = {"id": strategy_id, "now": _now()}
    column_map = {
        "name": "name", "description": "description",
        "type": "type", "segment": "segment", "status": "status",
        "allocation_mode": "allocation_mode",
        "allocation_value": "allocation_value",
        "total_budget_inr": "total_budget_inr",
        "current_capital": "current_capital",
        "peak_capital": "peak_capital",
        "realised_pnl": "realised_pnl",
        "unrealised_pnl": "unrealised_pnl",
        "max_drawdown_pct": "max_drawdown_pct",
        "dd_baseline_at": "dd_baseline_at",
        "source_prompt": "source_prompt", "llm_version": "llm_version",
        "paused_at": "paused_at", "stopped_at": "stopped_at",
    }
    for k, v in fields.items():
        if k in column_map:
            sets.append(f"{column_map[k]} = :{k}")
            params[k] = v
        elif k == "rules":
            sets.append("rules_json = :rules_json")
            params["rules_json"] = json.dumps(v or {})
        elif k == "rms_overrides":
            sets.append("rms_overrides_json = :rms_overrides_json")
            params["rms_overrides_json"] = json.dumps(v or {})
    if not sets:
        return
    sets.append("updated_at = :now")
    await db.execute(
        f"UPDATE strategies SET {', '.join(sets)} WHERE id = :id", params)


# ── Strategy signals (per-strategy decision log) ───────────────────────


async def record_signal_decision(
    *, strategy_id: int, user_id: int, signal_id: int | None,
    symbol: str, side: str, conviction_pct: float | None,
    decision: str, reason_code: str | None = None,
    reason_text: str | None = None,
    resulting_trade_id: int | None = None,
) -> None:
    await db.execute(
        """INSERT INTO strategy_signals
             (strategy_id, user_id, signal_id, symbol, side, conviction_pct,
              decision, reason_code, reason_text, resulting_trade_id, fired_at)
           VALUES (:sid, :uid, :sigid, :sym, :side, :conv,
                   :dec, :rc, :rt, :rtid, :now)""",
        {
            "sid": strategy_id, "uid": user_id, "sigid": signal_id,
            "sym": symbol, "side": side, "conv": conviction_pct,
            "dec": decision, "rc": reason_code,
            "rt": (reason_text[:500] if reason_text else None),
            "rtid": resulting_trade_id, "now": _now(),
        },
    )


async def recent_pending_signals(strategy_id: int, *,
                                  min_conviction: float = 70.0,
                                  lookback_minutes: int = 30,
                                  limit: int = 20) -> list[dict[str, Any]]:
    """Signals that met the conviction bar but DIDN'T fire — the
    "setup detected but not entered" view from BRD 4.2.4. Used by the
    strategy detail page's Pending-Signal Alert panel."""
    rows = await db.query(
        """SELECT * FROM strategy_signals
            WHERE strategy_id = :sid
              AND decision IN ('skipped', 'pending_confirmation', 'rejected')
              AND COALESCE(conviction_pct, 0) >= :mc
              AND fired_at > DATE_SUB(UTC_TIMESTAMP(), INTERVAL :w MINUTE)
            ORDER BY fired_at DESC LIMIT :lim""",
        {"sid": strategy_id, "mc": float(min_conviction),
         "w": int(lookback_minutes), "lim": int(limit)},
    )
    return [{
        "id": r["id"],
        "symbol": r["symbol"], "side": r["side"],
        "conviction_pct": float(r["conviction_pct"]) if r.get("conviction_pct") else None,
        "decision": r["decision"],
        "reason_code": r.get("reason_code"),
        "reason_text": r.get("reason_text"),
        "fired_at": _as_utc_iso(r["fired_at"]),
    } for r in rows]


async def recent_signal_decisions(strategy_id: int,
                                    limit: int = 100,
                                    decision: str | None = None) -> list[dict[str, Any]]:
    if decision:
        rows = await db.query(
            """SELECT * FROM strategy_signals
               WHERE strategy_id = :sid AND decision = :dec
               ORDER BY fired_at DESC LIMIT :lim""",
            {"sid": strategy_id, "dec": decision, "lim": int(limit)},
        )
    else:
        rows = await db.query(
            """SELECT * FROM strategy_signals
               WHERE strategy_id = :sid
               ORDER BY fired_at DESC LIMIT :lim""",
            {"sid": strategy_id, "lim": int(limit)},
        )
    return [{
        "id": r["id"],
        "strategy_id": r["strategy_id"],
        "signal_id": r.get("signal_id"),
        "symbol": r["symbol"], "side": r["side"],
        "conviction_pct": float(r["conviction_pct"]) if r.get("conviction_pct") is not None else None,
        "decision": r["decision"],
        "reason_code": r.get("reason_code"),
        "reason_text": r.get("reason_text"),
        "resulting_trade_id": r.get("resulting_trade_id"),
        "fired_at": _as_utc_iso(r["fired_at"]),
    } for r in rows]
