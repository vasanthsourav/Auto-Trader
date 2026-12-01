"""Credit-spread sleeve — Phase 2/3: position model, paper margin, value, close.

A spread lives as ONE row in ``spread_positions`` — fully isolated from the
single-leg ``paper_positions`` engine, so the working long-option path is never
touched. We block its max-loss as paper margin (capped at MAX_SPREAD_MARGIN_PCT
of corpus), mark live value from the leg LTPs, and book realised P&L to corpus
on close.

Economics (all rupee P&L = points × lot_size × lots):
  credit   — net premium received per share at entry (stored)
  value    — current cost to close the spread per share = Σ(short ltps) − Σ(long ltps)
  P&L      — (credit − value) × lot_size × lots, bounded [+max_profit, −max_loss]
A credit seller profits as ``value`` decays toward zero.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import structlog

from . import samco3
from app.database import client as db
from app.repositories import corpus as corpus_data, users as users_data

log = structlog.get_logger("spread-broker")

import os as _os
MAX_SPREAD_MARGIN_PCT = float(_os.getenv("ITB_MAX_SPREAD_MARGIN_PCT", "30"))

_DDL = """
CREATE TABLE IF NOT EXISTS spread_positions (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id BIGINT UNSIGNED, strategy_id BIGINT UNSIGNED NULL,
  spread_key VARCHAR(191), underlying VARCHAR(32), type VARCHAR(24), expiry VARCHAR(16),
  lots INT, lot_size INT,
  credit DECIMAL(12,2), width DECIMAL(12,2),
  max_loss DECIMAL(14,2), max_profit DECIMAL(14,2),
  legs_json LONGTEXT, breakevens VARCHAR(64),
  current_value DECIMAL(12,2), unrealised DECIMAL(14,2),
  status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
  entry_time DATETIME, exit_time DATETIME NULL,
  exit_value DECIMAL(12,2) NULL, pnl DECIMAL(14,2) NULL, exit_reason VARCHAR(24) NULL,
  created_at DATETIME, updated_at DATETIME,
  PRIMARY KEY (id), KEY ix_user_status (user_id, status))"""


async def _ensure_schema() -> None:
    await db.execute(_DDL, {})


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _normalize_legs(spread: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a spread into legs: {sym, side, action(SELL/BUY)}.
    SELL = short (received premium), BUY = long wing (paid premium)."""
    legs: list[dict[str, Any]] = []
    verticals = spread.get("legs") or [spread]  # iron_condor has .legs; verticals are self
    for v in verticals:
        side = v.get("side")
        if v.get("short_sym"):
            legs.append({"sym": v["short_sym"], "side": side, "action": "SELL"})
        if v.get("long_sym"):
            legs.append({"sym": v["long_sym"], "side": side, "action": "BUY"})
    return legs


async def _spread_value(legs: list[dict[str, Any]]) -> float | None:
    """Current cost-to-close per share = Σ(short ltps) − Σ(long ltps)."""
    val = 0.0
    for lg in legs:
        try:
            q = await samco3.get_quote(lg["sym"])
            ltp = float(q.get("ltp") or 0)
        except Exception:
            return None
        if ltp <= 0:
            return None
        val += ltp if lg["action"] == "SELL" else -ltp
    return round(val, 2)


