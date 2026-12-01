"""MCX commodity universe — symbols, lot sizes, tick sizes, session windows,
and human-readable display metadata.

Used by:
  * commodity_signals.py — iterates the universe to score candidates.
  * entry.py / paper_broker — looks up lot size + tick for sizing.
  * frontend (indirectly via /api/data/commodity-universe).

Lot sizes / units sourced from MCX contract specs as of 2025. Tick is in
₹ per unit (varies by commodity — gold is ₹1/gram, NG is ₹0.10/mmBtu,
copper is ₹0.05/kg).
"""

from __future__ import annotations

import csv as _csv
import os as _os
from typing import Any


# Each entry: (symbol, display_name, lot_size_units, unit, tick_inr,
#              session_end_hh_mm). Mini variants kept where retail-relevant.
# session_end is the IST close time for that contract (energy/base
# metals run till 23:30, agri/some metals till 21:00 — see MCX clock).
COMMODITIES: list[dict[str, Any]] = [
    {
        "symbol": "CRUDEOIL", "displayName": "Crude Oil",
        "lotSize": 100, "unit": "barrel", "tick": 1.0,
        "sessionEnd": "23:30",
        "category": "energy",
        "miniVariant": "CRUDEOILM",
    },
    {
        "symbol": "CRUDEOILM", "displayName": "Crude Oil Mini",
        "lotSize": 10, "unit": "barrel", "tick": 1.0,
        "sessionEnd": "23:30",
        "category": "energy",
    },
    {
        "symbol": "NATURALGAS", "displayName": "Natural Gas",
        "lotSize": 1250, "unit": "mmBtu", "tick": 0.10,
        "sessionEnd": "23:30",
        "category": "energy",
    },
    {
        "symbol": "NATURALGASM", "displayName": "Natural Gas Mini",
        "lotSize": 250, "unit": "mmBtu", "tick": 0.10,
        "sessionEnd": "23:30",
        "category": "energy",
    },
    {
        "symbol": "GOLD", "displayName": "Gold",
        "lotSize": 100, "unit": "gram", "tick": 1.0,
        "sessionEnd": "23:30",
        "category": "precious_metal",
        "miniVariant": "GOLDM",
    },
    {
        "symbol": "GOLDM", "displayName": "Gold Mini",
        "lotSize": 10, "unit": "gram", "tick": 1.0,
        "sessionEnd": "23:30",
        "category": "precious_metal",
    },
    {
        "symbol": "SILVER", "displayName": "Silver",
        "lotSize": 30, "unit": "kg", "tick": 1.0,
        "sessionEnd": "23:30",
        "category": "precious_metal",
        "miniVariant": "SILVERM",
    },
    {
        "symbol": "SILVERM", "displayName": "Silver Mini",
        "lotSize": 5, "unit": "kg", "tick": 1.0,
        "sessionEnd": "23:30",
        "category": "precious_metal",
    },
    {
        "symbol": "COPPER", "displayName": "Copper",
        "lotSize": 2500, "unit": "kg", "tick": 0.05,
        "sessionEnd": "23:30",
        "category": "base_metal",
    },
    {
        "symbol": "ZINC", "displayName": "Zinc",
        "lotSize": 5000, "unit": "kg", "tick": 0.05,
        "sessionEnd": "21:00",
        "category": "base_metal",
    },
    {
        "symbol": "LEAD", "displayName": "Lead",
        "lotSize": 5000, "unit": "kg", "tick": 0.05,
        "sessionEnd": "21:00",
        "category": "base_metal",
    },
    {
        "symbol": "ALUMINIUM", "displayName": "Aluminium",
        "lotSize": 5000, "unit": "kg", "tick": 0.05,
        "sessionEnd": "21:00",
        "category": "base_metal",
    },
]

_BY_SYMBOL = {c["symbol"]: c for c in COMMODITIES}


