"""Paper-positions + paper-orders + paper-trades data access.
Python port of `src/core/paper-broker.js` data-layer functions."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from app.database import client as db
from . import users as users_data


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def readable_symbol(raw: str) -> str:
    """Turn a raw ``<token>_<exchange>`` id (e.g. ``569916_MFO``) into a human
    contract name (``CRUDEOIL 7050 CE``) via ScripMaster. MCX option fires are
    stored under their Samco token, which is unreadable in the UI (2026-07-13).
    Non-token symbols (already-readable tsyms, index names) pass through."""
    s = (raw or "").strip()
    if not (s.endswith("_MFO") or s.endswith("_NFO") or s.endswith("_BFO")):
        return s
    try:
        from app.live_sleeve.execute import contract_meta
        m = contract_meta(s)
    except Exception:  # noqa: BLE001 — display niceness must never break the API
        return s
    if not m:
        return s
    sn = (m.get("sn") or "").strip()
    opt = (m.get("optType") or "").strip()
    strp = m.get("strPrc") or ""
    try:
        strp = str(int(float(strp)))
    except (ValueError, TypeError):
        strp = ""
    if sn and strp and opt:
        return f"{sn} {strp} {opt}"
    return (m.get("tsym") or s).strip() or s


# ── Positions ────────────────────────────────────────────────────────────

def _underlying_for(symbol: str | None) -> str | None:
    """Underlying behind a stored symbol; never raises, never blocks a write."""
    try:
        from app.services.book_scope import resolve_underlying
        return resolve_underlying(symbol)
    except Exception:  # noqa: BLE001 — attribution must not break a trade write
        return None


async def list_open(uid: str) -> list[dict[str, Any]]:
    user_id = await users_data.ensure_user(uid)
    # Join active_trade_monitors so the dashboard's position cards can
    # render hard SL, target, trail-SL, peak-LTP, and the trail-armed
    # flag without a second round-trip.
    rows = await db.query(
        """SELECT p.*,
                  m.sl AS m_sl, m.target AS m_target,
                  m.trail_sl AS m_trail_sl, m.trail_active AS m_trail_active,
                  m.peak_ltp AS m_peak_ltp,
                  m.sl_loose_count AS m_sl_loose_count,
                  m.trail_target_active AS m_trail_target_active
             FROM paper_positions p
             LEFT JOIN active_trade_monitors m
               ON m.id = (SELECT MAX(m2.id) FROM active_trade_monitors m2
                          WHERE m2.user_id = p.user_id
                            AND m2.symbol = p.symbol
                            AND m2.status = 'OPEN')
            WHERE p.user_id = :u AND p.status = 'OPEN'
            ORDER BY p.entry_time""",
        {"u": user_id},
    )
    return [_row_to_position(r) for r in rows]


def _row_to_position(r: dict[str, Any]) -> dict[str, Any]:
    # Always start from the live columns — `raw_json` is the entry-time
    # snapshot and would freeze ltp + unrealised at zero. Overlay raw_json
    # for any extra fields (thesis, meta) that aren't promoted to columns.
    base: dict[str, Any] = {}
    if r.get("raw_json"):
        try:
            base = json.loads(r["raw_json"])
        except Exception:
            base = {}
    entry = float(r["entry_price"])
    # Pull SL/target/trail from the joined active_trade_monitors row when
    # available. monitorMode flips to "auto" once the monitor is tracking.
    sl = float(r["m_sl"]) if r.get("m_sl") is not None else None
    target = float(r["m_target"]) if r.get("m_target") is not None else None
    trail_sl = float(r["m_trail_sl"]) if r.get("m_trail_sl") is not None else None
    trail_active = bool(r.get("m_trail_active") or 0)
    peak_ltp = float(r["m_peak_ltp"]) if r.get("m_peak_ltp") is not None else None
    trail_target_active = bool(r.get("m_trail_target_active") or 0)
    # Derived lot fields — let the UI render "6 lots × 2,075" beside the
    # raw qty. ``lots`` is None when lot_size wasn't recorded (legacy
    # rows pre-2026-05-25 or callers that didn't pass it).
    lot_size_val = int(r["lot_size"]) if r.get("lot_size") else None
    qty_val = int(r["qty"])
    lots_val = (qty_val // lot_size_val) if lot_size_val else None
    # PARTIAL-BOOK AWARENESS (2026-08-04). `_partial_book` banks
    # PARTIAL_BOOK_FRACTION (0.5) of the position at +1R and leaves the rest
    # running, so the remainder is legitimately a FRACTION of a lot — e.g.
    # HDFCBANK 650-lot booked to 325. Integer-dividing that gave lots=0, and the
    # UI then printed a bare "325" with no lot annotation, which reads exactly
    # like a broken quantity. It is not: the lot size is right and the position
    # is half-booked.
    #
    # Expose the state explicitly rather than leaving the UI to infer it from a
    # number that looks wrong.
    partial_val = bool(lot_size_val and qty_val % lot_size_val != 0)
    lot_frac_val = (round(qty_val / lot_size_val, 3) if lot_size_val else None)
    # Unambiguous instrument + direction so MCX futures don't read as a blank
    # CE/PE. Futures are BUY=LONG / SELL=SHORT; options carry CE/PE in the symbol.
    _sym = (r["symbol"] or "").upper()
    _exch = (r.get("exchange") or "NFO").upper()
    _side = r["side"]
    _opt_type = "CE" if _sym.endswith("CE") else "PE" if _sym.endswith("PE") else None
    if _exch == "MCX" or _opt_type is None:
        _instrument_type = "future"
        _direction = "LONG" if _side == "BUY" else "SHORT"
        _side_label = f"{_side} · {_direction}"          # e.g. "BUY · LONG"
    else:
        _instrument_type = "option"
        _direction = None
        _side_label = f"{_side} {_opt_type}"             # e.g. "BUY PE"
    live = {
        "instrumentType": _instrument_type,
        "optionType": _opt_type,
        "direction": _direction,
        "sideLabel": _side_label,
        "id": r.get("position_key") or f"PAPER_{r['id']}",
        "symbol": r["symbol"],
        "displaySymbol": readable_symbol(r["symbol"]),
        "exchange": r.get("exchange", "NFO"),
        "product": r.get("product", "MIS"),
        "side": r["side"],
        "qty": qty_val,
        "lotSize": lot_size_val,
        "lots": lots_val,
        # True when qty is not a whole multiple of the lot — i.e. part of the
        # position has already been booked. See the note above.
        "partiallyBooked": partial_val,
        "lotFraction": lot_frac_val,
        "nifty_chg_pct_at_entry": (float(r["nifty_chg_pct_at_entry"])
                                    if r.get("nifty_chg_pct_at_entry") is not None
                                    else None),
        "entry": entry,
        "ltp": float(r["ltp"]) if r.get("ltp") is not None else None,
        "unrealised": float(r.get("unrealised") or 0),
        "sl": sl,
        "target": target,
        "trailSL": trail_sl,
        "trailActive": trail_active,
        "peakLTP": peak_ltp,
        "trailTargetActive": trail_target_active,
        "monitorMode": "auto" if sl is not None else "unmonitored",
        "thesis": r.get("thesis") or base.get("thesis"),
        # Attribution surfaced to the UI (2026-08-04) so the per-position
        # advisory can lead with "Opened by <generator> at <n>% conviction".
        # Columns first, raw_json snapshot as the fallback for older rows.
        "generator": r.get("generator") or base.get("gen"),
        "convictionPct": (float(r["conviction_pct"])
                          if r.get("conviction_pct") is not None
                          else base.get("conv")),
        "meta": (json.loads(r["meta_json"]) if r.get("meta_json")
                 else base.get("meta")),
        "status": r.get("status", "OPEN"),
        "entryTime": (r["entry_time"].isoformat()
                      if hasattr(r.get("entry_time"), "isoformat")
                      else r.get("entry_time")),
    }
    return {**base, **live}


async def insert_position(uid: str, p: dict[str, Any]) -> int:
    user_id = await users_data.ensure_user(uid)
    now = _now()
    pos_key = p.get("id") or f"PAPER_{int(time.time() * 1000)}_{p['symbol'][:4]}"
    await db.execute(
        """INSERT INTO paper_positions
            (user_id, strategy_id, position_key, symbol, underlying, exchange, product, side, qty, lot_size,
             nifty_chg_pct_at_entry, conviction_pct, generator,
             entry_price, ltp, unrealised, thesis, meta_json, status,
             entry_time, raw_json, created_at, updated_at)
           VALUES (:uid, :sid, :pk, :sym, :undl, :ex, :prod, :side, :qty, :lot, :nce,
                   :conv, :gen, :ep, :ltp,
                   :unr, :thesis, :meta, 'OPEN', :et, :raw, :t, :t)""",
        {
            "uid": user_id,
            "sid": p.get("strategy_id"),
            "pk": pos_key,
            "sym": p["symbol"],
            # Resolved HERE so no caller has to know the storage form: MCX rows
            # store a token, NFO rows a readable contract, and the history gates
            # match on the underlying (2026-08-10).
            "undl": _underlying_for(p["symbol"]),
            "ex": p.get("exchange", "NFO"),
            "prod": p.get("product", "MIS"), "side": p["side"], "qty": int(p["qty"]),
            # Per-contract lot size from the signal (NIFTY=65 etc). Lets the
            # UI render qty as N lots × lotSize. NULL for legacy callers.
            "lot": int(p["lot_size"]) if p.get("lot_size") else None,
            # NIFTY changePct at open time — index-reversal detector
            # in monitor reads this each tick to decide whether the
            # underlying has moved against the position. NULL when
            # the caller didn't snapshot or NIFTY quote was unavailable.
            "nce": (float(p["nifty_chg_pct_at_entry"])
                    if p.get("nifty_chg_pct_at_entry") is not None else None),
            # Attribution (2026-08-03): which generator produced this trade and
            # what conviction it claimed. Everything pools into one strategy_id,
            # so a losing generator hides inside a winning strategy. Storing
            # conviction also makes the calibration check possible at all.
            "conv": (float(p["conviction_pct"])
                     if p.get("conviction_pct") is not None else None),
            "gen": (str(p["generator"])[:40] if p.get("generator") else None),
            "ep": float(p["entry"]),
            "ltp": float(p["ltp"]) if p.get("ltp") is not None else None,
            "unr": float(p.get("unrealised") or 0),
            "thesis": p.get("thesis"),
            "meta": json.dumps(p.get("meta")) if p.get("meta") else None,
            "et": p.get("entryTime", "").replace("T", " ").replace("Z", "")[:19] or now,
            "raw": json.dumps({**p, "id": pos_key, "status": "OPEN"}),
            "t": now,
        },
    )
    row = await db.query_one(
        "SELECT id FROM paper_positions WHERE position_key = :k AND user_id = :u",
        {"k": pos_key, "u": user_id},
    )
    return int(row["id"])


async def update_ltp(uid: str, position_key: str, ltp: float, unrealised: float) -> None:
    user_id = await users_data.ensure_user(uid)
    await db.execute(
        """UPDATE paper_positions
           SET ltp = :ltp, unrealised = :u, updated_at = :t
           WHERE user_id = :uid AND position_key = :k AND status = 'OPEN'""",
        {"uid": user_id, "k": position_key, "ltp": float(ltp),
         "u": float(unrealised), "t": _now()},
    )


async def close_position(uid: str, position_key: str, exit_price: float,
                         exit_reason: str, exit_time: str | None = None) -> dict[str, Any] | None:
    """Move a position from paper_positions → paper_trades. Returns the closed trade."""
    user_id = await users_data.ensure_user(uid)
    now = _now()
    p = await db.query_one(
        "SELECT * FROM paper_positions WHERE user_id = :u AND position_key = :k",
        {"u": user_id, "k": position_key},
    )
    if not p:
        return None
    qty = int(p["qty"])
    entry = float(p["entry_price"])
    side = p["side"]
    pnl = (exit_price - entry) * qty if side == "BUY" else (entry - exit_price) * qty
    # Net of costs (2026-07-03, user directive): flat brokerage per order
    # (entry + exit = 2) plus statutory charges on turnover. The 90% record
    # is only honest measured net. Env-tunable; zero both to disable.
    from app.services.paper_broker import trade_charges
    pnl = round(pnl - trade_charges(qty=qty, entry=entry, exit_price=exit_price), 2)
    et = (p["entry_time"].strftime("%Y-%m-%d %H:%M:%S")
          if hasattr(p.get("entry_time"), "strftime") else str(p.get("entry_time")))
    xt = exit_time or now
    trade_key = position_key
    await db.execute(
        # THE ORDER ID LIVES IN `trade_key`, NOT `entry_order_id` (2026-09-01).
        # `paper_trades.entry_order_id` is BIGINT UNSIGNED — a leftover from the
        # numeric broker-order-id design — while a paper order id is a STRING
        # (`PAPER_1788269770840_5WX02`). So that column can never hold one: it is
        # NULL on 3,387 of 3,387 rows and writing to it raises
        # "Incorrect integer value". `trade_key` is varchar(191), carries exactly
        # that id, and is 100% populated.
        #
        # This matters far beyond tidiness: every shadow table keys its outcome
        # join on "entry_order_id", so `reversal_shadow` recorded 2,432
        # entry-quality rows from 16-Jul and its report could not join ONE of
        # them. Six weeks of "which entry filter kills the losers" sat unreadable
        # and nothing said so. JOIN ON `pt.trade_key`, and note the collation
        # differs (utf8mb4_unicode_ci here vs 0900_ai_ci on the shadow tables),
        # so an explicit COLLATE is required.
        """INSERT IGNORE INTO paper_trades
            (user_id, strategy_id, trade_key, symbol, underlying, exchange, product, side, qty, lot_size,
             nifty_chg_pct_at_entry, conviction_pct, generator,
             entry_price, exit_price, entry_time, exit_time, exit_reason,
             pnl, thesis, meta_json, raw_json, created_at)
           VALUES (:uid, :sid, :tk, :sym, :undl, :ex, :prod, :side, :qty, :lot, :nce, :conv, :gen, :ep, :xp,
                   :et, :xt, :reason, :pnl, :thesis, :meta, :raw, :t)""",
        {
            "uid": user_id,
            # Carry the position's strategy_id onto the closed trade row
            # so per-strategy stats roll-ups attribute correctly. Without
            # this every closed trade has strategy_id=NULL and the
            # strategy card P&L/win-rate/trade-count silently stay at 0.
            "sid": p.get("strategy_id"),
            "tk": trade_key,
            "sym": p["symbol"],
            # Resolved HERE so no caller has to know the storage form: MCX rows
            # store a token, NFO rows a readable contract, and the history gates
            # match on the underlying (2026-08-10).
            "undl": _underlying_for(p["symbol"]),
            "ex": p.get("exchange", "NFO"),
            "prod": p.get("product", "MIS"), "side": side, "qty": qty,
            # Carry lot_size too so closed-trade UI can display
            # "N lots × lotSize" same as open positions.
            "lot": int(p["lot_size"]) if p.get("lot_size") else None,
            # Carry the NIFTY-at-entry snapshot to the trade record so
            # post-mortem analytics can see "what was the index doing
            # when we entered" without joining back to a deleted position.
            "nce": (float(p["nifty_chg_pct_at_entry"])
                    if p.get("nifty_chg_pct_at_entry") is not None else None),
            # Attribution (2026-08-03): which generator produced this trade and
            # what conviction it claimed. Everything pools into one strategy_id,
            # so a losing generator hides inside a winning strategy. Storing
            # conviction also makes the calibration check possible at all.
            "conv": (float(p["conviction_pct"])
                     if p.get("conviction_pct") is not None else None),
            "gen": (str(p["generator"])[:40] if p.get("generator") else None),
            "ep": entry, "xp": exit_price, "et": et, "xt": xt,
            "reason": exit_reason, "pnl": pnl,
            "thesis": p.get("thesis"), "meta": p.get("meta_json"),
            "raw": p.get("raw_json"), "t": now,
        },
    )
    await db.execute(
        "DELETE FROM paper_positions WHERE user_id = :u AND position_key = :k",
        {"u": user_id, "k": position_key},
    )
    return {
        "id": trade_key, "symbol": p["symbol"], "side": side, "qty": qty,
        "entry": entry, "exitPrice": exit_price, "pnl": pnl,
        "exitReason": exit_reason, "entryTime": et, "exitTime": xt,
    }


async def partial_close(uid: str, position_key: str, close_qty: int,
                        exit_price: float, exit_reason: str = "PARTIAL_TARGET",
                        exit_time: str | None = None) -> dict[str, Any] | None:
    """Book ``close_qty`` of an open position into paper_trades and REDUCE the
    paper_positions row by that qty — the position stays open with the
    remainder. Used for partial profit-taking (bank half at target, run the
    rest). Returns the booked leg, or None if the split isn't valid."""
    user_id = await users_data.ensure_user(uid)
    now = _now()
    p = await db.query_one(
        "SELECT * FROM paper_positions WHERE user_id = :u AND position_key = :k",
        {"u": user_id, "k": position_key},
    )
    if not p:
        return None
    open_qty = int(p["qty"])
    close_qty = int(close_qty)
    if close_qty <= 0 or close_qty >= open_qty:
        return None  # nothing to split, or would close the whole position
    entry = float(p["entry_price"])
    side = p["side"]
    pnl = (exit_price - entry) * close_qty if side == "BUY" else (entry - exit_price) * close_qty
    # CHARGE THE TRANCHE (2026-08-12). `close()` has deducted costs since
    # 07-03, but this path never did, so every PARTIAL_TARGET row was booked
    # GROSS: today's six partials on AB10003 each showed net == gross while
    # their sibling exits carried ₹43-49 of charges. That flatters the book by
    # ~₹45 per partial — and it flatters exactly the feature the partial-book
    # change is being judged on, which is the worst possible place for a
    # measurement error.
    #
    # orders=1, deliberately: a partial is ONE extra exit order. The entry
    # brokerage is charged once by `close()` when the remainder is booked
    # (orders=2 = entry + its own exit), so one entry + two exits costs three
    # flat brokerages in total, not four. Statutory % is turnover-based and
    # each tranche carries its own qty, so those already sum correctly.
    from app.services.paper_broker import trade_charges
    pnl = round(pnl - trade_charges(qty=close_qty, entry=entry,
                                    exit_price=exit_price, orders=1), 2)
    et = (p["entry_time"].strftime("%Y-%m-%d %H:%M:%S")
          if hasattr(p.get("entry_time"), "strftime") else str(p.get("entry_time")))
    xt = exit_time or now
    trade_key = f"{position_key}_P{open_qty}"  # unique per partial event
    await db.execute(
        # NOTE for anyone joining shadow tables to partials: `trade_key` here is
        # SUFFIXED (`<position_key>_P<qty>`) so each partial event stays unique,
        # while the shadow tables recorded the UN-suffixed position_key at entry.
        # Strip the suffix when joining, or partially-booked trades drop out:
        #   SUBSTRING_INDEX(pt.trade_key, '_P', 1)
        # See the note in close_position() for why entry_order_id is unusable.
        """INSERT IGNORE INTO paper_trades
            (user_id, strategy_id, trade_key, symbol, underlying, exchange, product, side, qty, lot_size,
             nifty_chg_pct_at_entry, conviction_pct, generator,
             entry_price, exit_price, entry_time, exit_time,
             exit_reason, pnl, thesis, meta_json, raw_json, created_at)
           VALUES (:uid,:sid,:tk,:sym,:undl,:ex,:prod,:side,:qty,:lot,:nce,:conv,:gen,:ep,:xp,:et,:xt,
                   :reason,:pnl,:thesis,:meta,:raw,:t)""",
        {
            "uid": user_id, "sid": p.get("strategy_id"), "tk": trade_key,
            "sym": p["symbol"],
            # Resolved HERE so no caller has to know the storage form: MCX rows
            # store a token, NFO rows a readable contract, and the history gates
            # match on the underlying (2026-08-10).
            "undl": _underlying_for(p["symbol"]),
            "ex": p.get("exchange", "NFO"),
            "prod": p.get("product", "MIS"), "side": side, "qty": close_qty,
            "lot": int(p["lot_size"]) if p.get("lot_size") else None,
            "nce": (float(p["nifty_chg_pct_at_entry"])
                    if p.get("nifty_chg_pct_at_entry") is not None else None),
            # Attribution (2026-08-03): which generator produced this trade and
            # what conviction it claimed. Everything pools into one strategy_id,
            # so a losing generator hides inside a winning strategy. Storing
            # conviction also makes the calibration check possible at all.
            "conv": (float(p["conviction_pct"])
                     if p.get("conviction_pct") is not None else None),
            "gen": (str(p["generator"])[:40] if p.get("generator") else None),
            "ep": entry, "xp": exit_price, "et": et, "xt": xt,
            "reason": exit_reason, "pnl": pnl,
            "thesis": p.get("thesis"), "meta": p.get("meta_json"),
            "raw": p.get("raw_json"), "t": now,
        },
    )
    await db.execute(
        "UPDATE paper_positions SET qty = qty - :cq, updated_at = :t "
        "WHERE user_id = :u AND position_key = :k",
        {"cq": close_qty, "u": user_id, "k": position_key, "t": now},
    )
    return {"id": trade_key, "symbol": p["symbol"], "side": side,
            "qty": close_qty, "remaining": open_qty - close_qty,
            "entry": entry, "exitPrice": exit_price, "pnl": pnl,
            "exitReason": exit_reason}


