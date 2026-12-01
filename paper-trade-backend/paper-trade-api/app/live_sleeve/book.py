"""Live order book — every REAL order the sleeve places, logged separately.

This is the sleeve's own ledger (isolated from paper_trades/spread_positions).
It powers the max-orders/day cap and the live UI's order history. Positions,
funds and P&L for the day-loss cap are read from the REAL account (samco3
order_book / funds_pnl), so there is never a paper-vs-live mismatch.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import json as _json

import json
import structlog

from app.database import client as db
from app.repositories import users as users_data

log = structlog.get_logger("live_book")

_DDL = """
CREATE TABLE IF NOT EXISTS live_orders (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  placed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  sym VARCHAR(64) NOT NULL,               -- <token>_<exchange>
  display VARCHAR(96) NULL,
  side VARCHAR(8) NOT NULL,               -- BUY / SELL
  qty INT NOT NULL,
  product VARCHAR(24) NOT NULL,
  order_type VARCHAR(8) NOT NULL,
  price DECIMAL(12,2) NULL,
  exchange VARCHAR(12) NULL,
  segment VARCHAR(12) NULL,
  ord_num VARCHAR(48) NULL,
  status VARCHAR(48) NULL,
  fill_price DECIMAL(12,2) NULL,
  ok TINYINT NOT NULL DEFAULT 0,
  reason VARCHAR(255) NULL,
  strategy VARCHAR(64) NULL,
  raw_json TEXT NULL,
  INDEX idx_user_day (user_id, placed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False


_DDL_POS = """
CREATE TABLE IF NOT EXISTS live_positions (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  sym VARCHAR(64) NOT NULL,
  display VARCHAR(96) NULL,
  side VARCHAR(8) NOT NULL,               -- entry side (BUY for long option)
  qty INT NOT NULL,                        -- order qty (lots for MCX, units for NFO)
  exchange VARCHAR(12) NULL,
  entry_price DECIMAL(12,2) NOT NULL,
  sl DECIMAL(12,2) NULL,
  target DECIMAL(12,2) NULL,
  trail_pct DECIMAL(6,3) NOT NULL DEFAULT 0.20,
  peak_price DECIMAL(12,2) NULL,           -- best price seen (for trailing)
  stop_price DECIMAL(12,2) NULL,           -- current (ratcheted) stop
  status VARCHAR(12) NOT NULL DEFAULT 'OPEN',
  exit_price DECIMAL(12,2) NULL,
  exit_reason VARCHAR(32) NULL,
  pnl DECIMAL(14,2) NULL,
  ord_num VARCHAR(48) NULL,
  why VARCHAR(500) NULL,                    -- the rationale this trade was taken
  opened_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  closed_at DATETIME NULL,
  INDEX idx_user_status (user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        await db.execute(_DDL_POS)
        # Additive migration (2026-07-08) — `why` postdates the original table.
        try:
            await db.execute("ALTER TABLE live_positions ADD COLUMN why VARCHAR(500) NULL")
        except Exception:  # noqa: BLE001 — already exists
            pass
        # Additive migration (2026-08-05) — the full driver set behind the trade.
        # `why` is a 500-char summary; this keeps the ORIGINAL evidence: every
        # news headline with its source, sentiment score and publish time, plus
        # any price-action driver. Without it there is no way to answer "which
        # news made us take this?" after the fact — the signal carries `drivers`
        # in memory and it was being thrown away at entry. The strategy is
        # news-driven, so that evidence is the product, not a debug detail.
        try:
            await db.execute("ALTER TABLE live_positions ADD COLUMN drivers_json LONGTEXT NULL")
        except Exception:  # noqa: BLE001 — already exists
            pass
        # Additive migration (2026-08-10) — WHICH GENERATOR took this trade.
        # `paper_trades` has carried `generator`/`conviction_pct` since 03-Aug,
        # so the paper book can be split per strategy; the live book could not,
        # which made "which generator is losing REAL money?" unanswerable — the
        # one question that decides whether a strategy keeps trading. Measured
        # on paper over 03..09-Aug, bounce-news ran at −49.5 points of edge while
        # mcx-momentum ran at +5.0; there was no way to check that split against
        # real fills. Backfill is impossible, so this starts collecting now.
        for _col, _type in (("generator", "VARCHAR(48) NULL"),
                            ("conviction_pct", "DECIMAL(6,2) NULL")):
            try:
                await db.execute(
                    f"ALTER TABLE live_positions ADD COLUMN {_col} {_type}")
            except Exception:  # noqa: BLE001 — already exists
                pass
        # Additive migration (2026-08-11) — partial profit-booking on the REAL
        # book (plan step 3). Flags a position whose first tranche has been
        # banked so the exit monitor books it exactly once.
        try:
            await db.execute("ALTER TABLE live_positions "
                             "ADD COLUMN partial_booked TINYINT NOT NULL DEFAULT 0")
        except Exception:  # noqa: BLE001 — already exists
            pass
        _ready = True


async def record_position(uid: str, *, sym: str, display: str | None, side: str,
                          qty: int, exchange: str | None, entry_price: float,
                          sl: float | None, target: float | None,
                          trail_pct: float, ord_num: str | None,
                          why: str | None = None,
                          drivers: list[dict[str, Any]] | None = None,
                          generator: str | None = None,
                          conviction_pct: float | None = None) -> int:
    """Track a newly-opened REAL position so the exit monitor can manage its
    trailing SL / trailing target. `why` is the rationale (thesis for a sleeve
    trade; "manually opened" for an adopted one) surfaced in the portal."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)

    # ONE OPEN ROW PER CONTRACT — CHECKED HERE AND ENFORCED BY THE DATABASE.
    #
    # Two callers reach this function: the entry path in execute.py and the
    # adoption sweep in trader.py. Adoption skips contracts it already tracks,
    # but the check and the insert are separated by awaits, so the two can race
    # — and on 2026-08-17 they did, to the second: SENSEX2682077700PE was
    # recorded twice at 09:37:54, once as "SENSEX" (entry path) and once under
    # its full symbol (adoption).
    #
    # A duplicate row is not cosmetic. The exit monitor manages BOTH, so the
    # position is sold TWICE: two real broker orders, two lots of brokerage,
    # and a P&L that double-counts the trade — which is why our realised figure
    # stopped matching the Samco app.
    #
    # `live_positions.open_guard` is a generated column carrying
    # CONCAT(user_id,':',sym) while status='OPEN' and NULL otherwise, under a
    # UNIQUE index; MySQL ignores NULLs, so any number of CLOSED rows coexist
    # while a second OPEN one is refused. This lookup keeps the common case
    # cheap and gives a clean answer instead of an integrity error.
    existing = await db.query_one(
        "SELECT id FROM live_positions WHERE user_id=:u AND sym=:s "
        "AND status='OPEN' ORDER BY id DESC LIMIT 1",
        {"u": user_id, "s": sym})
    if existing:
        log.warning("live_position_already_open",
                    uid=uid, sym=sym, display=display,
                    existing_id=int(existing["id"]),
                    detail="refusing a second OPEN row for this contract — it "
                           "would be exited twice, paying brokerage twice")
        return int(existing["id"])

    stop = sl if sl else round(entry_price * 0.70, 2)
    row = await db.execute(
        # ord_num was ACCEPTED by this function and then dropped on the floor:
        # the column existed, the caller passed it, and the INSERT simply never
        # listed it (2026-08-06). Every live position carried ord_num=NULL, so
        # our book could not be matched against the broker's fills at all —
        # which is why a ~971 rupee gap between our realised P&L and the
        # broker's could be measured but never explained. Storing it makes that
        # reconciliation possible from here on.
        """INSERT INTO live_positions
           (user_id, sym, display, side, qty, exchange, entry_price, sl, target,
            trail_pct, peak_price, stop_price, why, drivers_json, ord_num,
            generator, conviction_pct)
           VALUES (:u,:s,:d,:sd,:q,:e,:ep,:sl,:tg,:tp,:pk,:st,:why,:dj,:on,
                   :gen,:cnv)""",
        {"u": user_id, "s": sym, "d": display, "sd": side, "q": qty, "e": exchange,
         "ep": entry_price, "sl": sl, "tg": target, "tp": trail_pct,
         "pk": entry_price, "st": stop, "why": (why or "")[:500] or None,
         "on": (str(ord_num)[:48] if ord_num else None),
         "dj": (_json.dumps(drivers[:12]) if drivers else None),
         "gen": (str(generator)[:48] if generator else None),
         "cnv": (float(conviction_pct) if conviction_pct is not None else None)})
    return int(row) if row else 0


async def closed_positions(uid: str, limit: int = 50) -> list[dict[str, Any]]:
    """This account's CLOSED live positions (trade history) — entry, exit, P&L,
    exit reason, and WHY it was taken. Most recent first."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT sym, display, side, qty, exchange, entry_price, exit_price,
                  exit_reason, pnl, why, opened_at, closed_at
           FROM live_positions WHERE user_id=:u AND status='CLOSED'
           ORDER BY closed_at DESC, id DESC LIMIT :n""",
        {"u": user_id, "n": int(limit)})
    out = []
    for r in rows:
        out.append({
            "sym": r["sym"], "display": r["display"], "side": r["side"],
            "qty": int(r["qty"]),
            "entry": float(r["entry_price"]) if r["entry_price"] is not None else None,
            "exit": float(r["exit_price"]) if r["exit_price"] is not None else None,
            "pnl": float(r["pnl"]) if r["pnl"] is not None else None,
            "exitReason": r["exit_reason"],
            "why": r["why"],
            "openedAt": r["opened_at"].isoformat() if hasattr(r["opened_at"], "isoformat") else r["opened_at"],
            "closedAt": r["closed_at"].isoformat() if hasattr(r.get("closed_at"), "isoformat") else r.get("closed_at"),
        })
    return out


async def open_live_positions(uid: str) -> list[dict[str, Any]]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT * FROM live_positions WHERE user_id=:u AND status='OPEN'",
        {"u": user_id})
    return [dict(r) for r in rows]


