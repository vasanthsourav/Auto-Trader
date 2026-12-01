"""Live-sleeve settings + goals — SEPARATE from the paper `profile`.

Per-user, isolated. Tight-cap defaults for the first real-money period. The
`enabled` flag is the per-user kill switch (default OFF) — the sleeve places no
real order for a user until they explicitly turn it on.
"""
from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("live_settings")

_DDL = """
CREATE TABLE IF NOT EXISTS live_settings (
  user_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  enabled TINYINT NOT NULL DEFAULT 0,              -- per-user kill switch
  per_trade_risk_inr DECIMAL(12,2) NOT NULL DEFAULT 2000,
  max_orders_per_day INT NOT NULL DEFAULT 5,
  day_loss_cap_inr DECIMAL(12,2) NOT NULL DEFAULT 3000,
  day_profit_lock_inr DECIMAL(12,2) NULL,          -- optional bank-and-stop
  goal_target_inr DECIMAL(14,2) NULL,              -- separate LIVE goal
  fund_segment VARCHAR(16) NOT NULL DEFAULT 'EQUITY',
  max_consecutive_losses INT NOT NULL DEFAULT 3,   -- circuit breaker (0 = off)
  fixed_lots INT NOT NULL DEFAULT 1,               -- fixed live lots/trade (0 = risk-based sizing)
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False

# Tight-cap defaults (first real-money period). All overridable per-user.
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "perTradeRiskInr": 2000.0,
    "maxOrdersPerDay": 5,
    "dayLossCapInr": 3000.0,
    "dayProfitLockInr": None,
    "goalTargetInr": None,
    "fundSegment": "EQUITY",
    "maxConsecutiveLosses": 3,        # halt new entries after N losses in a row (0 = off)
    "requireApproval": False,         # phone-approve each real order before it fires
    "fixedLots": 1,                   # buy exactly N lots/live-trade (default 1); 0 = risk-based
    # LIVE-owned segment switches — independent of the paper profile.
    "enableIndexOptions": False,
    "enableStockOptions": True,
    "enableMcx": False,
    # LIVE-owned risk envelope + conviction bars (full parity 2026-07-21).
    # None ⇒ inherit the paper Goal profile for that field.
    "slPct": None,
    "targetPct": None,
    "trailActivatePct": None,
    "trailBufferPct": None,
    "trailFloorPct": None,
    "indexThreshold": None,
    "stockThreshold": None,
    "mcxThreshold": None,
    # Per-segment daily trade caps. None = unlimited for that segment (the pooled
    # maxOrdersPerDay still applies). See the migration note above.
    "maxIndexTradesPerDay": None,
    "maxStockTradesPerDay": None,
    "maxMcxTradesPerDay": None,
}


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        # Additive migrations (2026-07-08) — the table predates these columns.
        for ddl in (
            "ALTER TABLE live_settings ADD COLUMN max_consecutive_losses INT NOT NULL DEFAULT 3",
            "ALTER TABLE live_settings ADD COLUMN require_approval TINYINT NOT NULL DEFAULT 0",
            "ALTER TABLE live_settings ADD COLUMN fixed_lots INT NOT NULL DEFAULT 1",
            # LIVE-OWNED segment switches (2026-07-17). Real money must NOT follow
            # the paper profile's enable flags — a paper experiment ("enable all
            # segments") once flipped index ON for real money and the auto-trader
            # bought a FINNIFTY the user had disabled. Safe live defaults: stock
            # ON, index + MCX OFF.
            "ALTER TABLE live_settings ADD COLUMN enable_index_options TINYINT NOT NULL DEFAULT 0",
            "ALTER TABLE live_settings ADD COLUMN enable_stock_options TINYINT NOT NULL DEFAULT 1",
            "ALTER TABLE live_settings ADD COLUMN enable_mcx TINYINT NOT NULL DEFAULT 0",
            # LIVE-OWNED risk envelope + conviction bars (2026-07-21, full parity).
            # All NULLABLE: NULL = inherit the paper Goal profile (identical
            # behaviour until the user sets a live value), so the live engine's
            # stops/targets/thresholds never change silently.
            "ALTER TABLE live_settings ADD COLUMN sl_pct DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN target_pct DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN trail_activate_pct DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN trail_buffer_pct DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN trail_floor_pct DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN index_threshold DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN stock_threshold DECIMAL(6,2) NULL",
            "ALTER TABLE live_settings ADD COLUMN mcx_threshold DECIMAL(6,2) NULL",
            # PER-SEGMENT daily trade caps (2026-08-03). max_orders_per_day is a
            # single pooled budget, so whichever segment fires first can consume
            # the whole day's capacity — on a trending morning the index sleeve
            # takes every slot and stock/MCX never get a look in. These cap each
            # segment independently and are checked IN ADDITION to the pooled cap,
            # so the pooled number stays the hard ceiling.
            # NULL = no per-segment limit (pooled cap alone applies), which is the
            # pre-existing behaviour — so this changes nothing until it is set.
            "ALTER TABLE live_settings ADD COLUMN max_index_trades_per_day INT NULL",
            "ALTER TABLE live_settings ADD COLUMN max_stock_trades_per_day INT NULL",
            "ALTER TABLE live_settings ADD COLUMN max_mcx_trades_per_day INT NULL",
        ):
            try:
                await db.execute(ddl)
            except Exception:  # noqa: BLE001 — already exists
                pass
        _ready = True


def _inull(v: Any) -> int | None:
    """INT/None column → int or None (None ⇒ no per-segment cap)."""
    return int(v) if v is not None else None


def _fnull(v: Any) -> float | None:
    """DECIMAL/None column → float or None (None ⇒ inherit paper profile)."""
    return float(v) if v is not None else None


async def get(uid: str) -> dict[str, Any]:
    """This user's live settings, with tight defaults for any unset field."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT * FROM live_settings WHERE user_id = :u", {"u": user_id})
    if not row:
        return dict(DEFAULTS)
    return {
        "enabled": bool(row["enabled"]),
        "perTradeRiskInr": float(row["per_trade_risk_inr"]),
        "maxOrdersPerDay": int(row["max_orders_per_day"]),
        "maxIndexTradesPerDay": _inull(row.get("max_index_trades_per_day")),
        "maxStockTradesPerDay": _inull(row.get("max_stock_trades_per_day")),
        "maxMcxTradesPerDay": _inull(row.get("max_mcx_trades_per_day")),
        "dayLossCapInr": float(row["day_loss_cap_inr"]),
        "dayProfitLockInr": (float(row["day_profit_lock_inr"])
                             if row["day_profit_lock_inr"] is not None else None),
        "goalTargetInr": (float(row["goal_target_inr"])
                          if row["goal_target_inr"] is not None else None),
        "fundSegment": row["fund_segment"] or "EQUITY",
        "maxConsecutiveLosses": int(row["max_consecutive_losses"]),
        "requireApproval": bool(row["require_approval"]),
        "fixedLots": (int(row["fixed_lots"]) if row.get("fixed_lots") is not None else 1),
        "enableIndexOptions": (bool(row["enable_index_options"])
                               if row.get("enable_index_options") is not None else False),
        "enableStockOptions": (bool(row["enable_stock_options"])
                               if row.get("enable_stock_options") is not None else True),
        "enableMcx": (bool(row["enable_mcx"]) if row.get("enable_mcx") is not None else False),
        # LIVE-owned risk envelope + bars — None ⇒ inherit paper profile.
        "slPct": _fnull(row.get("sl_pct")),
        "targetPct": _fnull(row.get("target_pct")),
        "trailActivatePct": _fnull(row.get("trail_activate_pct")),
        "trailBufferPct": _fnull(row.get("trail_buffer_pct")),
        "trailFloorPct": _fnull(row.get("trail_floor_pct")),
        "indexThreshold": _fnull(row.get("index_threshold")),
        "stockThreshold": _fnull(row.get("stock_threshold")),
        "mcxThreshold": _fnull(row.get("mcx_threshold")),
    }


