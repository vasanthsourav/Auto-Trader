"""Per-segment trade preferences (2026-07-16) — the user sets their OWN SL%,
target%, and lot size for each trade type (MCX / index option / stock option),
so trades match their mindset. Shared by BOTH paper and live: `resolve(uid,
segment)` is the single read the entry/exit paths call, falling back to the
user's global Goal settings (slPct/targetPct) when a segment isn't customised.
"""

from __future__ import annotations

from typing import Any

import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("segment_prefs")

# The three trade types the user tunes independently.
SEGMENTS = ("MCX", "INDEX", "STOCK")

# Sensible defaults when neither a segment pref nor a profile value exists.
_DEFAULT_SL_PCT = 20.0
_DEFAULT_TARGET_PCT = 30.0
_DEFAULT_LOTS = 1

# Trailing is DERIVED from this segment's own SL/target (2026-07-16) instead of
# being three more constants the user must keep in sync by hand.
#
# Fixed trail numbers go incoherent the moment the envelope is retuned: with
# target 15% a 20% arm can NEVER fire (the target hits first), so the trailing
# target silently never happens — the trade just caps at target. And a floor
# above the arm makes the stop land ABOVE the price the instant it arms → an
# immediate exit. Expressing the trail as ratios of SL/target keeps
# floor < arm < target true by construction, whatever the user sets.
_TRAIL_ARM_OF_TARGET = 0.6      # arm once ~60% of the way to target
_TRAIL_BUF_OF_SL = 0.4          # sit this fraction of the STOP distance under the peak
_TRAIL_FLOOR_OF_TARGET = 0.3    # lock ~30% of target once armed


def _clamp_trail(arm: float, buf: float, flr: float,
                 sl: float, tgt: float) -> tuple[float, float, float]:
    """Enforce the invariants no matter where the numbers came from.

    arm  < target  — else the target fires first and the trail is dead code.
    floor < arm    — else, the moment it arms, stop > price ⇒ instant square-off.
    buffer <= SL   — a trail looser than the hard stop would never be reached.
    """
    arm = max(0.5, min(float(arm), tgt * 0.9))
    flr = max(0.1, min(float(flr), arm * 0.8))
    buf = max(0.5, min(float(buf), sl))
    return round(arm, 2), round(buf, 2), round(flr, 2)


def _derive_trail(sl: float, tgt: float) -> tuple[float, float, float]:
    """Trail that tracks the user's own SL/target (e.g. SL 10 / target 15 →
    arm 9 / buffer 4 / floor 4.5, instead of a 20% arm that can never fire)."""
    return _clamp_trail(tgt * _TRAIL_ARM_OF_TARGET, sl * _TRAIL_BUF_OF_SL,
                        tgt * _TRAIL_FLOOR_OF_TARGET, sl, tgt)

_DDL = """
CREATE TABLE IF NOT EXISTS segment_prefs (
  user_id    BIGINT UNSIGNED NOT NULL,
  segment    VARCHAR(16) NOT NULL,          -- MCX | INDEX | STOCK
  sl_pct     DECIMAL(6,2) NULL,
  target_pct DECIMAL(6,2) NULL,
  lots       INT NULL,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, segment)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
# Added after the table shipped — MySQL has no "ADD COLUMN IF NOT EXISTS", so
# each is tried and its duplicate-column error ignored.
_TRAIL_COLS = (
    ("trail_activate_pct", "DECIMAL(6,2) NULL"),
    ("trail_buffer_pct", "DECIMAL(6,2) NULL"),
    ("trail_floor_pct", "DECIMAL(6,2) NULL"),
)
_ready = False


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        for col, spec in _TRAIL_COLS:
            try:
                await db.execute(f"ALTER TABLE segment_prefs ADD COLUMN {col} {spec}")
                log.info("segment_prefs_column_added", column=col)
            except Exception:  # noqa: BLE001 — already exists (1060); fine
                pass
        _ready = True


# Index underlyings — mirrors entry._INDEX_SET (kept here so this module has no
# import cycle back into entry).
_INDEX_UNDERLYINGS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"}


def classify(*, symbol: str = "", exchange: str = "", segment: str = "",
             underlying: str = "") -> str:
    """MCX | INDEX | STOCK for a trade, from whatever identifiers we have.

    MCX wins on segment/exchange/_MFO token; otherwise the underlying decides
    index vs single-stock. Token symbols resolve via ScripMaster."""
    seg = (segment or "").upper()
    exc = (exchange or "").upper()
    sym = (symbol or "").upper()
    if seg == "MCX" or exc == "MCX" or sym.endswith("_MFO"):
        return "MCX"
    und = (underlying or "").upper()
    if not und and sym:
        try:      # token → ScripMaster name, or human prefix (CONCORJUL…→CONCOR)
            from app.services.reversal_shadow import _underlying_of
            und = (_underlying_of(sym, None) or "").upper()
        except Exception:  # noqa: BLE001
            und = ""
    if und in _INDEX_UNDERLYINGS:
        return "INDEX"
    return "STOCK"


def _norm_segment(seg: str | None) -> str:
    """Map a candidate's raw segment/underlying into one of the three buckets."""
    s = (seg or "").strip().upper()
    if s in SEGMENTS:
        return s
    if s == "MCX":
        return "MCX"
    if s in ("INDEX", "IDX", "FNO_INDEX"):
        return "INDEX"
    return "STOCK"