# ── Closed history ───────────────────────────────────────────────────────

async def get_history(uid: str, limit: int = 500) -> list[dict[str, Any]]:
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT * FROM paper_trades WHERE user_id = :u
           ORDER BY exit_time DESC LIMIT :lim""",
        {"u": user_id, "lim": int(limit)},
    )
    out = []
    for r in rows:
        # Overlay live exit columns on top of the entry-time `raw_json`
        # snapshot. Reading raw_json alone would drop exit_time/exit_price/pnl
        # (those weren't populated until the close path wrote the columns).
        base: dict[str, Any] = {}
        if r.get("raw_json"):
            try:
                base = json.loads(r["raw_json"])
            except Exception:
                base = {}
        # Derived lot fields — mirror of list_open's logic so closed
        # trades render lots in the same shape as open positions.
        lot_size_val = int(r["lot_size"]) if r.get("lot_size") else None
        qty_val = int(r["qty"])
        lots_val = (qty_val // lot_size_val) if lot_size_val else None
        live = {
            "id": r.get("trade_key") or f"T_{r['id']}",
            "symbol": r["symbol"], "displaySymbol": readable_symbol(r["symbol"]),
            "exchange": r.get("exchange", "NFO"),
            "product": r.get("product", "MIS"), "side": r["side"],
            "qty": qty_val,
            "lotSize": lot_size_val,
            "lots": lots_val,
            "entry": float(r["entry_price"]),
            "exitPrice": float(r["exit_price"]),
            "entryTime": (r["entry_time"].isoformat()
                          if hasattr(r.get("entry_time"), "isoformat")
                          else r.get("entry_time")),
            "exitTime": (r["exit_time"].isoformat()
                         if hasattr(r.get("exit_time"), "isoformat")
                         else r.get("exit_time")),
            "exitReason": r.get("exit_reason"),
            "pnl": float(r["pnl"]),
            "thesis": r.get("thesis") or base.get("thesis"),
        # Attribution surfaced to the UI (2026-08-04) so the per-position
        # advisory can lead with "Opened by <generator> at <n>% conviction".
        # Columns first, raw_json snapshot as the fallback for older rows.
        "generator": r.get("generator") or base.get("gen"),
        "convictionPct": (float(r["conviction_pct"])
                          if r.get("conviction_pct") is not None
                          else base.get("conv")),
            "status": "CLOSED",
        }
        out.append({**base, **live})
    return out


# ── Orders (audit log of every order placed) ─────────────────────────────

async def append_order(uid: str, order: dict[str, Any]) -> int:
    user_id = await users_data.ensure_user(uid)
    now = _now()
    order_no = order.get("orderNumber") or f"PAPER_{int(time.time() * 1000)}"
    await db.execute(
        """INSERT IGNORE INTO paper_orders
            (user_id, order_number, symbol, exchange, side, qty,
             requested_price, ref_ltp, resolved_symbol, fill_price,
             order_type, product, status_message, paper, raw_json, created_at)
           VALUES (:uid, :on, :sym, :ex, :side, :qty, :rp, :rl, :rs,
                   :fp, :ot, :prod, :sm, 1, :raw, :t)""",
        {
            "uid": user_id, "on": str(order_no)[:191],
            "sym": order["symbol"], "ex": order.get("exchange", "NFO"),
            "side": order["side"], "qty": int(order["qty"]),
            "rp": float(order["requestedPrice"]) if order.get("requestedPrice") is not None else None,
            "rl": float(order["refLtp"]) if order.get("refLtp") is not None else None,
            "rs": order.get("resolvedSymbol"),
            "fp": float(order["fillPrice"]),
            "ot": order.get("orderType", "LIMIT"),
            "prod": order.get("product", "MIS"),
            "sm": order.get("statusMessage"),
            "raw": json.dumps(order),
            "t": now,
        },
    )
    return 1


async def get_orders(uid: str, limit: int = 500) -> list[dict[str, Any]]:
    """Return the user's paper-order log for the Order History page
    (BRD 4.3.4). Surfaces product / order_type / status / strategy_id
    so the UI table can filter and group."""
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT id, order_number, strategy_id, symbol, exchange, side, qty,
                  requested_price, ref_ltp, fill_price, order_type, product,
                  status_message, paper, created_at
             FROM paper_orders WHERE user_id = :u
            ORDER BY created_at DESC LIMIT :lim""",
        {"u": user_id, "lim": int(limit)},
    )
    out = []
    for r in rows:
        out.append({
            "id": int(r["id"]),
            "orderNumber": r["order_number"],
            "strategy_id": int(r["strategy_id"]) if r.get("strategy_id") else None,
            "symbol": r["symbol"], "exchange": r.get("exchange", "NFO"),
            "side": r["side"], "qty": int(r["qty"]),
            "requestedPrice": float(r["requested_price"]) if r.get("requested_price") is not None else None,
            "refLtp": float(r["ref_ltp"]) if r.get("ref_ltp") is not None else None,
            "fillPrice": float(r["fill_price"]) if r.get("fill_price") is not None else None,
            "orderType": r.get("order_type") or "MARKET",
            "product": r.get("product") or "MIS",
            "status": r.get("status_message") or "FILLED",
            "paper": bool(r.get("paper")),
            "time": (r["created_at"].isoformat()
                     if hasattr(r.get("created_at"), "isoformat")
                     else r.get("created_at")),
        })
    return out


