"""Expiry-day "hero or zero" strategy — PAPER ONLY.

THE IDEA (operator, 2026-10-06). On expiry day an option near the money can go
from almost nothing to many times its price when the underlying moves hard:
DIXON's September call went 0.05 -> 532. Catch the move once it has STARTED,
size every ticket so the worst case is a fixed rupee amount, protect the hero
once it has run, and otherwise let it ride.

THE EVIDENCE BEHIND EACH RULE (ops/studies/expiry_rocket_study.py, 2025):
  * ~17 rocket events per expiry; blind buying of every near-zero option LOSES
    at every target; 84% of rockets round-trip by the close.
  * Tickets that closed at Rs 0.05-0.20 the day before rocket most often and
    HOLD least (10%); Rs 0.50-1.00 tickets hold 52%  -> MIN_PREV_CLOSE.
  * Rockets are stock events, not index events (Feb-27: 45 rockets, NIFTY
    flat) -> the UNDERLYING is the signal, the option multiple is confirmation.
  * 54% had a flat open and were catchable intraday; a third gapped -> gap gate.
  * Closing auction (CAS, live 3-Aug-2026): F&O trades to 15:40, stock
    settlement follows the auction price published ~15:35.

THE RULES (operator's decisions, 2026-10-06):
  * Both books: weekly index expiries AND the monthly stock expiry.
  * ~Rs 1,000 per ticket in WHOLE LOTS, max 5 tickets per account per day,
    and a HARD Rs 5,000/day cap on premium spent. The operator's picture
    (2026-10-06): "ATM 1 lot < 4,000, the next strike much lesser, minimum
    ~1k" — so one lot of the nearest strike that fits is the trade, and the
    ticket may run to TICKET_MAX_INR (Rs 2,000) when nothing cheaper is
    there; the day cap, not the ticket, is the constraint that binds.
  * Trigger: yesterday's close > Rs 0.30; option >= 3x that; did not gap there
    at the open; underlying has moved (>= 2% stock / 0.5% index), broke its day
    high (CE) or low (PE) and HELD it across two scans; one lot fits.
  * Rank: multiple / (1 + strike distance), x OI-squeeze, x strike density,
    x volume rank among today's movers. Best five.
  * NO stop below entry — the ticket is the stop. Once the option has run to
    3x entry, a RATCHET locks two-thirds of the peak: 3x locks 2x, 6x locks
    4x, 15x locks 10x. The ratchet is the only exit before the close.
  * Index options: hold to settlement (15:40), cash-settled.
  * Stock options: hold to 15:30, i.e. sold BEFORE settlement, so physical
    delivery never arises. The delivery value (strike x lot) is recorded per
    signal; requiring it to fit the account's funds is an opt-in knob
    (ITB_ROCKET_REQUIRE_DELIVERY_CAPACITY=1) — at a Rs 40k corpus it would
    admit zero of the 213 stocks, so it is OFF.

REAL-MONEY CAVEAT, stated once: Samco force-closes intraday stock options
~15:15 on expiry and rejects the overnight product for them (see
live_sleeve/trader.py), so STOCK_EXIT=15:30 is executable on paper only. The
knob must drop to the broker's cutoff before this touches real money.

WHY IT MANAGES ITS OWN EXITS: the generic monitor's breakeven/trail/ladder/
prove-it would scratch a rocket at +2-13%. Positions are never registered with
it, `monitor.auto_register_positions` skips SELF_MANAGED_GENERATORS, and the
15:10 MIS cutoff and 15:25 sweep skip them too (paper_broker.square_off_all).
Exit labels: ROCKET_LOCK (ratchet), EOD_SQUAREOFF (stock 15:30), EXPIRY_SETTLED
(index 15:40) — all in paper_broker.ALLOWED_EXIT_REASONS, or the close loops.
PAPER ONLY BY CONSTRUCTION: entries go to paper_broker.open_position, which has
no path to the live sleeve.
"""
from __future__ import annotations

import csv
import json
import os
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from app.database import client as db

log = structlog.get_logger("expiry-rocket")

IST = timezone(timedelta(hours=5, minutes=30))
GENERATOR = "expiry-rocket"