async def resolve(uid: str, segment: str) -> dict[str, Any]:
    """The effective {slPct, targetPct, lots, trail*} for this user + segment.

    Segment pref wins; else the user's global Goal profile; else the per-segment
    defaults. This is the ONE call entry/exit paths make."""
    await _ensure()
    seg = _norm_segment(segment)
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT sl_pct, target_pct, lots, trail_activate_pct, trail_buffer_pct, "
        "trail_floor_pct FROM segment_prefs WHERE user_id=:u AND segment=:s",
        {"u": user_id, "s": seg})
    profile = await users_data.get_profile(uid) or {}

    def _num(v: Any) -> float | None:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    sl = _num((row or {}).get("sl_pct")) or _num(profile.get("slPct")) or _DEFAULT_SL_PCT
    tgt = _num((row or {}).get("target_pct")) or _num(profile.get("targetPct")) or _DEFAULT_TARGET_PCT
    lots_v = (row or {}).get("lots")
    lots = int(lots_v) if lots_v not in (None, "", 0) else _DEFAULT_LOTS

    # Trailing:
    #   1. what the user typed for THIS segment (explicit intent wins),
    #   2. else DERIVED from this segment's own SL/target — always.
    # The global Goal trail is deliberately NOT consulted here (2026-07-16, user
    # directive "depending upon the sl and target the trail should be altered"):
    # mixing the two meant two segments with an IDENTICAL 15/25 envelope showed
    # different trails purely because one happened to have a saved row. A global
    # 20% arm also silently dies against a 15% target. Derivation keeps the trail
    # coherent with whatever envelope is in force; the invariants are enforced
    # regardless of source.
    d_act, d_buf, d_flr = _derive_trail(float(sl), float(tgt))
    act = _num((row or {}).get("trail_activate_pct")) or d_act
    buf = _num((row or {}).get("trail_buffer_pct")) or d_buf
    flr = _num((row or {}).get("trail_floor_pct")) or d_flr
    act, buf, flr = _clamp_trail(act, buf, flr, float(sl), float(tgt))
    return {"segment": seg, "slPct": float(sl), "targetPct": float(tgt),
            "lots": max(1, lots), "customised": bool(row),
            "trailActivatePct": float(act), "trailBufferPct": float(buf),
            "trailFloorPct": float(flr),
            # True = these follow SL/target automatically (nothing pinned here).
            "trailDerived": _num((row or {}).get("trail_activate_pct")) is None
                            and _num((row or {}).get("trail_buffer_pct")) is None
                            and _num((row or {}).get("trail_floor_pct")) is None}


async def get_all(uid: str) -> dict[str, Any]:
    """Every segment's effective prefs (for the settings UI)."""
    await _ensure()
    out = {seg: await resolve(uid, seg) for seg in SEGMENTS}
    return {"segments": out}


async def save(uid: str, segment: str, *, sl_pct: float | None = None,
               target_pct: float | None = None, lots: int | None = None,
               trail_activate_pct: float | None = None,
               trail_buffer_pct: float | None = None,
               trail_floor_pct: float | None = None) -> dict[str, Any]:
    """Upsert one segment's prefs. Nulls leave the field to fall back."""
    await _ensure()
    seg = _norm_segment(segment)
    if seg not in SEGMENTS:
        return {"ok": False, "reason": f"unknown segment {segment}"}
    user_id = await users_data.ensure_user(uid)
    await db.execute(
        """INSERT INTO segment_prefs (user_id, segment, sl_pct, target_pct, lots,
                                      trail_activate_pct, trail_buffer_pct, trail_floor_pct)
           VALUES (:u,:s,:sl,:tg,:lt,:ta,:tb,:tf)
           ON DUPLICATE KEY UPDATE sl_pct=VALUES(sl_pct),
             target_pct=VALUES(target_pct), lots=VALUES(lots),
             trail_activate_pct=VALUES(trail_activate_pct),
             trail_buffer_pct=VALUES(trail_buffer_pct),
             trail_floor_pct=VALUES(trail_floor_pct)""",
        {"u": user_id, "s": seg,
         "sl": None if sl_pct is None else float(sl_pct),
         "tg": None if target_pct is None else float(target_pct),
         "lt": None if lots is None else max(1, int(lots)),
         "ta": None if trail_activate_pct is None else float(trail_activate_pct),
         "tb": None if trail_buffer_pct is None else float(trail_buffer_pct),
         "tf": None if trail_floor_pct is None else float(trail_floor_pct)})
    log.info("segment_prefs_saved", uid=uid, segment=seg, sl=sl_pct, target=target_pct,
             lots=lots, trail_activate=trail_activate_pct,
             trail_buffer=trail_buffer_pct, trail_floor=trail_floor_pct)
    return {"ok": True, **(await resolve(uid, seg))}
