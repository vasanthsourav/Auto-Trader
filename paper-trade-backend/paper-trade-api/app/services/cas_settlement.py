"""Closing-auction (CAS) settlement — expiry-day recorder + paper leg. PAPER ONLY.

Why (2026-10-07): expiring index options settle on the index CLOSE, and the close
is set by the cash market's closing auction. On 6-Oct the NIFTY index froze at
22,717.7 from 15:15 to 15:28 while the auction ran, then printed 22,776.1 at
15:29. The NIFTY 22700 CE 06OCT, worth ~18 on the frozen print and trading ~28-31,
settled at intrinsic 76.1 (LTP 75.95, +188% on the day). Oct futures moved only
~+10-25 during the auction; the auction close itself was the surprise. The
expiry-rocket could not see it: 2.88x < its 3x trigger, after its entry window,
and its breakout check reads the frozen index.

Samco's quote overview carries the auction's state: ``indClsPrc`` (indicative
close), ``imbQty``, ``refLmtPrc``, ``casKey``. Our shared quote query never asked
for them, so this module has its own (``_Q_CAS``) rather than widening the query
every other strategy depends on.

THE RECORDER IS THE DELIVERABLE. Three things are unknown and only live data can
answer them — the expired weekly's own price path is NOT kept by Samco's chart
API ("No Data Found"), so a missed day is lost for good:
  1. when ``indClsPrc`` first populates (and whether it does for BSE/SENSEX —
     ``casKey`` is Samco's flag, not proof the exchange runs an auction);
  2. how far it wanders before the final print;
  3. whether expiring options lag it long enough to trade before F&O's 15:30
     close.
``cas_ticks`` holds every tick (index auction fields + expiring strikes near the
indicative close, bid/ask for the in-the-money-at-indicative ones), including
ticks where ``indClsPrc`` is still empty. ``cas_candidates`` holds every
contract evaluated against the entry rule, taken or not — the
``expiry_rocket_signals`` pattern, so EDGE_MULT is tuned from evidence.

PAPER LEG (a passenger, wrapped so it can never cost a tick's data):
  * Gate on DATA, not the clock: an underlying is tradable once ``indClsPrc`` > 0
    on ≥ 2 consecutive ticks. Entries stop at 15:30:00 (exclusive) — F&O trades
    until 15:30 (operator, 2026-10-07).
  * Buy when settlement-at-indicative ≥ EDGE_MULT × ask and the gap is ≥
    MIN_EDGE_PCT of the index. EDGE_MULT = 1.3 is an UNPROVEN starting value.
  * Rocket sizing (Rs 1,000/ticket, whole lots, one lot may cost up to 2x), max
    MAX_TRADES_DAY a day, one per (underlying, side), never the same contract twice
    — a swinging indicative close must not churn tickets.
  * Held to settlement: EXPIRY_SETTLED from SETTLE_AT, like the rocket. The paper
    fill uses the option's LTP (paper_broker always does), so the book is
    optimistic on wide spreads — ``ask_at_entry`` and the intrinsic at the
    OFFICIAL close are stored in meta and in cas_candidates; those are the truth.
  * Self-managed: generator ``cas-settle`` is in paper_broker.SELF_MANAGED_GENERATORS,
    so the monitor never adopts it and the 15:10 / 15:25 sweeps never flatten it.
  * Dashboard card "CAS Settlement" (expiry_rocket.strategy_for): OFF stops new
    tickets only; settlement always runs.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import structlog

from app.database import client as db
from . import expiry_rocket as R

log = structlog.get_logger("cas-settle")

GENERATOR = "cas-settle"
STRATEGY_NAME = "CAS Settlement"
STRATEGY_SEGMENT = "CAS"     # auto_trader matches nothing to it (see expiry_rocket)

ENABLED = os.getenv("ITB_CAS_SETTLE", "0") == "1"           # recorder
PAPER = os.getenv("ITB_CAS_PAPER", "0") == "1"              # paper entries
RECORD_START = os.getenv("ITB_CAS_RECORD_START", "15:00:00")
ENTRY_END = os.getenv("ITB_CAS_ENTRY_END", "15:30:00")      # exclusive
RECORD_END = os.getenv("ITB_CAS_RECORD_END", "15:36:00")
SETTLE_AT = os.getenv("ITB_CAS_SETTLE_AT", "15:40:00")
BAND_PCT = float(os.getenv("ITB_CAS_BAND_PCT", "1.0"))      # record strikes within this of the reference
DEPTH_PER_SIDE = int(os.getenv("ITB_CAS_DEPTH_PER_SIDE", "3"))
EDGE_MULT = float(os.getenv("ITB_CAS_EDGE_MULT", "1.3"))
MIN_EDGE_PCT = float(os.getenv("ITB_CAS_MIN_EDGE_PCT", "0.01"))   # of the index: NIFTY ~2.3 pts
STREAK_NEEDED = int(os.getenv("ITB_CAS_STREAK", "2"))
MAX_TRADES_DAY = int(os.getenv("ITB_CAS_MAX_TRADES_DAY", "3"))
BUDGET_INR = float(os.getenv("ITB_CAS_BUDGET_INR", "1000"))
DAY_CAP_INR = float(os.getenv("ITB_CAS_DAY_CAP_INR", "3000"))

_Q_CAS = """
query fetchData($getQuoteOverviewRequest: GetQuoteOverviewRequest!) {
  getQuoteOverview(getQuoteOverviewRequest: $getQuoteOverviewRequest) {
    cd msg
    res { sym ltp c bp ap lTT casKey indClsPrc imbQty refLmtPrc }
  }
}
"""

_DDL_TICKS = """
CREATE TABLE IF NOT EXISTS cas_ticks (
  id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  ts          DATETIME(3)   NOT NULL,
  day         DATE          NOT NULL,
  underlying  VARCHAR(32)   NOT NULL,
  kind        VARCHAR(8)    NOT NULL,
  symbol      VARCHAR(32)   NOT NULL,
  trading_sym VARCHAR(64)   NULL,
  side        VARCHAR(2)    NULL,
  strike      DECIMAL(12,2) NULL,
  ltp         DECIMAL(14,2) NULL,
  bid         DECIMAL(14,2) NULL,
  ask         DECIMAL(14,2) NULL,
  ind_cls     DECIMAL(14,2) NULL,
  imb_qty     BIGINT        NULL,
  ref_lmt     DECIMAL(14,2) NULL,
  cas_key     VARCHAR(8)    NULL,
  ltt         VARCHAR(40)   NULL,
  KEY idx_day_und (day, underlying, ts),
  KEY idx_day_sym (day, symbol, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_DDL_CANDIDATES = """
CREATE TABLE IF NOT EXISTS cas_candidates (
  id           BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  ts           DATETIME(3)   NOT NULL,
  day          DATE          NOT NULL,
  underlying   VARCHAR(32)   NOT NULL,
  symbol       VARCHAR(32)   NOT NULL,
  trading_sym  VARCHAR(64)   NULL,
  side         VARCHAR(2)    NOT NULL,
  strike       DECIMAL(12,2) NOT NULL,
  spot_ltp     DECIMAL(14,2) NULL,
  ind_cls      DECIMAL(14,2) NOT NULL,
  value_at_ind DECIMAL(14,2) NOT NULL,
  ltp          DECIMAL(14,2) NULL,
  bid          DECIMAL(14,2) NULL,
  ask          DECIMAL(14,2) NULL,
  edge_ratio   DECIMAL(10,3) NULL,
  reason       VARCHAR(32)   NULL,
  taken_by     VARCHAR(64)   NULL,
  KEY idx_day_sym (day, symbol, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_ready = False
_streak: dict[str, int] = {}                 # underlying -> consecutive ticks with indClsPrc > 0
_streak_day: list[str] = [""]


# ── Pure logic — tested ──────────────────────────────────────────────────────

def _secs(s: str) -> int:
    parts = [int(p) for p in s.split(":")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _now_secs(now: datetime) -> int:
    return now.hour * 3600 + now.minute * 60 + now.second


def _f(v: Any) -> float:
    try:
        return float(v) if v not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def settlement_value(side: str, strike: float, close: float) -> float:
    """What an expiring index option pays at `close`."""
    return max(0.0, close - strike) if side == "CE" else max(0.0, strike - close)


def depth_strikes(contracts: list[dict[str, Any]], ref: float,
                  per_side: int = DEPTH_PER_SIDE) -> list[dict[str, Any]]:
    """The contracts worth a bid/ask read: in the money AT THE INDICATIVE CLOSE
    and nearest it — CEs just below, PEs just above. Those are the ones the
    auction can re-value while the frozen index says they are worth little."""
    ce = sorted((c for c in contracts if c["side"] == "CE" and 0 < c["strike"] < ref),
                key=lambda c: ref - c["strike"])[:per_side]
    pe = sorted((c for c in contracts if c["side"] == "PE" and c["strike"] > ref),
                key=lambda c: c["strike"] - ref)[:per_side]
    return ce + pe


def evaluate(c: dict[str, Any], ind_cls: float, *, edge_mult: float = EDGE_MULT,
             min_edge_pct: float = MIN_EDGE_PCT) -> tuple[str | None, float, float | None]:
    """(reason or None if tradable, value at the indicative close, value/ask)."""
    value = settlement_value(c["side"], c["strike"], ind_cls)
    ask = _f(c.get("ask"))
    if ask <= 0:
        return "no_ask", value, None
    ratio = value / ask
    if value <= 0:
        return "otm_at_indicative", value, ratio
    if ratio < edge_mult - 1e-9:
        return "edge_below_mult", value, ratio
    if value - ask < ind_cls * min_edge_pct / 100.0 - 1e-9:
        return "edge_below_min", value, ratio
    return None, value, ratio


def update_streak(streak: dict[str, int], underlying: str, ind_cls: float) -> int:
    streak[underlying] = streak.get(underlying, 0) + 1 if ind_cls > 0 else 0
    return streak[underlying]


# ── IO ───────────────────────────────────────────────────────────────────────

async def _ensure() -> None:
    global _ready
    if not _ready:
        await db.execute(_DDL_TICKS)
        await db.execute(_DDL_CANDIDATES)
        _ready = True


async def _cas_quote(token: str) -> dict[str, Any]:
    """Quote in the old overview field names. The public Trade API does not
    document the closing-auction fields (indicative close, imbalance), so the
    CAS recorder has nothing to record in this build (keep ITB_CAS_SETTLE=0);
    ltp / last-trade time still work for callers such as entry_watch."""
    from datetime import datetime, timedelta, timezone
    from . import samco3
    q = await samco3.get_quote(token)
    if not q:
        return {}
    ltt = q.get("lastTradedTime") or 0
    ltt_txt = (datetime.fromtimestamp(ltt, timezone(timedelta(hours=5, minutes=30)))
               .strftime("%d %b %Y, %I:%M:%S %p") if ltt else None)
    return {"ltp": q.get("ltp"), "lTT": ltt_txt, "sym": q.get("token")}


async def _insert_ticks(rows: list[dict[str, Any]]) -> None:
    """One multi-row INSERT per tick — ~35 rows every 5 s."""
    if not rows:
        return
    cols = ("ts", "day", "underlying", "kind", "symbol", "trading_sym", "side", "strike",
            "ltp", "bid", "ask", "ind_cls", "imb_qty", "ref_lmt", "cas_key", "ltt")
    values, params = [], {}
    for i, r in enumerate(rows):
        values.append("(" + ",".join(f":{c}{i}" for c in cols) + ")")
        for c in cols:
            params[f"{c}{i}"] = r.get(c)
    await db.execute(f"INSERT INTO cas_ticks ({','.join(cols)}) VALUES {','.join(values)}", params)


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


async def _record_underlying(u: str, contracts: list[dict[str, Any]],
                             now: datetime) -> dict[str, Any] | None:
    """Record one tick for one index; return the snapshot the paper leg needs."""
    from . import samco3
    spot_tok = R.INDEX_SPOT.get(u)
    if not spot_tok:
        return None
    day, ts = now.date().isoformat(), _ts()
    q = await _cas_quote(spot_tok)
    spot = _f(q.get("ltp"))
    ind_cls = _f(q.get("indClsPrc"))
    rows: list[dict[str, Any]] = [{
        "ts": ts, "day": day, "underlying": u, "kind": "index", "symbol": spot_tok,
        "ltp": spot or None, "ind_cls": ind_cls or None,
        "imb_qty": int(_f(q.get("imbQty"))) if q.get("imbQty") not in (None, "") else None,
        "ref_lmt": _f(q.get("refLmtPrc")) or None,
        "cas_key": (q.get("casKey") or None), "ltt": q.get("lTT")}]
    ref = ind_cls or spot
    if ref <= 0:
        await _insert_ticks(rows)
        return None

    near = [c for c in contracts if c["strike"] > 0 and abs(c["strike"] - ref) / ref * 100.0 <= BAND_PCT]
    ltp_by: dict[str, float] = {}
    toks = [c["symbol"] for c in near]
    for i in range(0, len(toks), 50):
        for qq in await samco3.multi_quote(toks[i:i + 50]):
            ltp_by[qq.get("token") or ""] = _f(qq.get("ltp"))
    depth: dict[str, dict[str, Any]] = {}
    for c in depth_strikes(contracts, ref):
        try:
            dq = await _cas_quote(c["symbol"])
        except Exception as e:  # noqa: BLE001 — one contract's depth never costs the tick
            log.warning("cas_depth_quote_failed", symbol=c["trading_sym"], err=str(e)[:100])
            continue
        depth[c["symbol"]] = {**c, "ltp": _f(dq.get("ltp")) or ltp_by.get(c["symbol"]),
                              "bid": _f(dq.get("bp")) or None, "ask": _f(dq.get("ap")) or None}
    for c in near:
        d = depth.get(c["symbol"], {})
        rows.append({"ts": ts, "day": day, "underlying": u, "kind": "option",
                     "symbol": c["symbol"], "trading_sym": c["trading_sym"], "side": c["side"],
                     "strike": c["strike"], "ltp": d.get("ltp") or ltp_by.get(c["symbol"]) or None,
                     "bid": d.get("bid"), "ask": d.get("ask")})
    for sym, d in depth.items():                     # depth strikes outside the band still recorded
        if sym not in {c["symbol"] for c in near}:
            rows.append({"ts": ts, "day": day, "underlying": u, "kind": "option",
                         "symbol": sym, "trading_sym": d["trading_sym"], "side": d["side"],
                         "strike": d["strike"], "ltp": d.get("ltp"), "bid": d.get("bid"),
                         "ask": d.get("ask")})
    await _insert_ticks(rows)
    return {"underlying": u, "spot": spot, "ind_cls": ind_cls, "ts": ts, "day": day,
            "depth": list(depth.values())}


async def _today_state(user_id: int, day: str) -> tuple[int, float, set[tuple[str, str]], set[str]]:
    opened = await db.query(
        "SELECT symbol, meta_json, entry_price, qty FROM paper_positions "
        "WHERE user_id=:u AND generator=:g AND status='OPEN'", {"u": user_id, "g": GENERATOR})
    closed = await db.query(
        "SELECT symbol, entry_price, qty FROM paper_trades WHERE user_id=:u AND generator=:g "
        "AND DATE(CONVERT_TZ(entry_time,'+00:00','+05:30'))=:d",
        {"u": user_id, "g": GENERATOR, "d": day})
    spent = sum(_f(r.get("entry_price")) * _f(r.get("qty")) for r in list(opened) + list(closed))
    keys: set[tuple[str, str]] = set()
    for r in opened:
        try:
            m = json.loads(r.get("meta_json") or "{}")
            keys.add((m.get("underlying", ""), m.get("side", "")))
        except Exception:  # noqa: BLE001
            pass
    traded = {r["symbol"] for r in opened} | {r["symbol"] for r in closed}
    return len(opened) + len(closed), spent, keys, traded


async def _trade(snap: dict[str, Any], uids: list[str]) -> int:
    """Evaluate the depth contracts, record every one, take the best per account."""
    from . import paper_broker
    from .user_context import using_uid
    from app.repositories import users as users_data
    ind = snap["ind_cls"]
    evaluated = []
    for c in snap["depth"]:
        reason, value, ratio = evaluate(c, ind)
        evaluated.append((c, reason, value, ratio))
    for c, reason, value, ratio in evaluated:
        await db.execute(
            """INSERT INTO cas_candidates (ts, day, underlying, symbol, trading_sym, side, strike,
                 spot_ltp, ind_cls, value_at_ind, ltp, bid, ask, edge_ratio, reason)
               VALUES (:ts,:d,:u,:s,:t,:sd,:k,:sp,:ic,:v,:l,:b,:a,:r,:why)""",
            {"ts": snap["ts"], "d": snap["day"], "u": snap["underlying"], "s": c["symbol"],
             "t": c["trading_sym"], "sd": c["side"], "k": c["strike"], "sp": snap["spot"] or None,
             "ic": ind, "v": round(value, 2), "l": c.get("ltp"), "b": c.get("bid"),
             "a": c.get("ask"), "r": None if ratio is None else round(ratio, 3), "why": reason})
    valid = sorted((x for x in evaluated if x[1] is None), key=lambda x: -(x[3] or 0))
    if not valid:
        return 0
    placed = 0
    for uid in uids:
        try:
            row = await R.strategy_for(
                uid, name=STRATEGY_NAME, segment=STRATEGY_SEGMENT, budget=BUDGET_INR,
                day_cap=DAY_CAP_INR,
                description=("Expiry day: buys index options the closing auction has "
                             "re-valued (indicative close vs ask), held to settlement. Paper only."))
            if not row or row.get("status") != "active":
                continue
            budget, ticket_max, day_cap = R.sizing(row)
            user_id = await users_data.ensure_user(uid)
            n, spent, keys, traded = await _today_state(user_id, snap["day"])
        except Exception as e:  # noqa: BLE001 — unknown state ⇒ take nothing
            log.warning("cas_state_unreadable", uid=uid, err=str(e)[:120])
            continue
        for c, _reason, value, ratio in valid:
            if n >= MAX_TRADES_DAY:
                break
            key = (snap["underlying"], c["side"])
            if key in keys or c["symbol"] in traded:
                continue
            ask = _f(c.get("ask"))
            lots = R.lots_for(ask, c["lot"], budget, ticket_max)
            cost = R.ticket_cost(ask, c["lot"], lots)
            if lots < 1 or spent + cost > day_cap + 1e-9:
                continue
            try:
                with using_uid(uid):
                    await paper_broker.open_position(
                        symbol=c["symbol"], exchange=c["exchange"], product="NRML", side="BUY",
                        qty=lots * c["lot"], entry_price=ask,
                        order_id=f"CAS-{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}",
                        thesis=(f"CAS settlement {c['trading_sym']}: indicative close {ind:.2f} "
                                f"values it {value:.2f} vs ask {ask:.2f} ({ratio:.2f}x); "
                                f"held to settlement"),
                        meta={"underlying": snap["underlying"], "side": c["side"], "kind": "index",
                              "tradingSymbol": c["trading_sym"], "strike": c["strike"],
                              "indClsAtEntry": ind, "spotAtEntry": snap["spot"],
                              "valueAtEntry": round(value, 2), "askAtEntry": ask,
                              "bidAtEntry": c.get("bid"), "ltpAtEntry": c.get("ltp"),
                              "edgeRatio": round(ratio or 0, 3), "lots": lots},
                        lot_size=c["lot"], generator=GENERATOR, strategy_id=int(row["id"]))
            except Exception as e:  # noqa: BLE001
                log.error("cas_entry_failed", uid=uid, symbol=c["trading_sym"], err=str(e)[:160])
                continue
            n += 1
            spent += cost
            keys.add(key)
            traded.add(c["symbol"])
            placed += 1
            await db.execute(
                "UPDATE cas_candidates SET taken_by=:uid WHERE day=:d AND symbol=:s AND ts=:ts",
                {"uid": uid, "d": snap["day"], "s": c["symbol"], "ts": snap["ts"]})
            log.info("cas_entered", uid=uid, symbol=c["trading_sym"], ask=ask, value=round(value, 2),
                     ratio=round(ratio or 0, 3), ind_cls=ind, spot=snap["spot"], lots=lots)
    return placed


async def settle(uids: list[str], now: datetime) -> int:
    """From SETTLE_AT: close every open cas-settle ticket as EXPIRY_SETTLED,
    storing the intrinsic at the official close in meta first."""
    from . import paper_broker
    from .user_context import using_uid
    from app.repositories import users as users_data
    closes: dict[str, float] = {}
    done = 0
    for uid in uids:
        user_id = await users_data.ensure_user(uid)
        rows = await db.query(
            "SELECT id, symbol, meta_json FROM paper_positions WHERE user_id=:u "
            "AND generator=:g AND status='OPEN'", {"u": user_id, "g": GENERATOR})
        for r in rows:
            try:
                meta = json.loads(r.get("meta_json") or "{}")
            except Exception:  # noqa: BLE001
                meta = {}
            u = meta.get("underlying", "")
            if u not in closes and R.INDEX_SPOT.get(u):
                try:
                    q = await _cas_quote(R.INDEX_SPOT[u])
                    closes[u] = _f(q.get("ltp")) or _f(q.get("c"))
                except Exception:  # noqa: BLE001
                    closes[u] = 0.0
            close = closes.get(u, 0.0)
            if close > 0:
                meta["officialClose"] = close
                meta["intrinsicAtClose"] = round(settlement_value(
                    meta.get("side", ""), float(meta.get("strike") or 0), close), 2)
                await db.execute("UPDATE paper_positions SET meta_json=:m WHERE id=:id",
                                 {"m": json.dumps(meta), "id": r["id"]})
            with using_uid(uid):
                try:
                    await paper_broker.close_position(r["symbol"], "EXPIRY_SETTLED")
                    done += 1
                    log.info("cas_settled", uid=uid, symbol=meta.get("tradingSymbol"),
                             ask_at_entry=meta.get("askAtEntry"), close=close,
                             intrinsic=meta.get("intrinsicAtClose"))
                except Exception as e:  # noqa: BLE001
                    log.error("cas_settle_failed", uid=uid, symbol=r["symbol"], err=str(e)[:160])
    return done


async def tick(uids: list[str]) -> None:
    """Every 5 s on index-expiry days: record, maybe trade, settle. Never raises."""
    if not ENABLED:
        return
    now = R._now()
    t = _now_secs(now)
    if t < _secs(RECORD_START):
        return
    contracts = [c for c in R.contracts_expiring_today(now) if R.is_index(c["underlying"])]
    if not contracts:
        return
    await _ensure()
    if _streak_day[0] != now.date().isoformat():
        _streak.clear()
        _streak_day[0] = now.date().isoformat()

    if t < _secs(RECORD_END):
        by_und: dict[str, list[dict[str, Any]]] = {}
        for c in contracts:
            by_und.setdefault(c["underlying"], []).append(c)
        for u, cs in by_und.items():
            try:
                snap = await _record_underlying(u, cs, now)
            except Exception as e:  # noqa: BLE001
                log.error("cas_record_failed", underlying=u, err=str(e)[:160])
                continue
            streak = update_streak(_streak, u, (snap or {}).get("ind_cls") or 0.0)
            if not (PAPER and snap and t < _secs(ENTRY_END) and streak >= STREAK_NEEDED):
                continue
            try:
                await _trade(snap, uids)
            except Exception as e:  # noqa: BLE001 — the paper leg never costs the recording
                log.error("cas_trade_failed", underlying=u, err=str(e)[:160])

    if t >= _secs(SETTLE_AT):
        try:
            await settle(uids, now)
        except Exception as e:  # noqa: BLE001
            log.error("cas_settle_sweep_failed", err=str(e)[:160])