async def stale_live_positions(uid: str) -> list[dict[str, Any]]:
    """Open live positions opened on a PRIOR calendar day. Uses the DB's OWN
    clock (DATE(opened_at) < CURDATE()) so opened_at and 'today' are always the
    same timezone — no Python tz juggling, no day-late/early edge at midnight."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT * FROM live_positions WHERE user_id=:u AND status='OPEN' "
        "AND DATE(opened_at) < CURDATE()", {"u": user_id})
    return [dict(r) for r in rows]


async def consecutive_losses_today(uid: str) -> int:
    """Length of the CURRENT losing streak among today's closed live positions
    (most-recent-first, counts leading losers until a win/scratch). Resets daily
    and on any winning close. Powers the consecutive-loss circuit breaker."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT pnl FROM live_positions WHERE user_id=:u AND status='CLOSED' "
        "AND DATE(closed_at)=CURDATE() ORDER BY closed_at DESC, id DESC", {"u": user_id})
    streak = 0
    for r in rows:
        pnl = float(r["pnl"]) if r["pnl"] is not None else 0.0
        if pnl < 0:
            streak += 1
        else:
            break        # a win/scratch ends the streak
    return streak


async def update_entry_price(pos_id: int, fill: float) -> None:
    """Snap a tracked position's entry to the broker's ACTUAL fill price, so
    SL / target / trailing are computed off the real cost basis (not the estimate
    used at order time). Also seeds peak to the fill if it hasn't moved yet."""
    await db.execute(
        "UPDATE live_positions SET entry_price=:p, "
        "peak_price=GREATEST(COALESCE(peak_price,0), :p) WHERE id=:i",
        {"p": fill, "i": pos_id})


