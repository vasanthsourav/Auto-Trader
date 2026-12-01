"""Risk Management System — BRD 4.5.1 pre-trade chain.

Single gatekeeper between every order intent (manual / template / agentic)
and the simulated exchange. The BRD prescribes ten checks, run in order:

  1. market_state         — exchange open, no event blackout
  2. symbol_validity      — symbol exists, contract not expired, qty>0
  3. funds_margin         — cash (CNC) or margin (MIS/F&O) available
  4. strategy_envelope    — trade fits in the strategy's allocated capital
  5. position_limits      — per-symbol max qty, concurrent-position cap
  6. concentration        — single-stock ≤ X% of portfolio (advisory)
  7. loss_limits          — daily / consecutive-loss circuits not tripped
  8. order_rate           — protects against runaway strategies
  9. price_band           — order price inside daily circuit (advisory)
 10. self_trade_prevention — opposing orders, same strategy + symbol

Failed checks return a structured rejection with ``step``, ``code``,
``reason``. Hard failures stop the chain immediately; advisory failures
are recorded but the order proceeds. Every rejection is audit-logged.

Phase 1 scope: equity Cash + ETF + F&O MIS. The result struct is
segment-aware so the same chain can extend to commodity / currency
without API churn.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any

import structlog

from . import halts as halts_mod
from . import allocation as allocation_svc
from . import paper_broker
from . import sectors as sectors_mod
from app.database import client as db
from app.repositories import audit as audit_repo
from app.repositories import corpus as corpus_data
from app.repositories import strategies as strategies_repo
from app.repositories import users as users_data
from config.config_context import config

log = structlog.get_logger("rms")


# ── Tunables ──────────────────────────────────────────────────────────


MAX_CONCURRENT_POSITIONS = config.trading.max_concurrent_positions
DEFAULT_MIS_LEVERAGE = 5.0
# Single-symbol concentration ceiling — advisory pass, hard reject above.
HARD_CONCENTRATION_PCT = 40.0
# Equity circuit-band proxy: reject if order price > X% off LTP.
EQUITY_PRICE_BAND_PCT = 20.0
# Order-rate cap (per-strategy, last 60s).
ORDER_RATE_LIMIT = 20
# Position-limit knobs (BRD 4.5.2).
MAX_QTY_PER_SYMBOL = config.trading.max_qty_per_symbol
MAX_SEGMENT_EXPOSURE_PCT = config.trading.max_segment_exposure_pct
MAX_SECTOR_EXPOSURE_PCT = config.trading.max_sector_exposure_pct
MAX_PORTFOLIO_EXPOSURE_PCT = config.trading.max_portfolio_exposure_pct


# ── Result types ──────────────────────────────────────────────────────


@dataclass
class StepResult:
    step: int
    name: str
    status: str            # pass | advisory_pass | fail | skipped
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RmsResult:
    ok: bool
    failed_step: int | None = None
    failed_code: str | None = None
    failed_reason: str | None = None
    steps: list[StepResult] = field(default_factory=list)

    def add(self, step: int, name: str, status: str, reason: str = "") -> None:
        self.steps.append(StepResult(step, name, status, reason))

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "failed_step": self.failed_step,
            "failed_code": self.failed_code,
            "failed_reason": self.failed_reason,
            "steps": [s.as_dict() for s in self.steps],
        }


# ── Order intent ──────────────────────────────────────────────────────


@dataclass
class OrderIntent:
    """Normalised order intent passed into the RMS chain.

    ``segment`` ∈ {equity_cash, equity_etf, equity_mis, fno}. ``ltp`` is
    the live mark used for funds / circuit / concentration math.
    """
    uid: str
    symbol: str
    side: str               # BUY | SELL
    qty: int
    segment: str
    product: str            # CNC | MIS | NRML
    order_type: str         # MARKET | LIMIT
    price: float | None     # LIMIT price (None for MARKET)
    ltp: float              # live LTP at submit
    exchange: str = "NSE"
    strategy_id: int | None = None
    expiry_iso: str | None = None     # F&O only


# ── Helpers ───────────────────────────────────────────────────────────


def _trade_value(intent: OrderIntent) -> float:
    px = intent.price if intent.order_type == "LIMIT" and intent.price else intent.ltp
    return float(px) * int(intent.qty)


def _margin_required(intent: OrderIntent) -> float:
    val = _trade_value(intent)
    if intent.product == "CNC":
        return val
    # MIS / NRML — leverage applies.
    return round(val / DEFAULT_MIS_LEVERAGE, 2)


def _ist_now() -> tuple[int, int, int]:
    """Returns (weekday 0=Mon, hour_ist, minute_ist)."""
    now = datetime.now(timezone.utc)
    total = now.hour * 60 + now.minute + 5 * 60 + 30
    h = (total // 60) % 24
    m = total % 60
    # day-of-week shift if IST wrapped past midnight UTC
    wd = now.weekday() if (now.hour * 60 + now.minute + 5 * 60 + 30) < 24 * 60 \
        else (now.weekday() + 1) % 7
    return wd, h, m


# ── Step bodies ───────────────────────────────────────────────────────


async def _step_market_state(intent: OrderIntent, r: RmsResult) -> bool:
    wd, h, m = _ist_now()
    if wd >= 5:
        r.add(1, "market_state", "fail", "weekend — exchange closed")
        return False
    # Equity 09:15-15:30 IST; F&O 09:15-15:30. Use a slightly broader
    # window so the chain can be exercised pre-open for previews; the
    # broker-layer fill simulator still needs a live LTP to proceed.
    mins = h * 60 + m
    if mins < 9 * 60 + 0 or mins > 15 * 60 + 30:
        r.add(1, "market_state", "fail",
              f"outside IST market window (now {h:02d}:{m:02d} IST)")
        return False
    halts_state = await halts_mod.is_event_blackout()
    if halts_state["blackout"]:
        r.add(1, "market_state", "fail",
              f"event blackout: {halts_state['event']['name']}")
        return False
    r.add(1, "market_state", "pass", f"IST {h:02d}:{m:02d} — open")
    return True


async def _step_symbol_validity(intent: OrderIntent, r: RmsResult) -> bool:
    if not intent.symbol:
        r.add(2, "symbol_validity", "fail", "symbol missing")
        return False
    if intent.qty <= 0:
        r.add(2, "symbol_validity", "fail", f"qty {intent.qty} must be > 0")
        return False
    if intent.ltp <= 0:
        r.add(2, "symbol_validity", "fail",
              f"no live LTP for {intent.symbol} — symbol unknown or halted")
        return False
    # F&O — expiry must be in the future.
    if intent.segment == "fno" and intent.expiry_iso:
        try:
            exp = datetime.fromisoformat(intent.expiry_iso.replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= datetime.now(timezone.utc):
                r.add(2, "symbol_validity", "fail",
                      f"contract expired ({intent.expiry_iso})")
                return False
        except ValueError:
            r.add(2, "symbol_validity", "fail",
                  f"invalid expiry: {intent.expiry_iso}")
            return False
    r.add(2, "symbol_validity", "pass", f"{intent.symbol} LTP ₹{intent.ltp:.2f}")
    return True


async def _step_funds_margin(intent: OrderIntent, r: RmsResult) -> bool:
    # SELLs in equity Cash unblock cash — no margin requirement.
    if intent.segment in ("equity_cash", "equity_etf") and intent.side == "SELL":
        r.add(3, "funds_margin", "pass", "SELL — no margin block")
        return True
    margin = _margin_required(intent)
    # Gate on AVAILABLE cash, not raw corpus. available_cash =
    # current_corpus − F&O locked − equity invested (cost basis). Until
    # 2026-05-14 this used raw corpus, which let users buy 10× their
    # available funds because nothing reflected open positions.
    from app.repositories import positions as _positions_repo
    cash = await _positions_repo.get_available_cash(intent.uid)
    available = float(cash.get("available_cash") or 0)
    locked = float(cash.get("locked") or 0)
    if margin > available:
        r.add(3, "funds_margin", "fail",
              f"need ₹{margin:,.0f} ({intent.product}), have ₹{available:,.0f} "
              f"(corpus ₹{cash.get('current_corpus', 0):,.0f} − locked ₹{locked:,.0f})")
        return False
    r.add(3, "funds_margin", "pass",
          f"need ₹{margin:,.0f}, have ₹{available:,.0f} (locked ₹{locked:,.0f})")
    return True


async def _step_strategy_envelope(intent: OrderIntent, r: RmsResult) -> bool:
    if intent.strategy_id is None:
        r.add(4, "strategy_envelope", "skipped", "no strategy_id attached")
        return True
    # Strategy must be active before any envelope check is meaningful.
    s = await strategies_repo.get_by_id(intent.strategy_id)
    if not s:
        r.add(4, "strategy_envelope", "fail",
              f"strategy {intent.strategy_id} not found")
        return False
    if s["status"] not in ("active",):
        r.add(4, "strategy_envelope", "fail",
              f"strategy is {s['status']} — only 'active' can place orders")
        return False
    chk = await allocation_svc.check_envelope(
        intent.uid, intent.strategy_id, _trade_value(intent))
    if not chk["ok"]:
        r.add(4, "strategy_envelope", "fail",
              f"{chk.get('reason')}: "
              f"trade ₹{chk.get('trade_cost', 0):,.0f} > "
              f"remaining ₹{chk.get('remaining', 0):,.0f} "
              f"(envelope ₹{chk.get('envelope', 0):,.0f}, "
              f"used ₹{chk.get('used', 0):,.0f})")
        return False
    r.add(4, "strategy_envelope", "pass",
          f"envelope ₹{chk['envelope']:,.0f}, "
          f"used ₹{chk['used']:,.0f}, "
          f"remaining ₹{chk['remaining']:,.0f}")
    return True


async def _portfolio_exposure(uid: str) -> float:
    """Sum gross ₹ exposure across every segment (holdings + paper
    positions). Used by the portfolio-wide cap in step 5."""
    user_id = await users_data.ensure_user(uid)
    h = await db.query_one(
        """SELECT COALESCE(SUM(invested_value), 0) AS v
             FROM holdings WHERE user_id = :u AND status='OPEN'""",
        {"u": user_id})
    p = await db.query_one(
        """SELECT COALESCE(SUM(qty * entry_price), 0) AS v
             FROM paper_positions WHERE user_id = :u AND status='OPEN'""",
        {"u": user_id})
    return float(h["v"] if h else 0) + float(p["v"] if p else 0)


async def _segment_exposure(uid: str, segment: str) -> float:
    """Sum gross ₹ exposure currently held in ``segment``. equity_cash /
    equity_etf roll up from ``holdings.invested_value``; equity_mis / fno
    roll up from ``paper_positions.qty * entry_price``."""
    user_id = await users_data.ensure_user(uid)
    if segment in ("equity_cash", "equity_etf"):
        row = await db.query_one(
            """SELECT COALESCE(SUM(invested_value), 0) AS v
                 FROM holdings WHERE user_id = :u AND status='OPEN'""",
            {"u": user_id})
        return float(row["v"]) if row else 0.0
    # equity_mis + fno share the paper_positions table; differentiate by product.
    product = "MIS" if segment == "equity_mis" else "NRML"
    row = await db.query_one(
        """SELECT COALESCE(SUM(qty * entry_price), 0) AS v
             FROM paper_positions
            WHERE user_id = :u AND status='OPEN' AND product = :p""",
        {"u": user_id, "p": product})
    return float(row["v"]) if row else 0.0


async def _sector_exposure(uid: str, sector: str) -> float:
    """Sum gross ₹ exposure for every OPEN holding whose symbol maps to
    ``sector``. F&O positions are best-effort: paper_positions stores
    the option/future symbol so the base-name extraction in
    ``sectors.lookup_sector`` is what classifies them."""
    user_id = await users_data.ensure_user(uid)
    h_rows = await db.query(
        """SELECT symbol, invested_value FROM holdings
            WHERE user_id = :u AND status='OPEN'""", {"u": user_id})
    p_rows = await db.query(
        """SELECT symbol, qty * entry_price AS v FROM paper_positions
            WHERE user_id = :u AND status='OPEN'""", {"u": user_id})
    total = 0.0
    for r in list(h_rows) + list(p_rows):
        sym_sector = sectors_mod.lookup_sector(r["symbol"])
        if sym_sector == sector:
            total += float(r.get("invested_value") or r.get("v") or 0)
    return total


async def _symbol_held_qty(uid: str, symbol: str) -> int:
    """How much of ``symbol`` the user currently holds across holdings +
    open positions. Counts the long-only side; SELLs are handled in the
    side check above."""
    user_id = await users_data.ensure_user(uid)
    h_row = await db.query_one(
        """SELECT COALESCE(SUM(settled_qty + t1_qty), 0) AS q
             FROM holdings WHERE user_id = :u AND symbol = :s AND status='OPEN'""",
        {"u": user_id, "s": symbol})
    p_row = await db.query_one(
        """SELECT COALESCE(SUM(qty), 0) AS q
             FROM paper_positions
            WHERE user_id = :u AND symbol = :s AND status='OPEN'""",
        {"u": user_id, "s": symbol})
    return int(h_row["q"] if h_row else 0) + int(p_row["q"] if p_row else 0)


async def _step_position_limits(intent: OrderIntent, r: RmsResult) -> bool:
    """BRD 4.5.2 — portfolio, segment, sector, and per-symbol caps.

    Order of sub-checks (first failure stops the step):
      1. concurrent-position cap (F&O / MIS only — CNC delivery is unbounded)
      2. per-symbol max quantity
      3. per-segment gross exposure as % of corpus
      4. per-sector gross exposure as % of corpus (advisory_pass on
         unknown sectors so smallcaps don't false-reject)

    SELLs reduce exposure and skip the entire step.
    """
    if intent.side != "BUY":
        r.add(5, "position_limits", "skipped", "SELL — reduces exposure")
        return True

    # 1. Concurrent-position cap — F&O / MIS only. CNC delivery longs
    #    are unbounded since they don't lock margin like intraday.
    if intent.product != "CNC":
        open_positions = await paper_broker.get_positions()
        if len(open_positions) >= MAX_CONCURRENT_POSITIONS:
            r.add(5, "position_limits", "fail",
                  f"{len(open_positions)}/{MAX_CONCURRENT_POSITIONS} concurrent "
                  f"positions open — cap reached")
            return False

    # 1b. Portfolio-wide gross exposure cap (BRD 4.5.2 portfolio level).
    corpus_row = await corpus_data.get_corpus(intent.uid) or {}
    total_corpus = float(corpus_row.get("current_corpus") or 0)
    if total_corpus > 0:
        port_floor = total_corpus * MAX_PORTFOLIO_EXPOSURE_PCT / 100.0
        port_existing = await _portfolio_exposure(intent.uid)
        port_after = port_existing + _trade_value(intent)
        if port_after > port_floor:
            r.add(5, "position_limits", "fail",
                  f"portfolio exposure ₹{port_after:,.0f} > "
                  f"{MAX_PORTFOLIO_EXPOSURE_PCT:.0f}% of corpus "
                  f"(cap ₹{port_floor:,.0f})")
            return False

    # 2. Per-symbol max quantity.
    held = await _symbol_held_qty(intent.uid, intent.symbol)
    after_qty = held + intent.qty
    if after_qty > MAX_QTY_PER_SYMBOL:
        r.add(5, "position_limits", "fail",
              f"{intent.symbol} would total {after_qty} qty "
              f"(cap {MAX_QTY_PER_SYMBOL})")
        return False

    # 3. Per-segment gross exposure (re-uses corpus from 1b).
    total = total_corpus
    seg_floor = total * MAX_SEGMENT_EXPOSURE_PCT / 100.0
    seg_existing = await _segment_exposure(intent.uid, intent.segment)
    seg_after = seg_existing + _trade_value(intent)
    if total > 0 and seg_after > seg_floor:
        r.add(5, "position_limits", "fail",
              f"{intent.segment} exposure ₹{seg_after:,.0f} > "
              f"{MAX_SEGMENT_EXPOSURE_PCT:.0f}% of corpus "
              f"(cap ₹{seg_floor:,.0f})")
        return False

    # 4. Per-sector gross exposure (advisory_pass on unknown).
    sector = sectors_mod.lookup_sector(intent.symbol)
    if not sector:
        r.add(5, "position_limits", "advisory_pass",
              f"{intent.symbol} sector unknown — sector cap not enforced")
        return True
    sec_floor = total * MAX_SECTOR_EXPOSURE_PCT / 100.0
    sec_existing = await _sector_exposure(intent.uid, sector)
    sec_after = sec_existing + _trade_value(intent)
    if total > 0 and sec_after > sec_floor:
        r.add(5, "position_limits", "fail",
              f"{sector} sector exposure ₹{sec_after:,.0f} > "
              f"{MAX_SECTOR_EXPOSURE_PCT:.0f}% of corpus "
              f"(cap ₹{sec_floor:,.0f}, symbol {intent.symbol})")
        return False
    r.add(5, "position_limits", "pass",
          f"qty {after_qty}/{MAX_QTY_PER_SYMBOL} · "
          f"{intent.segment} ₹{seg_after:,.0f}/₹{seg_floor:,.0f} · "
          f"{sector} ₹{sec_after:,.0f}/₹{sec_floor:,.0f}")
    return True


async def _step_concentration(intent: OrderIntent, r: RmsResult) -> bool:
    if intent.side != "BUY":
        r.add(6, "concentration", "skipped", "SELL — reduces exposure")
        return True
    corpus = await corpus_data.get_corpus(intent.uid) or {}
    total = float(corpus.get("current_corpus") or 0)
    if total <= 0:
        r.add(6, "concentration", "advisory_pass", "no corpus baseline")
        return True
    # New + existing exposure to this symbol.
    user_id = await users_data.ensure_user(intent.uid)
    row = await db.query_one(
        """SELECT COALESCE(invested_value, 0) AS iv
           FROM holdings WHERE user_id = :u AND symbol = :s AND status='OPEN'
           LIMIT 1""", {"u": user_id, "s": intent.symbol})
    existing = float(row["iv"]) if row else 0.0
    after = existing + _trade_value(intent)
    pct = (after / total) * 100.0
    msg = f"{intent.symbol} would be {pct:.1f}% of corpus (cap {HARD_CONCENTRATION_PCT:.0f}%)"
    if pct > HARD_CONCENTRATION_PCT:
        r.add(6, "concentration", "fail", msg)
        return False
    r.add(6, "concentration", "pass" if pct <= 25.0 else "advisory_pass", msg)
    return True


async def _step_loss_limits(intent: OrderIntent, r: RmsResult) -> bool:
    h = await halts_mod.all_halts(intent.uid)
    # Halts only block opening / increasing exposure; SELLs can still flow.
    if intent.side != "BUY":
        r.add(7, "loss_limits", "skipped", "SELL — halts don't block exits")
        return True
    if h["blocked"]:
        r.add(7, "loss_limits", "fail", "; ".join(h["reasons"]))
        return False
    r.add(7, "loss_limits", "pass", "no halt active")
    return True


async def _step_order_rate(intent: OrderIntent, r: RmsResult) -> bool:
    if intent.strategy_id is None:
        r.add(8, "order_rate", "skipped", "no strategy_id attached")
        return True
    user_id = await users_data.ensure_user(intent.uid)
    row = await db.query_one(
        """SELECT COUNT(*) AS n FROM paper_orders
           WHERE user_id = :u AND strategy_id = :s
             AND created_at > DATE_SUB(UTC_TIMESTAMP(), INTERVAL 60 SECOND)""",
        {"u": user_id, "s": intent.strategy_id},
    )
    n = int(row["n"]) if row else 0
    if n >= ORDER_RATE_LIMIT:
        r.add(8, "order_rate", "fail",
              f"strategy fired {n} orders in last 60s (cap {ORDER_RATE_LIMIT})")
        return False
    r.add(8, "order_rate", "pass", f"{n}/{ORDER_RATE_LIMIT} orders/60s")
    return True


async def _step_price_band(intent: OrderIntent, r: RmsResult) -> bool:
    # Equity 20% circuit proxy. Exchange-published bands are Phase 2.
    if intent.order_type != "LIMIT" or not intent.price:
        r.add(9, "price_band", "skipped", "MARKET order — no price check")
        return True
    if intent.ltp <= 0:
        r.add(9, "price_band", "advisory_pass", "no LTP reference")
        return True
    drift = abs(intent.price - intent.ltp) / intent.ltp * 100.0
    band = EQUITY_PRICE_BAND_PCT  # F&O LPP/UPP refinement is Phase 2
    if drift > band:
        r.add(9, "price_band", "fail",
              f"LIMIT ₹{intent.price:.2f} is {drift:.1f}% off LTP ₹{intent.ltp:.2f} "
              f"(circuit ±{band:.0f}%)")
        return False
    r.add(9, "price_band", "pass",
          f"LIMIT within {drift:.1f}% of LTP (band ±{band:.0f}%)")
    return True


async def _step_self_trade(intent: OrderIntent, r: RmsResult) -> bool:
    if intent.strategy_id is None:
        r.add(10, "self_trade_prevention", "skipped", "no strategy_id attached")
        return True
    user_id = await users_data.ensure_user(intent.uid)
    opp = "SELL" if intent.side == "BUY" else "BUY"
    row = await db.query_one(
        """SELECT COUNT(*) AS n FROM paper_orders
           WHERE user_id = :u AND strategy_id = :s AND symbol = :sym
             AND side = :opp
             AND created_at > DATE_SUB(UTC_TIMESTAMP(), INTERVAL 30 SECOND)""",
        {"u": user_id, "s": intent.strategy_id, "sym": intent.symbol, "opp": opp},
    )
    n = int(row["n"]) if row else 0
    if n > 0:
        r.add(10, "self_trade_prevention", "fail",
              f"strategy already fired {n} opposing {opp} {intent.symbol} "
              f"in last 30s")
        return False
    r.add(10, "self_trade_prevention", "pass", "no opposing intent")
    return True


# ── Public entry-point ───────────────────────────────────────────────


_STEPS: list[tuple[int, str, Any]] = [
    (1, "market_state",         _step_market_state),
    (2, "symbol_validity",      _step_symbol_validity),
    (3, "funds_margin",         _step_funds_margin),
    (4, "strategy_envelope",    _step_strategy_envelope),
    (5, "position_limits",      _step_position_limits),
    (6, "concentration",        _step_concentration),
    (7, "loss_limits",          _step_loss_limits),
    (8, "order_rate",           _step_order_rate),
    (9, "price_band",           _step_price_band),
    (10, "self_trade_prevention", _step_self_trade),
]


async def check_order(intent: OrderIntent, *,
                       audit: bool = True) -> RmsResult:
    """Run the BRD 4.5.1 chain end-to-end. First hard failure stops the
    chain and short-circuits the remaining checks (they're marked
    ``skipped`` so the result still surfaces ten rows for the UI).

    ``audit=False`` is for dry-run previews (UI) — skip the audit write.
    """
    r = RmsResult(ok=True)
    stopped = False
    for step_id, name, fn in _STEPS:
        if stopped:
            r.add(step_id, name, "skipped", "earlier step failed — chain halted")
            continue
        ok = await fn(intent, r)
        if not ok:
            r.ok = False
            r.failed_step = step_id
            r.failed_code = name
            failure = next((s for s in r.steps if s.step == step_id), None)
            r.failed_reason = failure.reason if failure else ""
            stopped = True
    if audit and not r.ok:
        try:
            user_id = await users_data.ensure_user(intent.uid)
            await audit_repo.write(
                action="rms.rejected", user_id=user_id,
                target_type="rms_check", target_id=None,
                details={
                    "symbol": intent.symbol, "side": intent.side, "qty": intent.qty,
                    "segment": intent.segment, "product": intent.product,
                    "strategy_id": intent.strategy_id,
                    "failed_step": r.failed_step,
                    "failed_code": r.failed_code,
                    "failed_reason": r.failed_reason,
                },
            )
        except Exception as e:
            log.warning("rms_audit_write_failed", err=str(e))
    log.info("rms_check",
             uid=intent.uid, symbol=intent.symbol, side=intent.side,
             qty=intent.qty, segment=intent.segment,
             ok=r.ok, failed_step=r.failed_step,
             failed_code=r.failed_code, reason=r.failed_reason)
    return r