# ── Available cash (corpus − sum of locked across OPEN positions) ───────

async def get_available_cash(uid: str) -> dict[str, Any]:
    """Replicates Node `paper-broker.getAvailableCash()` — used by the
    buying-power gate (Standing Directive 2026-05-05)."""
    user_id = await users_data.ensure_user(uid)
    corpus_row = await db.query_one(
        "SELECT current_corpus FROM corpus_accounts WHERE user_id = :u",
        {"u": user_id},
    )
    total_corpus = float(corpus_row["current_corpus"]) if corpus_row else 0.0
    import os as _os
    SELL_MARGIN_MULT = 5.0
    # MCX reserves the TRADE COST (notional), capped at the per-trade ceiling so a
    # single oversized legacy position can't blow buying power negative. This makes
    # funds-available reflect real exposure — you can't trade above your funds.
    MCX_MAX_TRADE_COST = float(_os.getenv("ITB_MCX_MAX_TRADE_COST", "200000"))
    fno_rows = await db.query(
        "SELECT side, qty, entry_price, exchange FROM paper_positions WHERE user_id = :u AND status='OPEN'",
        {"u": user_id},
    )
    locked = 0.0
    for p in fno_rows:
        cost = float(p["entry_price"]) * int(p["qty"])
        if (p.get("exchange") or "").upper() == "MCX":
            locked += min(cost, MCX_MAX_TRADE_COST)                   # capped trade cost, both sides
        else:
            locked += cost * SELL_MARGIN_MULT if p["side"] == "SELL" else cost
    # Equity holdings — cost basis (invested_value) of every open row.
    # Until 2026-05-14 this was ignored, so an equity BUY didn't reduce
    # buying power anywhere and the RMS funds gate let users place
    # back-to-back orders worth far more than their corpus.
    eq_rows = await db.query(
        """SELECT invested_value FROM holdings
            WHERE user_id = :u AND status = 'OPEN'""",
        {"u": user_id},
    )
    equity_invested = sum(float(r.get("invested_value") or 0) for r in eq_rows)
    locked += equity_invested
    return {
        "current_corpus": total_corpus,
        "locked": round(locked, 2),
        "available_cash": round(total_corpus - locked, 2),
        "open_positions": len(fno_rows) + len(eq_rows),
    }


def trade_cost_for(qty: int, price: float, side: str = "BUY") -> float:
    base = float(qty) * float(price)
    return base * 5.0 if side == "SELL" else base