async def update_position_trail(pos_id: int, peak: float, stop: float) -> None:
    await db.execute(
        "UPDATE live_positions SET peak_price=:pk, stop_price=:st WHERE id=:i",
        {"pk": peak, "st": stop, "i": pos_id})


async def update_qty(pos_id: int, qty: int) -> None:
    """Sync a tracked position's qty to the broker's — e.g. after the user ADDS
    a lot to an already-open contract. Without this, reconcile updated only the
    entry and the exit monitor kept selling the ORIGINAL lot count, leaving the
    added lots unmanaged on real money (2026-07-27)."""
    await db.execute(
        "UPDATE live_positions SET qty=:q WHERE id=:i AND status='OPEN'",
        {"q": qty, "i": pos_id})


async def set_protect(uid: str, sym: str, *, sl: float | None,
                      target: float | None,
                      trail_pct: float | None = None,
                      trail_arm_price: float | None = None) -> dict[str, Any]:
    """Operator sets a per-position SL and/or target from the live UI. Resolves
    the OPEN position by (user, broker sym), so the frontend doesn't need the DB
    id. Only the fields passed (non-None) are changed. The exit monitor reads
    these columns each tick, so it takes effect on the next cycle."""
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT id, display, entry_price, qty FROM live_positions "
        "WHERE user_id=:u AND sym=:s AND status='OPEN' ORDER BY id DESC LIMIT 1",
        {"u": user_id, "s": sym})
    if not row:
        return {"ok": False, "reason": "position not found or already closed"}
    sets: list[str] = []
    params: dict[str, Any] = {"i": row["id"]}
    if sl is not None:
        sets.append("sl=:sl"); params["sl"] = round(float(sl), 2)
    if target is not None:
        sets.append("target=:tg"); params["tg"] = round(float(target), 2)
    # TRAIL IS OPERATOR-EDITABLE TOO (2026-08-14). The trail governs where a
    # winner actually exits, so an operator who can move the stop but not the
    # trail can only ever cut losses, never protect a run — which is the side
    # of the book that needs the help (avg win Rs 338 vs avg loss Rs 1,743).
    if trail_pct is not None:
        sets.append("trail_pct=:tp"); params["tp"] = round(float(trail_pct), 2)
    # THE TRAIL IS EDITED AS A PRICE (2026-08-14, operator request: "trail arms
    # should be in the price format for admin rather than in % — % will be
    # calculated in the code only").
    #
    # This corrects a genuinely confusing cell. `trail_pct` is the trailing
    # DISTANCE; the "arms at" figure shown beneath it is entry x (1 +
    # trailActivatePct), a DIFFERENT knob. Editing the first therefore did not
    # move the second — reported as "when i alter to 80 it shows at 70 arms
    # below". SL and target are both prices, so the trail arm is now a price
    # too, and the percentage is derived from entry rather than typed.
    if trail_arm_price is not None:
        sets.append("trail_arm_price=:tap")
        params["tap"] = round(float(trail_arm_price), 2)
    if not sets:
        return {"ok": False, "reason": "nothing to update"}
    await db.execute(
        f"UPDATE live_positions SET {', '.join(sets)} WHERE id=:i AND status='OPEN'",
        params)
    return {"ok": True, "id": int(row["id"]), "display": row["display"],
            "sl": params.get("sl"), "target": params.get("tg"),
            "trailPct": params.get("tp"),
            "trailArmPrice": params.get("tap")}