ENABLED = os.getenv("ITB_EXPIRY_ROCKET", "0") == "1"
BUDGET_INR = float(os.getenv("ITB_ROCKET_BUDGET_INR", "1000"))        # target per ticket
TICKET_MAX_INR = float(os.getenv("ITB_ROCKET_TICKET_MAX_INR", "2000"))  # one lot may cost up to this
DAY_RISK_INR = float(os.getenv("ITB_ROCKET_DAY_RISK_INR", "5000"))      # hard cap on premium spent/day
MAX_TRADES_DAY = int(os.getenv("ITB_ROCKET_MAX_TRADES_DAY", "5"))
TRIGGER_MULT = float(os.getenv("ITB_ROCKET_TRIGGER_MULT", "3"))
MIN_PREV_CLOSE = float(os.getenv("ITB_ROCKET_MIN_PREV_CLOSE", "0.30"))
MIN_ENTRY = float(os.getenv("ITB_ROCKET_MIN_ENTRY", "1.0"))
ENTRY_START = os.getenv("ITB_ROCKET_ENTRY_START", "10:00")
ENTRY_END = os.getenv("ITB_ROCKET_ENTRY_END", "15:10")
STOCK_EXIT = os.getenv("ITB_ROCKET_STOCK_EXIT", "15:30")
INDEX_SETTLE = os.getenv("ITB_ROCKET_INDEX_SETTLE", "15:40")
RATCHET_ARM_MULT = float(os.getenv("ITB_ROCKET_RATCHET_ARM_MULT", "3"))
RATCHET_KEEP = float(os.getenv("ITB_ROCKET_RATCHET_KEEP", str(2 / 3)))
STOCK_MIN_MOVE_PCT = float(os.getenv("ITB_ROCKET_STOCK_MIN_MOVE_PCT", "2"))
INDEX_MIN_MOVE_PCT = float(os.getenv("ITB_ROCKET_INDEX_MIN_MOVE_PCT", "0.5"))
BREAKOUT_TOL_PCT = float(os.getenv("ITB_ROCKET_BREAKOUT_TOL_PCT", "0.05"))
# Opt-in: refuse a stock option unless strike x lot fits the delivery capacity
# (env override, else available paper cash). OFF — see the module docstring.
REQUIRE_DELIVERY_CAPACITY = os.getenv("ITB_ROCKET_REQUIRE_DELIVERY_CAPACITY", "0") == "1"
DELIVERY_CAPACITY_INR = float(os.getenv("ITB_ROCKET_DELIVERY_CAPACITY_INR", "0"))
INDEX_BAND_PCT = float(os.getenv("ITB_ROCKET_INDEX_BAND_PCT", "3"))
STOCK_BAND_PCT = float(os.getenv("ITB_ROCKET_STOCK_BAND_PCT", "8"))
MAX_OPTION_QUOTES = int(os.getenv("ITB_ROCKET_MAX_OPTION_QUOTES", "600"))

INDEX_SPOT = {"NIFTY": "-21", "BANKNIFTY": "-22", "FINNIFTY": "-29",
              "SENSEX": "-101", "MIDCPNIFTY": "-23", "BANKEX": "-102"}
OPTION_INSTRUMENTS = {"OPTIDX", "OPTSTK", "IO", "SO"}
_SCRIPMASTER = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "ScripMaster.csv"))