def _pct_or_null(v: Any) -> float | None:
    """Live risk-override cast: blank / None / ≤0 ⇒ NULL (inherit paper);
    else the positive float."""
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _cap_or_null(v: Any) -> int | None:
    """Per-segment cap cast: blank / None / negative ⇒ NULL (no segment limit).
    0 is MEANINGFUL and preserved — it disables that segment for the day, which
    is different from "unlimited". A plain int() cast would raise on the null the
    UI sends to clear a cap."""
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    try:
        i = int(float(v))
    except (TypeError, ValueError):
        return None
    return i if i >= 0 else None


_FIELD_MAP = {
    "enabled": ("enabled", lambda v: 1 if v else 0),
    "perTradeRiskInr": ("per_trade_risk_inr", float),
    "maxOrdersPerDay": ("max_orders_per_day", int),
    "maxIndexTradesPerDay": ("max_index_trades_per_day", _cap_or_null),
    "maxStockTradesPerDay": ("max_stock_trades_per_day", _cap_or_null),
    "maxMcxTradesPerDay": ("max_mcx_trades_per_day", _cap_or_null),
    "dayLossCapInr": ("day_loss_cap_inr", float),
    "dayProfitLockInr": ("day_profit_lock_inr", lambda v: None if v is None else float(v)),
    "goalTargetInr": ("goal_target_inr", lambda v: None if v is None else float(v)),
    "fundSegment": ("fund_segment", lambda v: str(v).upper()),
    "maxConsecutiveLosses": ("max_consecutive_losses", lambda v: max(0, int(v))),
    "requireApproval": ("require_approval", lambda v: 1 if v else 0),
    "fixedLots": ("fixed_lots", lambda v: max(0, int(v))),
    "enableIndexOptions": ("enable_index_options", lambda v: 1 if v else 0),
    "enableStockOptions": ("enable_stock_options", lambda v: 1 if v else 0),
    "enableMcx": ("enable_mcx", lambda v: 1 if v else 0),
    # LIVE-owned risk envelope + bars. Empty / None clears the override back to
    # "inherit paper profile"; a positive number pins the live value.
    "slPct": ("sl_pct", _pct_or_null),
    "targetPct": ("target_pct", _pct_or_null),
    "trailActivatePct": ("trail_activate_pct", _pct_or_null),
    "trailBufferPct": ("trail_buffer_pct", _pct_or_null),
    "trailFloorPct": ("trail_floor_pct", _pct_or_null),
    "indexThreshold": ("index_threshold", _pct_or_null),
    "stockThreshold": ("stock_threshold", _pct_or_null),
    "mcxThreshold": ("mcx_threshold", _pct_or_null),
}


async def update(uid: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Upsert the provided fields (camelCase keys); leaves the rest as-is."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    cols, params = [], {"u": user_id}
    for k, v in patch.items():
        if k in _FIELD_MAP:
            col, cast = _FIELD_MAP[k]
            cols.append(col)
            params[col] = cast(v)
    if cols:
        set_ins = ", ".join(cols)
        set_vals = ", ".join(f":{c}" for c in cols)
        set_upd = ", ".join(f"{c}=VALUES({c})" for c in cols)
        await db.execute(
            f"INSERT INTO live_settings (user_id, {set_ins}) "
            f"VALUES (:u, {set_vals}) "
            f"ON DUPLICATE KEY UPDATE {set_upd}, updated_at=NOW()", params)
        log.warning("live_settings_update", uid=uid, fields=list(patch.keys()))
    return await get(uid)


async def is_enabled(uid: str) -> bool:
    """The per-user kill switch — the sleeve does nothing real when False."""
    return (await get(uid))["enabled"]