# ── Dynamic MCX option universe (2026-07-22) ────────────────────────────────
# The hardcoded COMMODITIES list above drifted from the exchange: mini variants
# were EXCLUDED from the scan (primary_symbols' endswith("M") rule) and
# NATGASMINI was misnamed NATURALGASM, so crude/nat-gas mini options never
# signalled. Per the user's "keep generic, no hardcoding" principle, the scan
# set is now DERIVED from the ScripMaster's real OPTCOM underlyings — so every
# commodity that actually has options (mini/micro/newly-listed) is covered
# automatically. COMMODITIES stays as human metadata (session/category/unit).
def _scrip_path() -> str:
    env = _os.getenv("ITB_SCRIPMASTER_PATH")
    if env:
        return env
    here = _os.path.dirname(__file__)
    return _os.path.abspath(_os.path.join(here, "..", "..", "..", "..", "ScripMaster.csv"))


_MCX_OPT_UNDERLYINGS: dict[str, dict[str, Any]] | None = None


def mcx_option_underlyings() -> dict[str, dict[str, Any]]:
    """Every MCX commodity with live OPTION (OPTCOM) contracts, from the
    ScripMaster: {UNDERLYING: {lotSize, tick}}. Loaded once per process. Empty
    on any read failure so callers fall back to the static list — never breaks
    signal generation on a missing/locked file."""
    global _MCX_OPT_UNDERLYINGS
    if _MCX_OPT_UNDERLYINGS is not None:
        return _MCX_OPT_UNDERLYINGS
    out: dict[str, dict[str, Any]] = {}
    try:
        with open(_scrip_path(), newline="") as fh:
            # MFO,mcx_fo,<token>,<tsym>,<underlying>,<ltp>,OPTCOM,<lot>,<strike>,<exp>,<tick>
            for row in _csv.reader(fh):
                if len(row) < 11 or row[1] != "mcx_fo" or row[6] != "OPTCOM":
                    continue
                sn = (row[4] or "").strip().upper()
                if not sn or sn in out:
                    continue
                try:
                    out[sn] = {"lotSize": int(float(row[7])), "tick": float(row[10])}
                except (ValueError, IndexError):
                    out[sn] = {"lotSize": 1, "tick": 0.05}
    except Exception:  # noqa: BLE001 — never break signals on a missing/locked file
        out = {}
    _MCX_OPT_UNDERLYINGS = out
    return out


def get(symbol: str) -> dict[str, Any] | None:
    s = symbol.upper()
    c = _BY_SYMBOL.get(s)
    if c:
        return c
    # Derived-only symbol (e.g. NATGASMINI) — synthesise minimal metadata from
    # the ScripMaster so lot/tick sizing still works for it.
    d = mcx_option_underlyings().get(s)
    if d:
        return {"symbol": s, "displayName": s.title(), "lotSize": d["lotSize"],
                "unit": "", "tick": d["tick"], "sessionEnd": "23:30",
                "category": "commodity"}
    return None


def is_commodity(symbol: str) -> bool:
    s = symbol.upper()
    return s in _BY_SYMBOL or s in mcx_option_underlyings()


def lot_for(symbol: str) -> int:
    c = get(symbol)
    return int(c["lotSize"]) if c else 1


def all_symbols() -> list[str]:
    return [c["symbol"] for c in COMMODITIES]


def primary_symbols() -> list[str]:
    """The MCX scan list — EVERY commodity that has live option contracts,
    derived from the ScripMaster so no symbol (mini/micro/newly-listed) is ever
    missed (2026-07-22 user directive: cover all option-chain symbols; e.g.
    CRUDEOILM, NATGASMINI were previously dropped by an endswith("M") filter).
    Falls back to the static non-mini list only if the ScripMaster can't be read."""
    dynamic = mcx_option_underlyings()
    if dynamic:
        return sorted(dynamic.keys())
    return [c["symbol"] for c in COMMODITIES if not c["symbol"].endswith("M")]