_DDL = """
CREATE TABLE IF NOT EXISTS expiry_rocket_signals (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  day           DATE          NOT NULL,
  symbol        VARCHAR(32)   NOT NULL,
  trading_sym   VARCHAR(48)   NOT NULL,
  underlying    VARCHAR(24)   NOT NULL,
  side          VARCHAR(2)    NOT NULL,
  strike        DECIMAL(12,2) NOT NULL,
  first_seen    DATETIME      NOT NULL,
  prev_close    DECIMAL(12,2) NOT NULL,
  ltp           DECIMAL(12,2) NOT NULL,
  mult          DECIMAL(10,2) NOT NULL,
  spot_dist_pct DECIMAL(8,3)  NOT NULL,
  und_move_pct  DECIMAL(8,3)  NULL,
  oi_boost      DECIMAL(8,3)  NULL,
  lot           INT           NOT NULL,
  delivery_inr  DECIMAL(14,2) NULL,
  score         DECIMAL(12,4) NOT NULL,
  taken_by      VARCHAR(64)   NULL,
  UNIQUE KEY uq_day_sym (day, symbol),
  KEY idx_day (day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""
_ready = False
_contracts_cache: dict[str, Any] = {"day": None, "rows": []}
# (underlying, side) -> consecutive scans in which the breakout was seen.
_breakout_streak: dict[tuple[str, str], int] = {}
_off_logged: set[tuple[str, str]] = set()   # (day, uid) — "card is off" logged once a day


def _now() -> datetime:
    return datetime.now(IST)


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def _minutes(now: datetime) -> int:
    return now.hour * 60 + now.minute


async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL)
        _ready = True


# ── Pure decision logic — every rule below has a test ────────────────────────

def lots_for(premium: float, lot: int, budget: float = BUDGET_INR,
             ticket_max: float | None = None) -> int:
    """Whole lots that fit the budget. Rs 1,000 at a Rs 50 premium is 20 SHARES,
    which is not an order anyone can place; it is 0 lots of NIFTY.

    `ticket_max` is the headroom the operator asked for: when a single lot
    costs more than the budget but no more than `ticket_max`, that one lot is
    the trade (Rs 1,050 for the next strike out must not be refused)."""
    if premium <= 0 or lot <= 0:
        return 0
    cost = premium * lot
    n = int(budget // cost)
    if n < 1 and ticket_max is not None and cost <= ticket_max + 1e-9:
        return 1
    return n


def is_index(underlying: str) -> bool:
    return underlying in INDEX_SPOT


def delivery_inr(c: dict[str, Any]) -> float | None:
    """Rupees the account would need to take delivery if this stock option
    expired in the money. None for index options (cash-settled)."""
    if is_index(c["underlying"]):
        return None
    return float(c["strike"]) * int(c["lot"])


def evaluate(c: dict[str, Any], *, trigger_mult: float = TRIGGER_MULT,
             min_entry: float = MIN_ENTRY, budget: float = BUDGET_INR,
             min_prev_close: float = MIN_PREV_CLOSE, ticket_max: float = TICKET_MAX_INR,
             day_room: float | None = None,
             delivery_capacity: float | None = None) -> str | None:
    """None if `c` is a valid ticket, else the reason it is not.

    Needs ltp, prev_close, lot, underlying, strike; optional open, und_move_pct,
    breakout_held. `day_room` is what is left of the Rs 5,000/day cap;
    `delivery_capacity` applies to stock options only (opt-in)."""
    ltp, prev, lot = float(c["ltp"]), float(c["prev_close"]), int(c["lot"])
    if prev <= 0 or ltp <= 0:
        return "no_price"
    if prev <= min_prev_close:
        return "ticket_too_cheap"          # 5-paise tickets spike and die (10% hold)
    # Tolerance: premiums move in 0.05 ticks and 3 * 0.35 is 1.0500000000000003
    # in floating point, so an EXACT 3x would otherwise be silently rejected.
    if ltp < trigger_mult * prev - 1e-9:
        return "below_trigger"
    if ltp < min_entry:
        return "below_min_entry"
    n = lots_for(ltp, lot, budget, ticket_max)
    if n < 1:
        return "lot_over_budget"
    if day_room is not None and ticket_cost(ltp, lot, n) > day_room + 1e-9:
        return "day_risk_cap"              # Rs 5,000/day is the binding constraint
    o = c.get("open")
    if o is not None and float(o) >= trigger_mult * prev:
        return "gapped_at_open"            # already there before the bell
    mv = c.get("und_move_pct")
    need = INDEX_MIN_MOVE_PCT if is_index(c["underlying"]) else STOCK_MIN_MOVE_PCT
    if mv is not None and abs(float(mv)) < need:
        return "underlying_flat"           # the stock is the signal
    if c.get("breakout_held") is False:
        return "no_breakout"
    d = delivery_inr(c)
    if d is not None and delivery_capacity is not None and d > delivery_capacity:
        return "undeliverable"             # a Rs 1,000 ticket must never become a delivery we cannot pay
    return None


def ticket_cost(premium: float, lot: int, lots: int) -> float:
    return float(premium) * int(lot) * int(lots)


def ratchet_floor(entry: float, peak: float, *, arm_mult: float = RATCHET_ARM_MULT,
                  keep: float = RATCHET_KEEP) -> float | None:
    """Profit floor from the PEAK: none until the peak reaches `arm_mult` x
    entry, then `keep` of the peak. 3x -> 2x, 6x -> 4x, 15x -> 10x. Monotone in
    the peak, so it only ever rises."""
    if entry <= 0 or peak < arm_mult * entry - 1e-9:
        return None
    return peak * keep


def score(c: dict[str, Any]) -> float:
    """Momentum weighted toward the money, then by what hero-zero traders watch:
    trapped writers (OI at/beyond the strike), dense strikes (more rungs for a
    move to climb), and the underlying's volume rank among today's movers."""
    base = float(c["mult"]) / (1.0 + abs(float(c["spot_dist_pct"])))
    base *= 1.0 + float(c.get("oi_boost") or 0.0)
    base *= 1.0 + float(c.get("density_boost") or 0.0)
    base *= 1.0 + float(c.get("volume_boost") or 0.0)
    return base


def pick(cands: list[dict[str, Any]], *, slots: int,
         open_keys: set[tuple[str, str]], traded_syms: set[str]) -> list[dict[str, Any]]:
    """Best `slots`, at most one per (underlying, side), never a contract already
    traded today. Five NIFTY calls at once would be one bet sized five times."""
    chosen: list[dict[str, Any]] = []
    used = set(open_keys)
    for c in sorted(cands, key=score, reverse=True):
        if len(chosen) >= slots:
            break
        key = (c["underlying"], c["side"])
        if key in used or c["symbol"] in traded_syms:
            continue
        chosen.append(c)
        used.add(key)
    return chosen


def select_movers(contracts: list[dict[str, Any]], spot_chg: dict[str, float], *,
                  stock_min: float = STOCK_MIN_MOVE_PCT,
                  index_min: float = INDEX_MIN_MOVE_PCT) -> list[str]:
    """Underlyings worth scanning, strongest move first. This is the stage that
    keeps the monthly expiry (215 stocks, 35k contracts) inside the quote
    budget: a flat stock cannot be carrying a rocket."""
    move: dict[str, float] = {}
    for c in contracts:
        u = c["underlying"]
        if u in move:
            continue
        chg = spot_chg.get(c.get("spot_token") or "")
        if chg is None:
            continue
        need = index_min if is_index(u) else stock_min
        if abs(chg) >= need:
            move[u] = abs(chg) + (1000 if is_index(u) else 0)   # indices first
    return sorted(move, key=lambda u: -move[u])


def breakout_now(side: str, ltp: float, day_high: float, day_low: float,
                 tol_pct: float = BREAKOUT_TOL_PCT) -> bool:
    """CE wants the stock at/through its day high, PE at/through its day low."""
    if ltp <= 0 or day_high <= 0 or day_low <= 0:
        return False
    tol = ltp * tol_pct / 100.0
    return (ltp >= day_high - tol) if side == "CE" else (ltp <= day_low + tol)


# ── Contract discovery ────────────────────────────────────────────────────────

def contracts_expiring_today(now: datetime | None = None) -> list[dict[str, Any]]:
    """Every option contract whose expiry is today, from ScripMaster, with the
    strike spacing of its chain. Cached per day. Empty = not an expiry day."""
    today = (now or _now()).date()
    if _contracts_cache["day"] == today:
        return _contracts_cache["rows"]
    tag = today.strftime("%d/%m/%y")
    rows: list[dict[str, Any]] = []
    spots: dict[str, str] = {}
    try:
        with open(_SCRIPMASTER) as f:
            for r in csv.DictReader(f):
                ins = (r.get("instrument") or "").upper()
                if r.get("exchange") == "NSE" and ins in ("EQ", "") and r.get("name"):
                    spots.setdefault(r["name"], r["symbolCode"])
                if ins not in OPTION_INSTRUMENTS or (r.get("expiryDate") or "") != tag:
                    continue
                ts = r.get("tradingSymbol") or ""
                side = "CE" if ts.endswith("CE") else "PE" if ts.endswith("PE") else ""
                if not side:
                    continue
                rows.append({"symbol": r["symbolCode"], "trading_sym": ts,
                             "underlying": r["name"], "side": side,
                             "strike": float(r.get("strikePrice") or 0),
                             "lot": int(float(r.get("lotSize") or 0)),
                             "exchange": r.get("exchange") or "NFO"})
    except FileNotFoundError:
        log.warning("expiry_rocket_no_scripmaster", path=_SCRIPMASTER)
    # Strike spacing per underlying — dense strikes give a move more rungs.
    gaps: dict[str, float] = {}
    for u in {c["underlying"] for c in rows}:
        ks = sorted({c["strike"] for c in rows if c["underlying"] == u and c["strike"] > 0})
        diffs = [b - a for a, b in zip(ks, ks[1:]) if b > a]
        gaps[u] = min(diffs) if diffs else 0.0
    for c in rows:
        c["spot_token"] = INDEX_SPOT.get(c["underlying"]) or spots.get(c["underlying"])
        c["strike_gap"] = gaps.get(c["underlying"], 0.0)
    _contracts_cache.update(day=today, rows=rows)
    if rows:
        unds = sorted({c["underlying"] for c in rows})
        log.info("expiry_rocket_expiry_day", contracts=len(rows),
                 underlyings=len(unds), sample=unds[:8])
    return rows


def _expiry_epoch_today(now: datetime) -> int:
    """Noon UTC of today — the convention aryad's chain lookup matches by day."""
    d = now.date()
    return int(datetime(d.year, d.month, d.day, 12, 0, tzinfo=timezone.utc).timestamp())