async def close_position(pos_id: int, exit_price: float, reason: str, pnl: float) -> None:
    """Book a real close. `pnl` arrives GROSS; charges are deducted here.

    Every caller computes P&L as (exit - entry) x units, which ignores
    brokerage, STT, exchange fees, stamp duty and GST. Measured on 2026-08-06
    for AB10002: our own book said -2,207.50 across four closed trades while the
    broker's dayRealised said -3,379.00 — a 1,171.50 gap, about 293 rupees a
    trade. The P&L *card* was never wrong (it reads broker truth), but everything
    reading this table was: the daily reports, per-generator attribution, and the
    learner deciding which setups work. A book that flatters every trade by ~293
    teaches the wrong lesson, and small winners were being recorded as wins when
    they were really losses.

    Charges are ESTIMATED from the same model the paper book uses, so the two
    books are finally comparable. The broker remains authoritative for the day
    header; this makes our per-trade record honest rather than optimistic.
    """
    charges = 0.0
    try:
        row = await db.query_one(
            "SELECT qty, entry_price FROM live_positions WHERE id=:i", {"i": pos_id})
        if row:
            from app.services.paper_broker import trade_charges
            charges = trade_charges(qty=int(row["qty"] or 0),
                                    entry=float(row["entry_price"] or 0),
                                    exit_price=float(exit_price or 0))
    except Exception as e:  # noqa: BLE001 — never fail a close on a costing miss
        log.warning("live_charges_estimate_failed", pos_id=pos_id, err=str(e)[:110])
        charges = 0.0
    net = round(float(pnl) - charges, 2)
    if charges:
        log.info("live_close_net_of_charges", pos_id=pos_id, gross=round(float(pnl), 2),
                 charges=charges, net=net, reason=reason[:32])
    await db.execute(
        "UPDATE live_positions SET status='CLOSED', exit_price=:xp, "
        "exit_reason=:r, pnl=:p, closed_at=NOW() WHERE id=:i",
        {"xp": exit_price, "r": reason[:32], "p": net, "i": pos_id})