async def open_spread(uid: str, spread: dict[str, Any], lots: int = 1,
                      strategy_id: int | None = None) -> dict[str, Any]:
    """Open a credit spread (Phase 2). Blocks max-loss as paper margin, capped
    at MAX_SPREAD_MARGIN_PCT of corpus across all open spreads."""
    await _ensure_schema()
    user_id = await users_data.ensure_user(uid)
    lot_size = int(spread.get("lot") or spread.get("lot_size") or 1)
    if lot_size <= 1:
        lot_size = int(spread.get("legs", [{}])[0].get("lot", 0)) or 75

    # ONE PRICE SOURCE (2026-11-19). The signal's credit comes from the option
    # chain; every later mark comes from _spread_value (per-leg get_quote). When
    # those two disagree the "profit" is the gap between sources, not the market:
    # a frozen chain credit of 347.20 against a live ~80 booked PROFIT_TAKE five
    # minutes later, 13 times in an hour. Price the entry with the SAME function
    # that marks and closes it, and rebuild risk/reward from that credit.
    legs = _normalize_legs(spread)
    live_credit = await _spread_value(legs)
    if live_credit is None:
        return {"ok": False, "reason": "spread legs unpriceable — no live quote"}
    sig_credit = float(spread["credit"])
    sig_lot = int(spread.get("lot") or lot_size)
    # wing = the per-share width at risk (vertical: strike width; condor: the
    # wider wing) — recovered from the signal so it works for both shapes.
    wing = float(spread["max_loss"]) / max(1, sig_lot) + sig_credit
    if live_credit <= 0 or live_credit >= wing:
        return {"ok": False, "reason": f"live credit {live_credit} outside (0, {wing:.2f})"}
    if abs(live_credit - sig_credit) > max(1.0, 0.10 * sig_credit):
        log.warning("spread_credit_repriced", underlying=spread.get("underlying"),
                    type=spread.get("type"), signal_credit=sig_credit,
                    live_credit=live_credit)
    per_lot_loss = round((wing - live_credit) * lot_size, 0)
    per_lot_profit = round(live_credit * lot_size, 0)
    from .spread_signals import MIN_CREDIT, MIN_ROR
    if live_credit < MIN_CREDIT or per_lot_loss <= 0 or per_lot_profit / per_lot_loss < MIN_ROR:
        return {"ok": False, "reason": f"live credit {live_credit} fails the credit/RoR bars"}
    spread = {**spread, "credit": live_credit,
              "max_loss": per_lot_loss, "max_profit": per_lot_profit}
    max_loss = float(spread["max_loss"]) * lots
    max_profit = float(spread["max_profit"]) * lots

    # margin cap: total open-spread max-loss must stay within the budget
    corpus = await corpus_data.get_corpus(uid) or {}
    ctot = float(corpus.get("current_corpus") or 0)
    budget = ctot * MAX_SPREAD_MARGIN_PCT / 100
    used = await db.query_one(
        "SELECT COALESCE(SUM(max_loss),0) m FROM spread_positions "
        "WHERE user_id=:u AND status='OPEN'", {"u": user_id})
    if ctot > 0 and (float(used["m"]) + max_loss) > budget:
        return {"ok": False, "reason": f"spread margin ₹{float(used['m'])+max_loss:,.0f} "
                f"exceeds budget ₹{budget:,.0f} ({MAX_SPREAD_MARGIN_PCT:.0f}% of corpus)"}

    spread_key = f"SPREAD_{spread['underlying']}_{spread['type']}_{spread.get('expiry','')}_{_now().replace(' ','_')}"
    be = (f"{spread.get('lower_be','')}-{spread.get('upper_be','')}"
          if spread["type"] == "iron_condor" else str(spread.get("breakeven", "")))
    now = _now()
    await db.execute(
        """INSERT INTO spread_positions
            (user_id, strategy_id, spread_key, underlying, type, expiry, lots, lot_size,
             credit, width, max_loss, max_profit, legs_json, breakevens,
             current_value, unrealised, status, entry_time, created_at, updated_at)
           VALUES (:u,:sid,:k,:un,:ty,:ex,:lots,:ls,:cr,:w,:ml,:mp,:legs,:be,
                   :cv,0,'OPEN',:t,:t,:t)""",
        {"u": user_id, "sid": strategy_id, "k": spread_key,
         "un": spread["underlying"], "ty": spread["type"], "ex": spread.get("expiry"),
         "lots": lots, "ls": lot_size, "cr": float(spread["credit"]),
         "w": float(spread.get("width") or 0), "ml": max_loss, "mp": max_profit,
         "legs": json.dumps(legs), "be": be,
         "cv": float(spread["credit"]), "t": now})
    log.info("spread_opened", underlying=spread["underlying"], type=spread["type"],
             credit=spread["credit"], max_loss=max_loss, lots=lots, key=spread_key)
    return {"ok": True, "spread_key": spread_key, "credit": spread["credit"],
            "max_loss": max_loss, "max_profit": max_profit, "legs": legs}


