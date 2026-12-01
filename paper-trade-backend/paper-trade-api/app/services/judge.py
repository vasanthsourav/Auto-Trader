"""LLM pre-trade judge (Theme 3) — a final take/skip/size verdict on each
candidate about to fire.

The analyst LEARNS (playbook + edge map + walk-forward); the judge APPLIES that
learning in real time. For the one candidate the auto-trader is about to fire,
it hands GPT the candidate, the desk's playbook (mistakes to avoid), the
win-rate edge map, and today's regime, and asks for a strict take/skip + size.

Design:
  • Gated by ITB_LLM_JUDGE (default on). The analyst's own gates run first; this
    is the last, smartest filter.
  • GRACEFUL — any LLM error / disabled → 'take' at size 1.0. Never blocks
    trading on an LLM hiccup.
  • Cached 90s per (symbol, side); the auto-trader fires ~1/tick, so this is a
    sparse, cheap gpt-4o-mini call, bounded by the daily LLM budget.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

import structlog

log = structlog.get_logger("judge")

ENABLED = os.getenv("ITB_LLM_JUDGE", "1") == "1"
_cache: dict[tuple, tuple[float, dict]] = {}
_TTL = 90.0

_DEFAULT = {"verdict": "take", "size_mult": 1.0, "reason": "judge off/unavailable", "by": "default"}

# Product policy (2026-07-03): what happens when the LLM is unavailable
# (user hasn't connected an AI key / budget exhausted / provider down).
#   take — never block trading on the judge.
#   skip — no judge, no trade (incentive to connect AI).
# CRUCIAL (2026-07-03): fail-closed applies ONLY to LIVE-money accounts.
# PAPER trading is practice — it must NEVER be blocked by a missing AI,
# so a zero-setup paper user (no broker, no AI) still trades and learns.
# Live is separately gated (product flag + opt-in + proven record), so
# in today's paper-only product every account fails OPEN. See
# _fail_verdict() — this is the "paper never needs an AI key" guarantee.
JUDGE_FAIL_MODE = os.getenv("ITB_JUDGE_FAIL_MODE", "take").lower()
_FAIL_CLOSED = {"verdict": "skip", "size_mult": 0.0,
                "reason": "AI judge unavailable — connect your AI key in Settings",
                "by": "fail_closed"}


async def _fail_verdict() -> dict[str, Any]:
    """Verdict when the AI judge can't run. Take (trade) unless this is a
    LIVE-money account with fail-closed mode on — paper always trades.

    ALWAYS alarms (2026-07-13): a judge that silently falls back is how the
    LLM stayed dead-and-unnoticed for days. The fallback is now LOUD so a
    dashboard/alert can catch it, even though paper deliberately keeps trading."""
    live = False
    try:
        from .user_context import current_uid
        from . import execution
        uid = current_uid()
        live = bool(uid and (await execution.live_ready(uid)).get("live"))
    except Exception:  # noqa: BLE001
        pass
    if JUDGE_FAIL_MODE == "skip" and live:
        log.warning("JUDGE_UNAVAILABLE", desk="equity", account="LIVE",
                    action="fail-closed (skip)", msg="real-money trade blocked — AI judge down")
        return dict(_FAIL_CLOSED)         # real money, no judge → don't trade
    log.warning("JUDGE_UNAVAILABLE", desk="equity", account="LIVE" if live else "paper",
                action="fail-open (take)", msg="AI judge down — trading continues; investigate the LLM")
    return dict(_DEFAULT)                  # paper (or take-mode) → trade, always


async def judge_trade(target: dict[str, Any], uid: str | None = None) -> dict[str, Any]:
    """Return {verdict: take|skip, size_mult: 0-1.5, reason, by}. Per-user
    (2026-07-06): the edge map handed to the LLM is THIS user's own."""
    if not ENABLED:
        return dict(_DEFAULT)
    # The desk judge reasons in equity-index terms (NIFTY regime, options edge
    # map) — none of which applies to MCX commodity futures. Don't let it veto a
    # crude/gas/silver trade for "fighting the NIFTY trend"; commodities trade on
    # their own momentum and are judged by the commodity signal's own conviction.
    if (target.get("segment") or "").upper() == "MCX":
        return {"verdict": "take", "size_mult": 1.0,
                "reason": "commodity — equity desk judge N/A", "by": "mcx_bypass"}
    # Index trend-following signals are WITH-TREND by construction (CE in an
    # uptrend, PE in a downtrend) and already cleared the don't-fight-index gate.
    # The judge's bounce-era playbook keeps mislabelling them "counter-trend", so
    # don't let it veto the very trades that trade WITH the market.
    if str(target.get("id") or "").startswith("IDXTREND_") or (target.get("sector") or "").upper() == "INDEX":
        return {"verdict": "take", "size_mult": 1.0,
                "reason": "with-trend index option — trend-validated", "by": "trend_bypass"}
    sym = target.get("symbol"); side = target.get("side")
    key = (sym, side)
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]

    try:
        from . import analyst, regime, llm
        playbook = await analyst.active_playbook_text()
        reg = await regime.classify()
        prof = await analyst.edge_profile(uid)
        edge_map = {k: f"{v['win_rate']:.0f}%" for k, v in prof.items()}
        thesis = (target.get("drivers") or [{}])[0].get("title", "") if target.get("drivers") else target.get("thesis", "")
        prompt = (
            "You are a disciplined options-desk risk judge. A candidate trade is ABOUT TO FIRE. "
            "Using the desk's learned playbook (mistakes to AVOID), the historical win-rate edge map, "
            "and today's market regime, return STRICT JSON: "
            '{"verdict":"take"|"skip","size_mult":0.0-1.5,"reason":"<=18 words"}. '
            # THIS DESK TRADES MEAN-REVERSION — STATE IT (2026-09-02).
            #
            # The prompt said "SKIP if it ... fights the regime" and handed the
            # model the NIFTY trend, but never said what the strategy IS. A
            # bounce entry is counter to the current move BY CONSTRUCTION, so the
            # model obeyed its instructions and skipped EVERY candidate:
            #
            #   auto_sweep ... AB10003:none[FNO=all_eligibles_rejected:
            #                  llm_judge: Counter-trend trade against a down N...]
            #
            # Zero paper fires all morning and therefore zero real orders, since
            # stock options only reach the live book via the paper mirror. The
            # judge was refusing the house strategy for being the house strategy.
            #
            # `regime_router.py` already states it plainly — "the core strategy is
            # *bounce* (mean-reversion / counter-trend)" — and the operator
            # directive of 2026-08-05 was "our strategy is to detect the market
            # bounce and not on the trend .. make sure we follow everywhere".
            # This is the fourth place trend logic had to be reconciled with that
            # thesis (after index_intel, trend_signals and the RS gate).
            #
            # Counter-trend is now explicitly NOT a reason to skip. The real risk
            # criteria are unchanged and restated below so selectivity survives.
            "\n\nDESK STRATEGY — READ FIRST: this is a MEAN-REVERSION (bounce) desk. "
            "It deliberately BUYS WEAKNESS and SELLS STRENGTH: a CE into a sold-off "
            "name, a PE into an extended rally. A candidate opposing the day's "
            "direction is the SETUP, not a red flag. NEVER skip a trade merely for "
            "being counter-trend, 'against the regime', or 'fighting the tape' — "
            "that describes every correct trade this desk makes.\n"
            "SKIP instead when the MEAN-REVERSION case itself is weak: the move is "
            "still extending with no sign of turning (a falling knife), the bounce "
            "has already played out, conviction is thin, premium is rich into a "
            "known event, or it matches a known losing pattern below. "
            "size_mult: 1.0 normal, >1 only for textbook A+ setups, <1 to trim marginal ones. "
            "Bias toward selectivity — the desk's goal is a high win rate, not trade count.\n\n"
            f"CANDIDATE: {sym} {side}  conviction={target.get('convictionPct')}%  "
            f"premium={target.get('entry') or target.get('estPremium')}  thesis=\"{thesis}\"\n"
            f"REGIME: {reg.get('regime')} (NIFTY day {reg.get('trend_pct')}%, "
            f"last-30min shift {reg.get('intraday_shift_pct')}%, vol {reg.get('vol_pct')}%)"
            f"{' — ' + reg['note'] if reg.get('note') else ''}\n"
            "Judge against the CURRENT tape: a flat day-change with a strong "
            "last-30min shift means the regime has turned — do not skip a "
            "with-shift trade just because the day-change looks mixed.\n"
            f"EDGE MAP (win% by setup): {json.dumps(edge_map)}\n"
            f"PLAYBOOK — avoid these:\n{playbook or '(none yet)'}\n\nJSON:")
        out = await llm.llm_json(prompt, timeout_s=12)
        if not isinstance(out, dict):
            raise ValueError("non-dict")
        verdict = str(out.get("verdict", "take")).lower()
        if verdict not in ("take", "skip"):
            verdict = "take"
        size_mult = max(0.0, min(1.5, float(out.get("size_mult", 1.0) or 1.0)))
        res = {"verdict": verdict, "size_mult": size_mult,
               "reason": str(out.get("reason", ""))[:140], "by": "llm"}
    except Exception as e:  # noqa: BLE001 — fail-mode decides (see _fail_verdict)
        log.info("judge_skipped_llm", symbol=sym, err=str(e)[:80],
                 fail_mode=JUDGE_FAIL_MODE)
        res = await _fail_verdict()

    _cache[key] = (now, res)
    if res["by"] == "llm":
        log.info("llm_judge", symbol=sym, side=side, verdict=res["verdict"],
                 size_mult=res["size_mult"], reason=res["reason"])
    return res