async def partial_close(pos_id: int, book_qty: int, exit_price: float,
                        gross_pnl: float, reason: str = "PARTIAL_TARGET",
                        raise_sl_to: float | None = None) -> dict[str, Any] | None:
    """Book PART of a real position (plan step 3, 2026-08-11): a CLOSED row for
    the banked tranche, the surviving OPEN row reduced by that qty and flagged
    `partial_booked` so it books exactly once. `gross_pnl` is for the tranche
    only; charges are estimated here the same way close_position does, so the
    two records stay comparable. `raise_sl_to` optionally ratchets the runner's
    explicit per-position SL to breakeven-plus — the sl COLUMN, not stop_price,
    because the exit monitor recomputes stop_price from scratch every tick
    unless the trail is active, while `sl` overrides the envelope persistently.
    Never lowers an existing SL and never sets one at/above the tranche's own
    exit price (a stop above the market is an instant stop-out, not protection).
    """
    row = await db.query_one(
        "SELECT * FROM live_positions WHERE id=:i AND status='OPEN'", {"i": pos_id})
    if not row:
        return None
    qty = int(row["qty"] or 0)
    book_qty = int(book_qty)
    if book_qty < 1 or book_qty >= qty:
        return None
    charges = 0.0
    try:
        from app.services.paper_broker import trade_charges
        charges = trade_charges(qty=book_qty,
                                entry=float(row["entry_price"] or 0),
                                exit_price=float(exit_price or 0))
    except Exception as e:  # noqa: BLE001 — never fail a booking on a costing miss
        log.warning("live_partial_charges_failed", pos_id=pos_id, err=str(e)[:110])
    net = round(float(gross_pnl) - charges, 2)
    await db.execute(
        """INSERT INTO live_positions
           (user_id, sym, display, side, qty, exchange, entry_price, sl, target,
            trail_pct, peak_price, stop_price, status, exit_price, exit_reason,
            pnl, ord_num, why, generator, conviction_pct, opened_at, closed_at)
           VALUES (:u,:s,:d,:sd,:q,:e,:ep,:sl,:tg,:tp,:pk,:st,'CLOSED',:xp,:r,
                   :p,:on,:why,:gen,:cnv,:oa,NOW())""",
        {"u": row["user_id"], "s": row["sym"], "d": row["display"],
         "sd": row["side"], "q": book_qty, "e": row["exchange"],
         "ep": row["entry_price"], "sl": row["sl"], "tg": row["target"],
         "tp": row["trail_pct"], "pk": row["peak_price"], "st": row["stop_price"],
         "xp": round(float(exit_price), 2), "r": reason[:32], "p": net,
         "on": row["ord_num"], "why": row["why"], "gen": row.get("generator"),
         "cnv": row.get("conviction_pct"), "oa": row["opened_at"]})
    sets = "qty = qty - :bq, partial_booked = 1"
    params: dict[str, Any] = {"bq": book_qty, "i": pos_id}
    if raise_sl_to is not None and float(raise_sl_to) < float(exit_price):
        sets += ", sl = GREATEST(COALESCE(sl, 0), :be)"
        params["be"] = round(float(raise_sl_to), 2)
    await db.execute(
        f"UPDATE live_positions SET {sets} WHERE id=:i AND status='OPEN'", params)
    remaining = qty - book_qty
    log.info("live_partial_closed", pos_id=pos_id, booked_qty=book_qty,
             remaining=remaining, exit=exit_price, gross=round(float(gross_pnl), 2),
             charges=charges, net=net, sl_raised_to=params.get("be"))
    return {"pnl": net, "remaining": remaining, "charges": charges}