async def mark_open_spreads(uid: str) -> list[dict[str, Any]]:
    """Refresh current_value + unrealised P&L on every open spread."""
    await _ensure_schema()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT * FROM spread_positions WHERE user_id=:u AND status='OPEN'", {"u": user_id})
    out = []
    for r in rows:
        legs = json.loads(r["legs_json"] or "[]")
        val = await _spread_value(legs)
        if val is None:
            out.append(r); continue
        unreal = round((float(r["credit"]) - val) * int(r["lot_size"]) * int(r["lots"]), 2)
        unreal = max(-float(r["max_loss"]), min(float(r["max_profit"]), unreal))
        await db.execute(
            "UPDATE spread_positions SET current_value=:cv, unrealised=:u, updated_at=:t WHERE id=:id",
            {"cv": val, "u": unreal, "t": _now(), "id": r["id"]})
        r["current_value"] = val; r["unrealised"] = unreal
        out.append(r)
    return out


async def close_spread(uid: str, spread_key: str, reason: str = "MANUAL") -> dict[str, Any]:
    """Close a spread at its current value, book realised P&L to corpus."""
    await _ensure_schema()
    user_id = await users_data.ensure_user(uid)
    r = await db.query_one(
        "SELECT * FROM spread_positions WHERE user_id=:u AND spread_key=:k AND status='OPEN'",
        {"u": user_id, "k": spread_key})
    if not r:
        return {"ok": False, "reason": "not found / already closed"}
    legs = json.loads(r["legs_json"] or "[]")
    val = await _spread_value(legs)
    if val is None:
        val = float(r["current_value"] or r["credit"])  # fall back to last mark
    pnl = round((float(r["credit"]) - val) * int(r["lot_size"]) * int(r["lots"]), 2)
    pnl = max(-float(r["max_loss"]), min(float(r["max_profit"]), pnl))
    # Net of costs (2026-07-03): each leg is a real order on open AND close
    # (a 4-leg condor = 8 brokerages) + statutory % on net-premium turnover.
    # Applied after the clamp — charges are real money beyond the
    # theoretical max-loss envelope.
    from . import paper_broker as _pb
    _turnover = (abs(float(r["credit"])) + abs(val)) * int(r["lot_size"]) * int(r["lots"])
    _costs = round(len(legs) * 2 * _pb.COST_PER_ORDER_INR
                   + _turnover * _pb.STAT_CHARGES_PCT / 100, 2)
    pnl = round(pnl - _costs, 2)
    now = _now()
    await db.execute(
        """UPDATE spread_positions SET status='CLOSED', exit_value=:v, pnl=:p,
             exit_reason=:r, exit_time=:t, updated_at=:t WHERE id=:id""",
        {"v": val, "p": pnl, "r": reason, "t": now, "id": r["id"]})
    try:
        await corpus_data.apply_realised_pnl(uid, pnl)
    except Exception as e:
        log.error("spread_corpus_update_failed", err=str(e))
    log.info("spread_closed", key=spread_key, exit_value=val, pnl=pnl, reason=reason)
    return {"ok": True, "spread_key": spread_key, "exit_value": val, "pnl": pnl, "reason": reason}


async def list_open_spreads(uid: str) -> list[dict[str, Any]]:
    await _ensure_schema()
    user_id = await users_data.ensure_user(uid)
    return await db.query(
        "SELECT * FROM spread_positions WHERE user_id=:u AND status='OPEN' ORDER BY entry_time",
        {"u": user_id})