# ── Strategy row (the dashboard card) ─────────────────────────────────────────
#
# The Strategies page lists `strategies` rows and rolls P&L / win rate / trades
# up from paper_trades.strategy_id. Without a row the rocket was invisible on
# the dashboard and its trades attributed to nothing (2026-10-07). The row is
# created here, on first sight, for every account the rocket scans — no
# separate seeding step to forget.
#
# Segment 'EXPIRY' is deliberate: auto_trader routes signals to an agentic
# strategy by segment and unknown segments match nothing, so this row can never
# pull bounce/MCX signals into the rocket's budget.
#
# The card is the control surface, not decoration:
#   * status != 'active' (toggle OFF, paused, deleted) ⇒ no NEW tickets for that
#     account. manage() ignores the row on purpose: an open ticket keeps its
#     ratchet and its 15:30 / settlement exit even when the card is switched off.
#   * allocation_value = per-ticket budget, total_budget_inr = the daily premium
#     cap. Env values are only the defaults a new row is created with.

STRATEGY_NAME = "Expiry Rocket"
STRATEGY_SEGMENT = "EXPIRY"


STRATEGY_DESCRIPTION = ("Expiry-day hero-or-zero: buys an expiring option at 3x "
                        "yesterday's close, whole lots, max 5 tickets a day. Paper only.")


