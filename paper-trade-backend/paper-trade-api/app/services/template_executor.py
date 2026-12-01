"""Template-strategy executor — BRD 4.2.

For every ``active`` strategy whose ``type`` starts with ``template:``,
evaluate its entry rule on the configured universe + timeframe, and
when a fire signal lands, route the candidate through the existing
``entry.place_entry`` pipeline (so all the system gates — phantom-
strike, max-per-underlying, concurrent cap, etc. — still apply).

Exit-rule evaluation is **not** wired here yet — open positions today
are managed by ``monitor.py`` per-second SL/target/trail. Once template
strategies need rule-driven exits (BRD 4.2 calls for it), wire a
companion ``_evaluate_exit_for_position`` call inside the monitor tick.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any

import structlog

from . import entry as entry_mod
from . import samco3
from . import strategy_rules
from .user_context import using_uid
from app.repositories import strategies as strat_repo
from app.repositories import users as users_data

log = structlog.get_logger("template-executor")


# ── Timeframe → samco3 resolution + lookback window ──────────────────
#
# Samco's historicalChart returns ``pts: []`` for non-market hours, so a
# naive "now − minutes" lookback that spills into yesterday evening
# yields zero bars even though plenty of intraday data exists. We
# convert ``lookback_bars`` to a *trading-day* lookback (assuming 75
# 5-min bars per session, 25 15-min bars/session, etc.), then back off
# by ~3 calendar days to skip weekends. Samco strips the non-market
# minutes from the response, so over-requesting is cheap.

_RES_FOR = {"1m": "1MIN", "5m": "5MIN", "15m": "15MIN",
             "1h": "1HR", "1d": "1DAY"}

_BARS_PER_TRADING_DAY = {
    "1m": 375, "5m": 75, "15m": 25, "1h": 6, "1d": 1,
}


def _window(timeframe: str, lookback_bars: int) -> tuple[str, str, str]:
    """Compute (samco3 resolution, sd ISO, ed ISO) for ``timeframe``.
    ``sd`` is rolled back enough *trading days* to guarantee at least
    ``lookback_bars`` bars after Samco's non-market filtering."""
    res = _RES_FOR.get(timeframe, "5MIN")
    bpd = _BARS_PER_TRADING_DAY.get(timeframe, 75)
    trading_days_needed = max(2, (lookback_bars + bpd - 1) // bpd + 2)
    # Calendar-day inflation factor for weekends + holidays.
    calendar_days = trading_days_needed * 7 // 5 + 2
    now = datetime.now(timezone.utc)
    sd = (now - timedelta(days=calendar_days)).strftime(
        "%Y-%m-%dT00:00:00.000Z")
    ed = now.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return res, sd, ed


# ── Per-strategy evaluation ───────────────────────────────────────────


async def evaluate_strategy(uid: str, strategy: dict[str, Any]) -> dict[str, Any]:
    """Run one tick of a template strategy. Returns a summary describing
    what happened so callers (scheduler / tests) can introspect."""
    rules = strategy.get("rules") or {}
    universe = rules.get("universe") or []
    timeframe = rules.get("timeframe") or "5m"
    lookback = int(rules.get("lookback_bars") or 60)
    side = rules.get("side") or "CE"

    if not universe:
        return {"strategy_id": strategy["id"], "evaluated": 0,
                "reason": "empty universe"}

    res, sd, ed = _window(timeframe, lookback)
    user_id = await users_data.ensure_user(uid)
    fired: list[dict[str, Any]] = []
    evaluated = 0
    skipped: list[dict[str, Any]] = []

    for symbol in universe:
        try:
            bars = await samco3.candles(symbol, start_iso=sd, end_iso=ed,
                                          resolution=res)
        except Exception as e:
            log.warning("template_candles_fail", strategy=strategy["id"],
                        symbol=symbol, err=str(e))
            continue
        if len(bars) < lookback // 4:
            skipped.append({"symbol": symbol, "reason": "insufficient bars",
                            "bars": len(bars)})
            continue
        evaluated += 1

        verdict = strategy_rules.evaluate(rules.get("entry") or {}, bars)
        if not verdict["met"]:
            await strat_repo.record_signal_decision(
                strategy_id=strategy["id"], user_id=user_id, signal_id=None,
                symbol=symbol, side=side,
                conviction_pct=float(verdict["confidence"]),
                decision="skipped", reason_code="rule_not_met",
                reason_text=("; ".join(verdict["reasons"]))[:480],
            )
            continue

        # Translate rule fire → option-symbol candidate (FNO segment for now;
        # equity-direct-fire is the next slice). Strike + expiry resolution
        # piggy-backs on samco3's option-chain helper through entry.place_entry's
        # existing path — we just construct a candidate the same shape signals.py
        # would produce.
        candidate = await _build_option_candidate(symbol, side, bars)
        if not candidate:
            await strat_repo.record_signal_decision(
                strategy_id=strategy["id"], user_id=user_id, signal_id=None,
                symbol=symbol, side=side,
                conviction_pct=float(verdict["confidence"]),
                decision="skipped", reason_code="no_option_candidate",
                reason_text="couldn't resolve ATM option from chain",
            )
            continue

        # Shadow-first (2026-07-03, Strategy Studio): a strategy in 'shadow'
        # status is evaluated exactly like a live one, but its fires are
        # RECORDED as counterfactuals instead of placed. The resolved
        # outcomes are what promote() judges — a strategy earns capital
        # by proving itself here, never by the author's confidence.
        if strategy.get("status") == "shadow":
            try:
                from app.services import shadow as shadow_svc
                await shadow_svc.record_batch(
                    uid, [candidate], strategy["id"],
                    gate_by_sym={candidate["optionSymbol"]: "strategy_shadow"})
            except Exception:  # noqa: BLE001
                pass
            await strat_repo.record_signal_decision(
                strategy_id=strategy["id"], user_id=user_id, signal_id=None,
                symbol=candidate["optionSymbol"], side=side,
                conviction_pct=float(verdict["confidence"]),
                decision="skipped", reason_code="strategy_shadow",
                reason_text="shadow strategy — recorded, no capital")
            continue

        # Fire through the standard entry path so RMS/phantom/etc. still apply.
        judgment = {"thesis": f"{strategy['name']}: " + "; ".join(verdict["reasons"])}
        ctx = {}
        with using_uid(uid):
            result = await entry_mod.place_entry(
                candidate, judgment, ctx, strategy_id=strategy["id"],
            )
        decision = "fired" if result.get("placed") else "rejected"
        reason_code = ("filled" if result.get("placed")
                       else (result.get("rejected") or "unknown"))
        await strat_repo.record_signal_decision(
            strategy_id=strategy["id"], user_id=user_id, signal_id=None,
            symbol=candidate["optionSymbol"], side=side,
            conviction_pct=float(verdict["confidence"]),
            decision=decision, reason_code=reason_code,
            reason_text=("; ".join(result.get("reasons") or [])
                          or f"fill @ ₹{result.get('fillPrice')}"),
        )
        if result.get("placed"):
            fired.append({"symbol": candidate["optionSymbol"],
                          "fill": result.get("fillPrice")})
        if reason_code in {"max_concurrent_positions",
                             "insufficient_margin", "entry_window"}:
            # Global rejection — stop this strategy's tick.
            break

    return {
        "strategy_id": strategy["id"], "evaluated": evaluated,
        "fired": fired, "skipped": skipped[:10],
    }


async def _build_option_candidate(symbol: str, side: str,
                                    bars: list[dict]) -> dict[str, Any] | None:
    """Translate an underlying name + side → an ATM option candidate the
    existing entry pipeline can consume."""
    if not bars:
        return None
    ltp = float(bars[-1].get("close") or 0)
    if ltp <= 0:
        return None
    # Strike step heuristic (same as signals.py).
    if symbol in {"BANKNIFTY", "SENSEX"}:
        step = 100
    elif symbol in {"NIFTY", "FINNIFTY", "MIDCPNIFTY"}:
        step = 50
    else:
        step = 1 if ltp < 100 else 5 if ltp < 500 else 10 if ltp < 2000 else 50
    atm = round(ltp / step) * step

    # Find the next weekly/monthly expiry via samco3.
    inst = ("Index Option" if symbol in {"NIFTY", "BANKNIFTY", "FINNIFTY",
                                           "MIDCPNIFTY", "SENSEX"}
            else "Stock Option")
    exc = "BFO" if symbol == "SENSEX" else "NFO"
    try:
        exp_data = await samco3.expiry_list(symbol, exc, inst)
        exp_list = (exp_data or {}).get("expL") or []
    except Exception:
        exp_list = []
    if not exp_list:
        return None
    expiry = exp_list[0]  # nearest expiry

    # Convert "12MAY2026" → "2026-05-12" for the entry pipeline.
    try:
        from datetime import datetime as _dt
        dt = _dt.strptime(expiry, "%d%b%Y")
        expiry_iso = dt.strftime("%Y-%m-%d")
    except ValueError:
        expiry_iso = expiry

    # Lot size: pull from chain row at ATM (template_executor doesn't
    # cache this — first lookup will be slow, subsequent ticks hit samco3's
    # in-memory option-chain cache).
    try:
        chain = await samco3.get_option_chain(symbol, expiry, exc)
    except Exception:
        chain = {}
    lot_size: int | None = None
    est_premium: float | None = None
    for row in (chain.get("strPr") or []):
        try:
            if abs(float(row.get("prc") or 0) - atm) < 0.01:
                leg = row.get("ce") if side == "CE" else row.get("pe")
                if leg:
                    lot_size = int(float(leg.get("lTQ") or 0)) or None
                    est_premium = float(leg.get("ltp") or 0) or None
                break
        except (ValueError, TypeError):
            continue
    if not lot_size or not est_premium:
        return None

    # Legacy option-symbol shape that signals.py uses (DDMMMYY format).
    try:
        dd = dt.strftime("%d")
        mon = dt.strftime("%b").upper()
        yy = dt.strftime("%y")
        opt_sym = f"{symbol}{dd}{mon}{yy}{atm}{side}"
    except ValueError:
        opt_sym = f"{symbol}{atm}{side}"

    return {
        "symbol": symbol, "side": side,
        "optionSymbol": opt_sym, "strike": atm,
        "expiryISO": expiry_iso, "lotSize": lot_size,
        "premium": est_premium, "estPremium": est_premium,
    }


# ── Scheduler entry point ─────────────────────────────────────────────


async def run_for_user(uid: str) -> list[dict[str, Any]]:
    """Walk every ``active`` template strategy for ``uid`` and evaluate
    each. Skips non-template strategies (the agentic auto-trader handles
    its own loop via ``auto_trader``)."""
    user_id = await users_data.ensure_user(uid)
    # 'shadow' strategies are evaluated too (2026-07-03) — their fires are
    # recorded as counterfactuals, never placed. See evaluate_strategy.
    rows = (await strat_repo.list_for_user(user_id, status="active")
            + await strat_repo.list_for_user(user_id, status="shadow"))
    template_rows = [s for s in rows
                     if (s.get("type") or "").startswith("template:")]
    if not template_rows:
        return []
    results: list[dict[str, Any]] = []
    for s in template_rows:
        try:
            r = await evaluate_strategy(uid, s)
            results.append(r)
        except Exception as e:
            log.error("template_evaluate_failed",
                      strategy_id=s["id"], err=str(e))
    return results
