"""Chat-strategy forward-test executor.

Sibling of ``template_executor`` for strategies imported from the samco-
chat UI (``type='chat'``). Walks every active chat strategy, evaluates
its entry/exit rule tree on the latest bars, and when a fire signal
lands routes the order through ``equity_broker.place_order`` (NSE cash
market, CNC product) rather than the FNO entry pipeline templates use.

Cron cadence: 5 min during market hours. Run on-demand from the UI via
``POST /api/strategies/{id}/tick`` (controllers/strategies.py).

Position tracking — one open paper holding per (user, strategy, symbol).
Re-entries within the same tick are skipped; exits target the existing
holding's qty.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any

import structlog

from . import samco3
from . import data_loader
from . import equity_broker
from . import strategy_rules
from .user_context import using_uid
from app.database import client as db
from app.repositories import strategies as strat_repo
from app.repositories import users as users_data

log = structlog.get_logger("chat-executor")

# ── Timeframe → samco3 resolution + lookback window (mirrors template_executor)
_RES_FOR = {"1m": "1MIN", "5m": "5MIN", "15m": "15MIN",
             "1h": "1HR", "1d": "1DAY"}

_BARS_PER_TRADING_DAY = {
    "1m": 375, "5m": 75, "15m": 25, "1h": 6, "1d": 1,
}

# Curated NSE large-cap scan list. The forward-test UI lets the user
# expand a strategy's saved-symbol universe to this preset so the rule
# is evaluated across the full index instead of only its backtest sym.
# Keeping this hand-rolled (rather than auto-fetching index constituents)
# so additions remain explicit — every symbol here is one we know yfinance
# can serve under its bare-ticker `.NS` form.
NIFTY_50_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "BHARTIARTL", "ITC", "SBIN", "LT", "AXISBANK",
    "KOTAKBANK", "HINDUNILVR", "MARUTI", "HCLTECH", "BAJFINANCE",
    "ASIANPAINT", "SUNPHARMA", "TITAN", "WIPRO", "NTPC",
    "ONGC", "POWERGRID", "TATASTEEL", "TATAMOTORS", "NESTLEIND",
    "COALINDIA", "JSWSTEEL", "GRASIM", "BAJAJFINSV", "INDUSINDBK",
    "ADANIENT", "ADANIPORTS", "BPCL", "HDFCLIFE", "EICHERMOT",
    "CIPLA", "DRREDDY", "TECHM", "BRITANNIA",
]

UNIVERSE_PRESETS = {
    "nifty50": NIFTY_50_SYMBOLS,
    "saved": None,   # use strategy.rules.universe as-is
}


def expand_universe(preset: str | None) -> list[str] | None:
    """Map a preset name to a concrete symbol list. None means 'use the
    strategy's saved universe'."""
    if not preset:
        return None
    return UNIVERSE_PRESETS.get(preset.lower())


def _window(timeframe: str, lookback_bars: int) -> tuple[str, str, str]:
    res = _RES_FOR.get(timeframe, "1DAY")
    bpd = _BARS_PER_TRADING_DAY.get(timeframe, 1)
    trading_days_needed = max(2, (lookback_bars + bpd - 1) // bpd + 2)
    calendar_days = trading_days_needed * 7 // 5 + 2
    now = datetime.now(timezone.utc)
    sd = (now - timedelta(days=calendar_days)).strftime("%Y-%m-%dT00:00:00.000Z")
    ed = now.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return res, sd, ed


async def _fetch_bars(symbol: str, timeframe: str,
                       sd: str, ed: str) -> list[dict[str, Any]]:
    """Same two-tier fetch as the backtest engine: samco3 first, fall
    back to the bulk cache + yfinance loader."""
    res = _RES_FOR.get(timeframe, "1DAY")
    raw = await samco3.candles(symbol, start_iso=sd, end_iso=ed, resolution=res)
    if raw:
        return raw
    try:
        await data_loader.ensure_loaded(symbol, timeframe, sd, ed)
    except Exception as e:  # noqa: BLE001
        log.warning("chat_executor_loader_failed",
                     symbol=symbol, timeframe=timeframe, err=str(e))
    sd_dt = datetime.fromisoformat(sd.replace("Z", "+00:00"))
    ed_dt = datetime.fromisoformat(ed.replace("Z", "+00:00"))
    return await data_loader.get_cached(
        symbol, timeframe,
        int(sd_dt.timestamp() * 1000), int(ed_dt.timestamp() * 1000),
    )


# ── Position lookup ───────────────────────────────────────────────────

async def _open_holding(user_id: int, strategy_id: int,
                         symbol: str) -> dict[str, Any] | None:
    """Return the open paper holding for (user, strategy, symbol) or None.
    Combines settled_qty + t1_qty (just-bought, not-yet-settled) since
    either represents the strategy's outstanding exposure."""
    row = await db.query_one(
        """SELECT id, (settled_qty + t1_qty) AS qty,
                  avg_buy_price AS avg_price
             FROM holdings
            WHERE user_id = :u AND strategy_id = :s
                AND symbol = :sym AND status = 'OPEN'
                AND (settled_qty + t1_qty) > 0
            ORDER BY id DESC LIMIT 1""",
        {"u": user_id, "s": strategy_id, "sym": symbol},
    )
    return row or None