async def strategy_for(uid: str, *, name: str = STRATEGY_NAME,
                       segment: str = STRATEGY_SEGMENT,
                       description: str = STRATEGY_DESCRIPTION,
                       budget: float = BUDGET_INR,
                       day_cap: float = DAY_RISK_INR) -> dict[str, Any] | None:
    """The account's strategy row for a self-managed paper strategy (the rocket
    by default; cas_settlement passes its own name/segment), created active if
    it has never existed. A row the user deleted stays deleted (and so off)."""
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    q = ("SELECT id, status, allocation_value, total_budget_inr FROM strategies "
         "WHERE user_id=:u AND name=:n ORDER BY status='deleted', id LIMIT 1")
    row = await db.query_one(q, {"u": user_id, "n": name})
    if row:
        return row
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO strategies
             (user_id, name, description, type, segment, status,
              allocation_mode, allocation_value, total_budget_inr, created_at, updated_at)
           VALUES (:u, :n, :d, 'agentic', :s, 'active', 'fixed_rupee', :av, :tb, :ts, :ts)""",
        {"u": user_id, "n": name, "s": segment, "d": description,
         "av": budget, "tb": day_cap, "ts": now})
    log.info("self_managed_strategy_created", uid=uid, name=name)
    return await db.query_one(q, {"u": user_id, "n": name})


def sizing(row: dict[str, Any] | None) -> tuple[float, float, float]:
    """(per-ticket budget, one-lot ceiling, daily premium cap) for an account.
    The one-lot ceiling keeps the env's ratio to the budget (Rs 2,000 : Rs 1,000),
    so raising the per-ticket amount on the card raises the headroom with it."""
    row = row or {}
    budget = float(row.get("allocation_value") or 0) or BUDGET_INR
    day = (float(row["total_budget_inr"]) if row.get("total_budget_inr") is not None
           else DAY_RISK_INR)
    ticket_max = budget * TICKET_MAX_INR / BUDGET_INR if BUDGET_INR > 0 else TICKET_MAX_INR
    return budget, ticket_max, day


# ── Bookkeeping ───────────────────────────────────────────────────────────────

async def _today_state(uid: str) -> tuple[int, float, set[tuple[str, str]], set[str]]:
    """(tickets taken today, premium spent today, open (underlying, side) keys,
    symbols traded today), counted from the books so a restart cannot reset the
    daily caps. Raises on a DB error — the caller then takes nothing."""
    from app.repositories import users as users_data
    user_id = await users_data.ensure_user(uid)
    day = _now().date().isoformat()
    opened = await db.query(
        "SELECT symbol, meta_json, entry_price, qty FROM paper_positions "
        "WHERE user_id=:u AND generator=:g AND status='OPEN'", {"u": user_id, "g": GENERATOR})
    closed = await db.query(
        "SELECT symbol, entry_price, qty FROM paper_trades WHERE user_id=:u AND generator=:g "
        "AND DATE(CONVERT_TZ(entry_time,'+00:00','+05:30'))=:d",
        {"u": user_id, "g": GENERATOR, "d": day})
    spent = sum(float(r.get("entry_price") or 0) * float(r.get("qty") or 0)
                for r in list(opened) + list(closed))
    open_keys: set[tuple[str, str]] = set()
    for r in opened:
        try:
            m = json.loads(r.get("meta_json") or "{}")
            open_keys.add((m.get("underlying", ""), m.get("side", "")))
        except Exception:  # noqa: BLE001
            pass
    traded = {r["symbol"] for r in opened} | {r["symbol"] for r in closed}
    return len(opened) + len(closed), spent, open_keys, traded


async def _delivery_capacity(uid: str) -> float:
    """Rupees available for a physical delivery: the env override, else the
    account's available paper cash. Unreadable ⇒ 0 ⇒ no stock option passes."""
    if DELIVERY_CAPACITY_INR > 0:
        return DELIVERY_CAPACITY_INR
    try:
        from . import paper_broker
        from .user_context import using_uid
        with using_uid(uid):
            cash = await paper_broker.get_available_cash()
        for k in ("available", "availableCash", "available_cash", "cash", "current_corpus"):
            if cash.get(k) is not None:
                return float(cash[k])
    except Exception as e:  # noqa: BLE001
        log.warning("expiry_rocket_capacity_unreadable", uid=uid, err=str(e)[:100])
    return 0.0