async def record(uid: str, *, sym: str, display: str | None, side: str, qty: int,
                 product: str, order_type: str, price: float | None,
                 exchange: str | None, segment: str | None,
                 result: dict[str, Any], strategy: str | None = None) -> int:
    """Log one real order attempt (placed or rejected). `result` is the
    samco3.place_order return."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    # TRUTHFUL status (2026-07-16). Samco's sMsg says "Order Placed Successfully"
    # even when the order was REJECTED (ok=0, rjctRsn="Required margin exceeds
    # available margin"). Storing that raw string made the ledger read as filled
    # when nothing was placed — a human (and any query over live_orders) can't
    # tell a fill from a reject. The ledger now records what ACTUALLY happened;
    # `reason` and `raw_json` still carry the broker's verbatim words.
    _ok = bool(result.get("ok"))
    _raw_status = (result.get("status") or "").strip()
    _reason_txt = (result.get("reason") or "").strip()
    _status = _raw_status if _ok else f"REJECTED: {_reason_txt or _raw_status or 'unknown'}"
    row = await db.execute(
        """INSERT INTO live_orders
           (user_id, sym, display, side, qty, product, order_type, price,
            exchange, segment, ord_num, status, fill_price, ok, reason,
            strategy, raw_json)
           VALUES (:u,:sym,:disp,:side,:qty,:prod,:ot,:prc,:exc,:seg,:on,:st,
                   :fp,:ok,:rsn,:strat,:raw)""",
        {"u": user_id, "sym": sym, "disp": display, "side": side, "qty": qty,
         "prod": product, "ot": order_type, "prc": price, "exc": exchange,
         "seg": segment, "on": result.get("ordNum"),
         "st": _status[:48],
         "fp": _num(result.get("raw", {}).get("res", {}).get("flPrc")) if isinstance(result.get("raw"), dict) else None,
         "ok": 1 if result.get("ok") else 0,
         "rsn": (result.get("reason") or "")[:255] or None,
         "strat": strategy,
         "raw": json.dumps(result.get("raw"), default=str)[:4000]})
    log.warning("live_order_recorded", uid=uid, sym=sym, side=side, qty=qty,
                ok=result.get("ok"), ord_num=result.get("ordNum"))
    return int(row) if row else 0


def _num(x):
    try: return float(x)
    except (TypeError, ValueError): return None


_DDL_DAY_TRUTH = """
CREATE TABLE IF NOT EXISTS live_day_truth (
  user_id BIGINT UNSIGNED NOT NULL,
  day DATE NOT NULL,
  pnl_inr DECIMAL(14,2) NOT NULL,
  source VARCHAR(24) NOT NULL DEFAULT 'broker',
  recorded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_day_truth_ready = False


async def _ensure_day_truth() -> None:
    global _day_truth_ready
    if not _day_truth_ready:
        await db.execute(_DDL_DAY_TRUTH)
        _day_truth_ready = True


async def record_day_truth(uid: str, day: str, pnl: float,
                           source: str = "broker") -> None:
    """Store the BROKER's own realised P&L for a day (2026-07-31).

    Our `live_positions` sum is a derived number and can be wrong: before the
    sustained-absence fix, a bad broker read booked a close that never happened,
    and reconcile re-adopted the position seconds later. On 2026-07-30 that made
    our book read -Rs 10,526 against the account's actual +Rs 2,106.

    Per-row repair is not possible after the fact — removing the duplicate MCX
    cycles recovers only ~Rs 6,060 of the Rs 12,633 gap, so which rows are
    fabricated cannot be established from the data alone. Recording the broker's
    figure alongside (never deleting our rows) lets the track record show the
    truth while the underlying trades stay auditable."""
    await _ensure_day_truth()
    user_id = await users_data.ensure_user(uid)
    await db.execute(
        """INSERT INTO live_day_truth (user_id, day, pnl_inr, source)
           VALUES (:u, :d, :p, :s)
           ON DUPLICATE KEY UPDATE pnl_inr = VALUES(pnl_inr),
                                   source = VALUES(source),
                                   recorded_at = CURRENT_TIMESTAMP""",
        {"u": user_id, "d": day, "p": round(float(pnl), 2), "s": source[:24]})
    log.info("live_day_truth_recorded", uid=uid, day=day, pnl=round(float(pnl), 2))


async def day_truth_map(uid: str) -> dict[str, float]:
    """{'YYYY-MM-DD': pnl} of broker-authoritative days, for the track record."""
    try:
        await _ensure_day_truth()
        user_id = await users_data.ensure_user(uid)
        rows = await db.query(
            "SELECT day, pnl_inr FROM live_day_truth WHERE user_id = :u",
            {"u": user_id})
        return {str(r["day"]): float(r["pnl_inr"]) for r in rows}
    except Exception as e:  # noqa: BLE001 — never break the dashboard
        log.info("day_truth_read_failed", uid=uid, err=str(e)[:110])
        return {}


async def truth_coverage(uid: str) -> dict[str, Any]:
    """Which traded days are MISSING from live_day_truth (2026-08-03).

    The permanent fix for "total P&L doesn't match the app". Total is built as
    Σ(prior days in live_day_truth) + today, so a day with real trading activity
    but no truth row is dropped from the total SILENTLY — the figure just reads
    low, with nothing on screen saying it is incomplete.

    That is exactly what happened: `_job_record_day_truth` was added 2026-07-30,
    so it captured 07-30 onward correctly, while 07-08 → 07-29 (16 trading days,
    ~-Rs 26k of realised P&L) were never recorded and silently vanished from the
    total. Today matched the broker to the rupee the whole time, which is why the
    day tile looked right and only the total was wrong.

    Returns the day lists plus `complete`, so the caller can SHOW that lifetime
    is partial instead of quietly under-reporting it."""
    try:
        await _ensure_day_truth()
        user_id = await users_data.ensure_user(uid)
        traded = await db.query(
            """SELECT DATE(closed_at) d FROM live_positions
                WHERE user_id = :u AND status = 'CLOSED' AND closed_at IS NOT NULL
                GROUP BY d ORDER BY d""", {"u": user_id})
        have = await db.query(
            "SELECT day, source FROM live_day_truth WHERE user_id = :u", {"u": user_id})
        have_map = {str(r["day"]): str(r["source"]) for r in have}
        traded_days = [str(r["d"]) for r in traded]
        missing = [d for d in traded_days if d not in have_map]
        estimated = sorted(d for d, s in have_map.items() if s != "broker")
        return {"tradedDays": traded_days, "recordedDays": sorted(have_map),
                "missingDays": missing, "estimatedDays": estimated,
                "complete": not missing}
    except Exception as e:  # noqa: BLE001 — never break the dashboard
        log.info("truth_coverage_failed", uid=uid, err=str(e)[:110])
        return {"tradedDays": [], "recordedDays": [], "missingDays": [],
                "estimatedDays": [], "complete": True}


async def backfill_day_truth_from_book(uid: str, *, dry_run: bool = True) -> dict[str, Any]:
    """Fill missing live_day_truth days from OUR OWN book, marked source='ownbook'.

    Only for days the broker can no longer tell us about: Samco exposes today's
    positions and order book, but no historical per-day P&L, so days that predate
    the snapshot cron are unrecoverable from the authoritative source.

    These figures are ESTIMATES and deliberately not labelled 'broker':
      • GROSS — our book ignores brokerage/STT/GST (~Rs 300/day understated loss)
      • EXTERNAL_CLOSE rows dominate the pre-07-30 period (98 of 146 closes,
        +Rs 20,786), and that is precisely the category the phantom-close bug
        corrupted before the sustained-absence confirmation landed.
    Writing them beats leaving the days absent (a missing day reads as Rs 0, which
    is a confident wrong answer), but they should be replaced with the true
    figures from a Samco P&L statement where that is available. Never overwrites
    an existing row, so broker truth always wins."""
    cov = await truth_coverage(uid)
    missing = cov.get("missingDays") or []
    if not missing:
        return {"ok": True, "written": 0, "days": [], "dryRun": dry_run}
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT DATE(closed_at) d, ROUND(SUM(pnl), 2) pnl FROM live_positions
            WHERE user_id = :u AND status = 'CLOSED' AND closed_at IS NOT NULL
            GROUP BY d""", {"u": user_id})
    by_day = {str(r["d"]): float(r["pnl"] or 0) for r in rows}
    plan = [{"day": d, "pnl": by_day.get(d, 0.0)} for d in missing]
    if not dry_run:
        for p in plan:
            await record_day_truth(uid, p["day"], p["pnl"], source="ownbook")
    return {"ok": True, "written": 0 if dry_run else len(plan),
            "days": plan, "dryRun": dry_run,
            "totalInr": round(sum(p["pnl"] for p in plan), 2)}


async def backfill_fill_prices(uid: str, limit: int = 25) -> dict[str, Any]:
    """Fill in `fill_price` on today's accepted orders (2026-07-30).

    The INSERT above reads `flPrc` from the PLACEMENT response, but Samco has no
    fill price at placement — the order has only been accepted. So every one of
    689 rows carried NULL and the slippage half of the execution-quality panel
    could never compute anything ("pricedForSlippage: 0").

    The fill settles a moment later and `execute.fill_price_for` reads it from
    the order book, so this backfills after the fact instead of blocking the
    order path — which must stay fast and must never fail on an analytics read.
    Idempotent: only touches rows still NULL.
    """
    await _ensure()
    from . import execute as _ex
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT id, ord_num FROM live_orders
           WHERE user_id = :u AND ok = 1 AND fill_price IS NULL
             AND ord_num IS NOT NULL AND DATE(placed_at) = UTC_DATE()
           ORDER BY id DESC LIMIT :lim""",
        {"u": user_id, "lim": int(limit)})
    done = 0
    for r in rows:
        try:
            px = await _ex.fill_price_for(str(r["ord_num"]), tries=1)
        except Exception:  # noqa: BLE001 — one bad lookup must not stop the sweep
            continue
        if px and float(px) > 0:
            await db.execute(
                "UPDATE live_orders SET fill_price = :p WHERE id = :i",
                {"p": round(float(px), 2), "i": int(r["id"])})
            done += 1
    if done:
        log.info("live_fill_prices_backfilled", uid=uid, updated=done,
                 candidates=len(rows))
    return {"checked": len(rows), "updated": done}


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