# ── Sizing ────────────────────────────────────────────────────────────

async def _qty_for(strategy: dict[str, Any], uid: str, ltp: float) -> int:
    """Translate the strategy's allocation_mode / value into an integer
    share quantity at the current LTP. Capped at 1 share floor."""
    if ltp <= 0:
        return 0
    mode = (strategy.get("allocation_mode") or "percent").lower()
    val = float(strategy.get("allocation_value") or 0)
    if val <= 0:
        return 0
    user_id = await users_data.ensure_user(uid)
    corpus_row = await db.query_one(
        "SELECT current_corpus FROM corpus_accounts WHERE user_id = :u",
        {"u": user_id},
    )
    corpus = float((corpus_row or {}).get("current_corpus") or 100000)
    if mode == "percent":
        budget = corpus * val / 100
    else:  # 'absolute'
        budget = val
    return max(1, int(budget // ltp))


# ── Per-strategy evaluation ───────────────────────────────────────────

async def evaluate_chat_strategy(uid: str,
                                  strategy: dict[str, Any],
                                  override_universe: list[str] | None = None,
                                  ) -> dict[str, Any]:
    """Run one tick of a chat strategy. Returns a summary describing
    what happened (entries placed, exits closed, skips, errors).

    ``override_universe`` (optional) lets the caller scan a different set
    of symbols than the strategy's saved universe — used by the Forward
    Testing UI to fan a rule across Nifty 50 / a custom list without
    permanently editing the strategy."""
    rules = strategy.get("rules") or {}
    universe = override_universe if override_universe else (rules.get("universe") or [])
    timeframe = rules.get("timeframe") or "1d"
    lookback = int(rules.get("lookback_bars") or 100)
    entry_tree = rules.get("entry") or {}
    exit_tree = rules.get("exit") or {}

    if not universe or not isinstance(universe, list):
        return {"strategy_id": strategy["id"], "evaluated": 0,
                "reason": "empty universe — pick a scan preset (e.g. nifty50)"}
    if not entry_tree.get("conditions"):
        return {"strategy_id": strategy["id"], "evaluated": 0,
                "reason": "no entry tree (chat DSL not translated yet)"}

    user_id = await users_data.ensure_user(uid)
    _, sd, ed = _window(timeframe, lookback)

    entered: list[str] = []
    exited: list[str] = []
    skipped: list[dict[str, Any]] = []

    with using_uid(uid):
        for symbol in universe:
            try:
                raw = await _fetch_bars(symbol, timeframe, sd, ed)
            except Exception as e:  # noqa: BLE001
                skipped.append({"symbol": symbol, "reason": f"bars_fetch_err: {e}"})
                continue
            if not raw:
                skipped.append({"symbol": symbol, "reason": "no bars"})
                continue

            # Project to the shape the evaluator expects (close + epoch ms).
            bars = [{
                "time": datetime.fromtimestamp(int(c.get("t", 0)) / 1000, tz=timezone.utc),
                "open": float(c.get("open", 0)), "high": float(c.get("high", 0)),
                "low":  float(c.get("low",  0)), "close": float(c.get("close", 0)),
                "volume": float(c.get("volume") or c.get("vol") or 0),
            } for c in raw]
            ltp = bars[-1]["close"]

            holding = await _open_holding(user_id, strategy["id"], symbol)

            if holding is None:
                r = strategy_rules.evaluate(entry_tree, bars, ctx={})
                if not r.get("met"):
                    skipped.append({"symbol": symbol, "stage": "entry",
                                    "reason": (r.get("reasons") or ["—"])[-1]})
                    continue
                # Shadow-first (2026-07-03): shadow strategies record the
                # would-be entry as a counterfactual — no capital until
                # promote() verifies the record.
                if strategy.get("status") == "shadow":
                    try:
                        from app.services import shadow as shadow_svc
                        await shadow_svc.record_batch(
                            uid, [{"symbol": symbol, "side": "BUY",
                                   "optionSymbol": symbol, "entry": ltp}],
                            strategy["id"],
                            gate_by_sym={symbol: "strategy_shadow"})
                    except Exception:  # noqa: BLE001
                        pass
                    skipped.append({"symbol": symbol, "stage": "entry",
                                    "reason": "shadow strategy — recorded, no capital"})
                    continue
                qty = await _qty_for(strategy, uid, ltp)
                if qty <= 0:
                    skipped.append({"symbol": symbol, "stage": "entry",
                                    "reason": "qty=0 (allocation too small)"})
                    continue
                try:
                    res = await equity_broker.place_order(
                        symbol=symbol, side="BUY", qty=qty,
                        product="CNC", order_type="MARKET",
                        exchange="NSE", strategy_id=strategy["id"],
                    )
                    entered.append(f"{symbol} ×{qty} @ ₹{res.get('fill_price')}")
                    log.info("chat_strategy_entry",
                              strategy_id=strategy["id"], symbol=symbol,
                              qty=qty, fill=res.get("fill_price"))
                except equity_broker.EquityOrderError as e:
                    skipped.append({"symbol": symbol, "stage": "entry",
                                    "reason": f"broker_reject: {e}"})

            else:
                # In a position — evaluate the exit tree.
                avg = float(holding["avg_price"])
                qty = int(holding["qty"])
                ctx = {
                    "entry_price": avg,
                    "entry_t": 0,
                    "now_t": int(bars[-1]["time"].timestamp() * 1000),
                }
                r = strategy_rules.evaluate(exit_tree, bars, ctx=ctx)
                if not r.get("met"):
                    skipped.append({"symbol": symbol, "stage": "exit",
                                    "reason": (r.get("reasons") or ["—"])[-1]})
                    continue
                try:
                    res = await equity_broker.place_order(
                        symbol=symbol, side="SELL", qty=qty,
                        product="CNC", order_type="MARKET",
                        exchange="NSE", strategy_id=strategy["id"],
                    )
                    exited.append(f"{symbol} ×{qty} @ ₹{res.get('fill_price')}")
                    log.info("chat_strategy_exit",
                              strategy_id=strategy["id"], symbol=symbol,
                              qty=qty, fill=res.get("fill_price"))
                except equity_broker.EquityOrderError as e:
                    skipped.append({"symbol": symbol, "stage": "exit",
                                    "reason": f"broker_reject: {e}"})

    return {
        "strategy_id": strategy["id"],
        "name": strategy.get("name"),
        "evaluated": len(universe),
        "entered": entered,
        "exited": exited,
        "skipped": skipped,
    }


# ── Scheduler entry point ─────────────────────────────────────────────


async def run_for_user(uid: str) -> list[dict[str, Any]]:
    """Walk every active chat strategy for ``uid`` and evaluate each.
    Skips non-chat strategies (templates have their own loop)."""
    user_id = await users_data.ensure_user(uid)
    # 'shadow' strategies evaluate too — fires are recorded, never placed.
    rows = (await strat_repo.list_for_user(user_id, status="active")
            + await strat_repo.list_for_user(user_id, status="shadow"))
    chat_rows = [s for s in rows if (s.get("type") or "") == "chat"]
    if not chat_rows:
        return []
    results: list[dict[str, Any]] = []
    for s in chat_rows:
        try:
            r = await evaluate_chat_strategy(uid, s)
            results.append(r)
        except Exception as e:  # noqa: BLE001
            log.error("chat_evaluate_failed",
                       strategy_id=s["id"], err=str(e))
    return results