async def _record(c: dict[str, Any], taken_by: str | None = None) -> None:
    await db.execute(
        """INSERT INTO expiry_rocket_signals
             (day, symbol, trading_sym, underlying, side, strike, first_seen, prev_close,
              ltp, mult, spot_dist_pct, und_move_pct, oi_boost, lot, delivery_inr, score, taken_by)
           VALUES (:d,:s,:ts,:u,:sd,:k,:t,:p,:l,:m,:dist,:mv,:oi,:lot,:del,:sc,:tb)
           ON DUPLICATE KEY UPDATE
             taken_by = COALESCE(expiry_rocket_signals.taken_by, VALUES(taken_by))""",
        {"d": _now().date().isoformat(), "s": c["symbol"], "ts": c["trading_sym"],
         "u": c["underlying"], "sd": c["side"], "k": c["strike"],
         "t": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
         "p": round(c["prev_close"], 2), "l": round(c["ltp"], 2), "m": round(c["mult"], 2),
         "dist": round(c["spot_dist_pct"], 3),
         "mv": None if c.get("und_move_pct") is None else round(c["und_move_pct"], 3),
         "oi": round(float(c.get("oi_boost") or 0), 3), "lot": c["lot"],
         "del": delivery_inr(c), "sc": round(score(c), 4), "tb": taken_by})


# ── Jobs ─────────────────────────────────────────────────────────────────────