async def orders_today(uid: str, only_ok: bool = True) -> int:
    """How many real ENTRY orders were placed today — powers the max-orders/day
    cap. EXITS (strategy 'exit:%') are excluded: squaring off a position is not a
    new entry and must not consume the daily entry budget (fix 2026-07-09)."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    q = ("SELECT COUNT(*) c FROM live_orders "
         "WHERE user_id=:u AND DATE(placed_at)=CURDATE() "
         "AND (strategy IS NULL OR strategy NOT LIKE 'exit:%')"
         + (" AND ok=1" if only_ok else ""))
    row = await db.query_one(q, {"u": user_id})
    return int((row or {}).get("c") or 0)


async def segment_orders_today(uid: str) -> dict[str, int]:
    """Today's real ENTRY orders per segment → {"INDEX": n, "STOCK": n, "MCX": n}.

    Powers the per-segment daily caps (2026-08-03). `max_orders_per_day` is a
    single pooled budget, so whichever segment fires first can eat the whole
    day's capacity — on a trending morning the index sleeve took every slot.

    Segment is derived the same way the signal queue derives it, and NOT from
    `live_orders.strategy`: that tag is unreliable (a MARUTI stock order is
    recorded as `live:index`). Token suffix and exchange are authoritative.
    Exits are excluded, matching orders_today()."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT sym, exchange, display FROM live_orders "
        "WHERE user_id=:u AND DATE(placed_at)=CURDATE() AND ok=1 "
        "AND (strategy IS NULL OR strategy NOT LIKE 'exit:%')", {"u": user_id})
    out = {"INDEX": 0, "STOCK": 0, "MCX": 0}
    for r in rows:
        out[_segment_of_order(r.get("sym") or "", r.get("exchange") or "",
                              r.get("display") or "")] += 1
    return out