async def scan(uids: list[str]) -> int:
    """Find tickets, record ALL valid ones, enter the best for each account."""
    if not ENABLED:
        return 0
    now = _now()
    if not (_hm(ENTRY_START) <= _minutes(now) < _hm(ENTRY_END)):
        return 0
    contracts = contracts_expiring_today(now)
    if not contracts:
        return 0
    await _ensure()
    from . import samco3

    # Each account's card: only ACTIVE rows trade, at the card's sizing.
    accounts: dict[str, dict[str, Any]] = {}
    for uid in uids:
        try:
            row = await strategy_for(uid)
        except Exception as e:  # noqa: BLE001 — unreadable card ⇒ take nothing
            log.warning("expiry_rocket_strategy_unreadable", uid=uid, err=str(e)[:120])
            continue
        if row and row.get("status") == "active":
            accounts[uid] = row
        elif (now.date().isoformat(), uid) not in _off_logged:
            _off_logged.add((now.date().isoformat(), uid))
            log.info("expiry_rocket_strategy_off", uid=uid,
                     status=(row or {}).get("status"))
    if not accounts:
        return 0
    # Pre-filter at the most generous account's sizing; each account re-checks
    # at its own below.
    wide_budget = max(sizing(r)[0] for r in accounts.values())
    wide_max = max(sizing(r)[1] for r in accounts.values())

    # Stage 1 — every underlying's spot, in batches (≤ ~220 quotes).
    spot_toks = sorted({c["spot_token"] for c in contracts if c.get("spot_token")})
    spot: dict[str, float] = {}
    spot_chg: dict[str, float] = {}
    for i in range(0, len(spot_toks), 50):
        for q in await samco3.multi_quote(spot_toks[i:i + 50]):
            if q.get("ltp"):
                spot[q["token"]] = float(q["ltp"])
                spot_chg[q["token"]] = float(q.get("changePct") or 0)
    movers = select_movers(contracts, spot_chg)
    if not movers:
        _breakout_streak.clear()
        return 0

    # Stage 2 — per mover: full quote for day high/low/volume (breakout), and
    # the option chain for OI. Bounded by the number of movers, not contracts.
    und_info: dict[str, dict[str, Any]] = {}
    tok_of = {c["underlying"]: c["spot_token"] for c in contracts if c.get("spot_token")}
    for u in movers:
        info: dict[str, Any] = {"move": spot_chg.get(tok_of.get(u, ""), 0.0)}
        try:
            q = await samco3.get_quote(tok_of[u])
            info.update(ltp=float(q.get("ltp") or 0), high=float(q.get("high") or 0),
                        low=float(q.get("low") or 0), volume=float(q.get("volume") or 0))
        except Exception:  # noqa: BLE001
            info.update(ltp=spot.get(tok_of.get(u, ""), 0.0), high=0.0, low=0.0, volume=0.0)
        try:
            from app.services.grpc import grpc_client
            ch = await grpc_client.get_option_chain(u, _expiry_epoch_today(now))
            oi: dict[tuple[float, str], float] = {}
            for row in ch.get("strPr") or []:
                k = float(row.get("prc") or 0)
                oi[(k, "CE")] = float((row.get("ce") or {}).get("oi") or 0)
                oi[(k, "PE")] = float((row.get("pe") or {}).get("oi") or 0)
            info["oi"] = oi
            vals = [v for v in oi.values() if v > 0]
            info["oi_median"] = statistics.median(vals) if vals else 0.0
        except Exception:  # noqa: BLE001 — no chain ⇒ no OI boost, never a refusal
            info["oi"], info["oi_median"] = {}, 0.0
        und_info[u] = info
    vols = sorted(i["volume"] for i in und_info.values() if i.get("volume"))

    # Breakout must HOLD: seen on this scan and the previous one (~20s apart).
    seen_now: set[tuple[str, str]] = set()
    for u, info in und_info.items():
        for side in ("CE", "PE"):
            if breakout_now(side, info.get("ltp", 0), info.get("high", 0), info.get("low", 0)):
                seen_now.add((u, side))
    for key in list(_breakout_streak):
        if key not in seen_now:
            _breakout_streak.pop(key, None)
    for key in seen_now:
        _breakout_streak[key] = _breakout_streak.get(key, 0) + 1

    # Near-the-money strikes of the movers only, strongest mover and nearest
    # strike first, capped — so a cap trims quiet far strikes, never the live ones.
    near: list[dict[str, Any]] = []
    rank = {u: i for i, u in enumerate(movers)}
    for c in contracts:
        u = c["underlying"]
        if u not in und_info or c["strike"] <= 0:
            continue
        s = und_info[u].get("ltp") or spot.get(c.get("spot_token") or "")
        if not s:
            continue
        dist = (c["strike"] - s) / s * 100.0
        band = INDEX_BAND_PCT if is_index(u) else STOCK_BAND_PCT
        if abs(dist) > band:
            continue
        info = und_info[u]
        # OI squeeze: writers at this strike (and the next one out) relative to
        # the chain's median — heavy opposing OI that spot is walking through.
        oi = info.get("oi") or {}
        med = info.get("oi_median") or 0.0
        here = oi.get((c["strike"], c["side"]), 0.0)
        oi_boost = min(1.0, here / med - 1.0) if (med and here > med) else 0.0
        density = (c["strike_gap"] / s * 100.0) if c.get("strike_gap") else 0.0
        density_boost = max(0.0, min(0.5, (2.0 - density) / 4.0)) if density else 0.0
        vol = info.get("volume") or 0.0
        volume_boost = (sum(1 for v in vols if v <= vol) / len(vols)) * 0.5 if vols and vol else 0.0
        near.append({**c, "spot_dist_pct": dist, "und_move_pct": info["move"],
                     "oi_boost": oi_boost, "density_boost": density_boost,
                     "volume_boost": volume_boost,
                     "breakout_held": _breakout_streak.get((u, c["side"]), 0) >= 2})
    near.sort(key=lambda c: (rank[c["underlying"]], abs(c["spot_dist_pct"])))
    if len(near) > MAX_OPTION_QUOTES:
        log.info("expiry_rocket_quote_cap", candidates=len(near), kept=MAX_OPTION_QUOTES)
        near = near[:MAX_OPTION_QUOTES]

    # Stage 3 — quote the option strikes; keep those at the multiple.
    by_tok = {c["symbol"]: c for c in near}
    toks = list(by_tok)
    triggers: list[dict[str, Any]] = []
    for i in range(0, len(toks), 50):
        for q in await samco3.multi_quote(toks[i:i + 50]):
            c = by_tok.get(q.get("token") or "")
            ltp = float(q.get("ltp") or 0)
            chg = q.get("changePct")
            if not c or ltp <= 0 or chg is None or float(chg) <= -100:
                continue
            prev = ltp / (1.0 + float(chg) / 100.0)
            c = {**c, "ltp": ltp, "prev_close": prev, "mult": (ltp / prev) if prev else 0.0}
            if evaluate(c, budget=wide_budget, ticket_max=wide_max) in (None, "gapped_at_open"):
                triggers.append(c)

    # Stage 4 — the day's OPEN (gap check) only for the few that survived.
    valid: list[dict[str, Any]] = []
    for c in triggers:
        try:
            q = await samco3.get_quote(c["symbol"])
            c["open"] = float(q.get("open") or 0) or None
        except Exception:  # noqa: BLE001
            c["open"] = None
        if evaluate(c, budget=wide_budget, ticket_max=wide_max) is None:
            valid.append(c)
            await _record(c)
    if not valid:
        return 0

    from .user_context import using_uid
    placed = 0
    for uid, row in accounts.items():
        budget, ticket_max, day_cap = sizing(row)
        try:
            n_today, spent, open_keys, traded = await _today_state(uid)
        except Exception as e:  # noqa: BLE001 — unknown count ⇒ take nothing
            log.warning("expiry_rocket_state_unreadable", uid=uid, err=str(e)[:120])
            continue
        slots = MAX_TRADES_DAY - n_today
        room = day_cap - spent
        if slots <= 0 or room <= 0:
            continue
        cap = await _delivery_capacity(uid) if REQUIRE_DELIVERY_CAPACITY else None
        # Tickets are taken one at a time so each one sees the room the
        # previous one left: Rs 5,000/day holds even when every lot costs Rs 2,000.
        while slots > 0 and room > 0:
            ok = [c for c in valid if evaluate(c, budget=budget, ticket_max=ticket_max,
                                               day_room=room, delivery_capacity=cap) is None]
            got = pick(ok, slots=1, open_keys=open_keys, traded_syms=traded)
            if not got:
                break
            c = got[0]
            lots = lots_for(c["ltp"], c["lot"], budget, ticket_max)
            with using_uid(uid):
                entered = await _enter(uid, c, lots=lots, strategy_id=int(row["id"]))
            traded.add(c["symbol"])
            open_keys.add((c["underlying"], c["side"]))
            if entered:
                placed += 1
                slots -= 1
                room -= ticket_cost(c["ltp"], c["lot"], lots)
                await _record(c, taken_by=uid)
    return placed


async def _enter(uid: str, c: dict[str, Any], *, lots: int, strategy_id: int | None) -> bool:
    from . import paper_broker
    qty = lots * c["lot"]
    kind = "index" if is_index(c["underlying"]) else "stock"
    try:
        await paper_broker.open_position(
            # NRML, not MIS: the 15:10 MIS cutoff must not flatten a ticket
            # that is meant to run to 15:30 / settlement. Paper only — see the
            # real-money caveat in the module docstring.
            symbol=c["symbol"], exchange=c["exchange"], product="NRML", side="BUY",
            qty=qty, entry_price=c["ltp"],
            order_id=f"ROCKET-{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}",
            thesis=(f"hero-or-zero {c['trading_sym']} {c['mult']:.1f}x prev close, "
                    f"{c['underlying']} {c.get('und_move_pct') or 0:+.1f}%; ratchet from "
                    f"{RATCHET_ARM_MULT:.0f}x, {'settle 15:40' if kind == 'index' else 'exit ' + STOCK_EXIT}"),
            meta={"underlying": c["underlying"], "side": c["side"], "kind": kind,
                  "tradingSymbol": c["trading_sym"], "strike": c["strike"],
                  "prevClose": round(c["prev_close"], 2), "mult": round(c["mult"], 2),
                  "spotDistPct": round(c["spot_dist_pct"], 3),
                  "undMovePct": c.get("und_move_pct"), "oiBoost": c.get("oi_boost"),
                  "deliveryInr": delivery_inr(c), "lots": lots, "peak": c["ltp"]},
            lot_size=c["lot"], generator=GENERATOR, strategy_id=strategy_id)
    except Exception as e:  # noqa: BLE001
        log.error("expiry_rocket_entry_failed", uid=uid, symbol=c["trading_sym"], err=str(e)[:160])
        return False
    log.info("expiry_rocket_entered", uid=uid, symbol=c["trading_sym"], token=c["symbol"], kind=kind,
             entry=c["ltp"], qty=qty, cost=round(c["ltp"] * qty), mult=round(c["mult"], 2),
             und_move=c.get("und_move_pct"), delivery_inr=delivery_inr(c))
    return True


async def manage(uids: list[str]) -> int:
    """Ratchet, stock exit at STOCK_EXIT, index settlement at INDEX_SETTLE.
    Nothing else touches these positions. Deliberately ignores the strategy
    card's ON/OFF: switching the card off stops new tickets, never the exit of
    one already open."""
    if not ENABLED:
        return 0
    from . import paper_broker, samco3
    from .user_context import using_uid
    from app.repositories import users as users_data
    now = _now()
    mins = _minutes(now)
    closed = 0
    for uid in uids:
        user_id = await users_data.ensure_user(uid)
        rows = await db.query(
            "SELECT id, symbol, entry_price, meta_json FROM paper_positions WHERE user_id=:u "
            "AND generator=:g AND status='OPEN'", {"u": user_id, "g": GENERATOR})
        if not rows:
            continue
        ltp_by = {q.get("token"): float(q.get("ltp") or 0)
                  for q in await samco3.multi_quote([r["symbol"] for r in rows])}
        for r in rows:
            entry = float(r["entry_price"])
            ltp = ltp_by.get(r["symbol"], 0.0)
            try:
                meta = json.loads(r.get("meta_json") or "{}")
            except Exception:  # noqa: BLE001
                meta = {}
            kind = meta.get("kind") or ("index" if is_index(meta.get("underlying", "")) else "stock")
            peak = max(float(meta.get("peak") or entry), ltp)
            if ltp > 0 and peak > float(meta.get("peak") or 0):
                meta["peak"] = peak
                await db.execute("UPDATE paper_positions SET meta_json=:m WHERE id=:id",
                                 {"m": json.dumps(meta), "id": r["id"]})
            reason = None
            floor = ratchet_floor(entry, peak)
            if floor is not None and 0 < ltp <= floor:
                reason = "ROCKET_LOCK"                     # the ratchet locked profit
            elif kind == "stock" and mins >= _hm(STOCK_EXIT):
                reason = "EOD_SQUAREOFF"
            elif kind == "index" and mins >= _hm(INDEX_SETTLE):
                reason = "EXPIRY_SETTLED"
            if not reason:
                continue
            with using_uid(uid):
                try:
                    await paper_broker.close_position(r["symbol"], reason)
                    closed += 1
                    log.info("expiry_rocket_exit", uid=uid, symbol=r["symbol"], reason=reason,
                             entry=entry, peak=round(peak, 2), ltp=ltp,
                             floor=None if floor is None else round(floor, 2))
                except Exception as e:  # noqa: BLE001
                    log.error("expiry_rocket_exit_failed", uid=uid, symbol=r["symbol"],
                              reason=reason, err=str(e)[:160])
    return closed