_INDEX_UNDERLYINGS_SEG = ("BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50",
                          "SENSEX", "BANKEX", "NIFTY")


def _segment_of_order(sym: str, exchange: str, display: str) -> str:
    """Segment for a live order row. Longest index names first so BANKNIFTY and
    FINNIFTY are not swallowed by the NIFTY prefix."""
    if (sym or "").upper().endswith("_MFO") or (exchange or "").upper() in ("MCX", "MFO"):
        return "MCX"
    hay = f"{display or ''} {sym or ''}".upper()
    if any(i in hay for i in _INDEX_UNDERLYINGS_SEG):
        return "INDEX"
    return "STOCK"


async def underlyings_today(uid: str) -> set[str]:
    """Underlyings the sleeve ATTEMPTED a real order on today (placed OR
    rejected) — so the independent open never doubles up AND never hammers a
    spread that keeps failing (e.g. margin). Parsed from the display
    ('NIFTY bear_call' → 'NIFTY'). Note: counts failed attempts too, so one
    margin-reject per underlier per day backs it off for the session."""
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        "SELECT display, sym FROM live_orders "
        "WHERE user_id=:u AND DATE(placed_at)=CURDATE()", {"u": user_id})
    out: set[str] = set()
    for r in rows:
        d = (r.get("display") or r.get("sym") or "").upper()
        if d:
            out.add(d.split()[0])       # first token = underlying
    return out


async def recent(uid: str, limit: int = 50) -> list[dict[str, Any]]:
    await _ensure()
    user_id = await users_data.ensure_user(uid)
    rows = await db.query(
        """SELECT placed_at, display, sym, side, qty, product, order_type,
                  price, ord_num, status, fill_price, ok, reason, strategy
           FROM live_orders WHERE user_id=:u
           ORDER BY id DESC LIMIT :l""", {"u": user_id, "l": limit})
    return [dict(r) for r in rows]
