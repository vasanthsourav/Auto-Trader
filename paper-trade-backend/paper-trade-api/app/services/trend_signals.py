"""Index trend-following option signals (2026-07-01).

The bounce/mean-reversion strategies go quiet on a trending day — there are no
oversold setups to fade — so the option chains simply don't trade while the
market runs. This fills that gap: when a liquid index is TRENDING, buy the ATM
option WITH the trend (uptrend → CE, downtrend → PE). It's the exact complement
to the bounce book — it trades the days they can't.

Signals are tagged `id="IDXTREND_*"` and injected into the FNO slice of the
signal cache, so the existing agentic FNO strategy fires them (highest
conviction wins). The don't-fight-index gate + LLM judge still apply — and since
these are BY CONSTRUCTION with-trend, they sail through both.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from . import samco3
from . import signals as _sig_mod
from app.database import client as db
from app.repositories import users as users_data

log = logging.getLogger("trend_signals")

INDEX_TOKENS = {"NIFTY": "-21", "BANKNIFTY": "-22", "FINNIFTY": "-29", "SENSEX": "-101"}
INDEX_LOTS = {"NIFTY": 75, "BANKNIFTY": 30, "FINNIFTY": 65, "SENSEX": 20}
INDEX_EXCH = {"SENSEX": "BFO"}   # SENSEX options are on BFO; the rest NFO
TREND_TH = 0.30                  # |index change%| must exceed this to be "trending"
SL_PCT, TARGET_PCT = 0.30, 0.60  # option premium stops (a long option is asymmetric)
# Flat conviction for every IDXTREND signal (2026-08-03) — see the long note at
# the assignment site. Kept as an env-tunable constant so this can be lowered
# below the firing threshold (shadow-only) or restored, without a code edit.
#
# 56 is deliberate, not arbitrary: the user's live conviction bar is 55.0, so this
# clears it by a margin (exact equality would be fragile) while staying ≤75, where
# `_conviction_budget_mult()` returns 1.00× — minimum size. Consequence to know
# about: the bar is regime-adaptive, so if it ever rises above 56 this generator
# goes quiet by design. Set ITB_IDXTREND_CONVICTION below the bar (e.g. 40) to
# make it permanently shadow-only without deleting it.
IDXTREND_CONVICTION = float(os.getenv("ITB_IDXTREND_CONVICTION", "56"))


def _exp_iso(s: str) -> str | None:
    for fmt in ("%d%b%Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


async def generate_index_trend_signals() -> list[dict[str, Any]]:
    """One with-trend ATM option signal per TRENDING index. Empty on a flat tape."""
    out: list[dict[str, Any]] = []
    for name, tok in INDEX_TOKENS.items():
        try:
            q = await samco3.get_quote(tok)
            chg = float(q.get("changePct") or 0)
            spot = float(q.get("ltp") or 0)
            if spot <= 0 or abs(chg) < TREND_TH:
                continue
            side = "CE" if chg > 0 else "PE"          # BUY with the trend
            exch = INDEX_EXCH.get(name, "NFO")
            exp = await samco3.expiry_list(name, exch, "Index Option")
            exp_str = ((exp or {}).get("expL") or [None])[0]
            if not exp_str:
                continue
            chain = await samco3.get_option_chain(name, exp_str, exch)
            rows = [r for r in ((chain or {}).get("strPr") or []) if r.get("prc")]
            if not rows:
                continue
            atm = min(rows, key=lambda r: abs(float(r["prc"]) - spot))
            leg = atm.get("ce" if side == "CE" else "pe") or {}
            token = leg.get("sym")
            premium = float(leg.get("ltp") or 0)
            if not token or premium <= 0:
                continue
            strike = float(atm["prc"])
            # Build a READABLE symbol (name+DDMONYY+strike+CE/PE) — same format the
            # equity signals use — so the position shows a name, not a raw token,
            # and still resolves for quotes.
            _ed = None
            for _f in ("%d%b%Y", "%d-%b-%Y"):
                try:
                    _ed = datetime.strptime(exp_str, _f)
                    break
                except ValueError:
                    continue
            opt_sym = (f"{name}{_ed.strftime('%d')}{_ed.strftime('%b').upper()}"
                       f"{_ed.strftime('%y')}{int(strike)}{side}") if _ed else token
            lot = INDEX_LOTS.get(name, 50)
            # FLAT conviction (2026-08-03). This was
            #     min(95, 55 + abs(chg) * 40)   # "stronger trend → higher conviction"
            # which treated a larger index move as greater DIRECTIONAL confidence.
            # Measured against daily index bars 2019-2026 (n=4,023 entries at this
            # generator's own +0.30% trigger), that premise is false:
            #
            #   • continuation is 46-53% at EVERY trigger from +0.30% to +1.50% —
            #     a coin flip, flat in extension, and no regime (prior-day
            #     direction, 20-day MA) moves it.
            #   • what DOES rise with |chg| is the RANGE, not the direction:
            #     median max-run +0.45% → +0.78%, but median drawdown
            #     -0.62% → -1.07%. |chg| forecasts volatility, not sign.
            #
            # Live corroboration: 48 index CE trades (2026-05-21 → 2026-08-03)
            # lost ₹49,510, with all four indices negative.
            #
            # The damage was not the number itself but its three downstream uses
            # — the conviction gate, `eligible.sort(key=-convictionPct)` ordering,
            # and `_conviction_budget_mult()` position sizing. On a big trend day
            # abs(chg)*40 pushed these to 87-95, so a no-edge signal outranked
            # everything else AND got up-sized, exactly when it was most wrong.
            #
            # Flat 55 keeps the generator alive (threshold is 48) but restores it
            # to: last in the ranking, and 1.0× size (the multiplier is 1.0 for
            # conviction ≤ 75). Do NOT reintroduce an abs(chg) term here without
            # new evidence that extension predicts direction.
            conviction = IDXTREND_CONVICTION
            sl = round(premium * (1 - SL_PCT), 2)
            target = round(premium * (1 + TARGET_PCT), 2)
            out.append({
                "id": f"IDXTREND_{name}_{side}",
                "generator": "index-trend",
                "symbol": name, "side": side, "sector": "INDEX",
                "strike": strike, "optionSymbol": opt_sym, "futureSymbol": opt_sym,
                "expiryISO": _exp_iso(exp_str), "dte": 0,
                "underlyingLtp": spot, "estPremium": premium, "lotSize": lot,
                "entry": premium, "sl": sl, "target": target,
                "tradeCost": round(premium * lot, 0),
                "conviction": conviction, "convictionPct": conviction,
                "success": conviction, "stale": False, "staleReasons": [],
                # ADVISORY (2026-08-03) — these IDXTREND signals carry the
                # HIGHEST conviction, so they are the ones that actually fire.
                # The advisory added to _reality_check never reached them (this
                # generator bypasses it), which would have made the whole
                # shadow-first experiment measure only signals that never trade.
                # `chg` is the index's own move, which is exactly the quantity in
                # question: buying with the trend after the trend has already run.
                "advisoryReasons": (
                    [f"{name} already {'up' if chg > 0 else 'down'} {abs(chg):.2f}% today "
                     f"— {side} into an extended index (advisory, not blocking)"]
                    if abs(chg) > _sig_mod.INDEX_MOVED_PCT else []),
                "indexMovePctAtSignal": round(chg, 2),
                "pcr": None, "iv": None, "ivRank": "—",
                "drivers": [{
                    "title": f"{name} {chg:+.2f}% — trend-following {side}",
                    "source": "Index Trend", "score": 5 if side == "CE" else -5,
                    "published": datetime.now(timezone.utc).isoformat()}],
                "gates": [], "gatesPassed": 0, "gatesFailed": [], "halts": [],
                "createdAt": datetime.now(timezone.utc).isoformat(),
                "segment": "FNO", "instrumentType": "option",
                "exchange": exch if exch != "BFO" else "BFO",
                "nifty_chg_pct_at_entry": chg,
            })
            log.info("index_trend_signal", index=name, side=side, strike=strike,
                     conv=conviction, chg=chg)
        except Exception as e:  # noqa: BLE001
            log.info("index_trend_skipped", index=name, err=str(e))
    return out


async def refresh_trend_signals_for(uid: str) -> dict[str, Any]:
    """Regenerate the index-trend slice of the user's signals_cache without
    disturbing the bounce (FNO) or commodity (MCX) signals — mirrors
    commodity_signals.refresh_commodity_signals_for.

    KILLED BY DEFAULT (2026-08-31, operator decision) — same flag and same
    evidence as the index-intel block in signals.py: "BUY with the trend" under
    a mean-reversion mandate ran R:R 0.69 (needs a 59.2% win rate, delivered
    37.4%), edge −21.8 points, −Rs 99,805 over the clean 14 days. Gated HERE at
    the source rather than at the scheduler call site so a future second caller
    cannot silently resurrect it. `fresh = []` still runs the merge below, which
    CLEARS any lingering index-trend slice out of signals_cache instead of
    leaving stale trend candidates on the panel. ITB_INDEX_TREND_GENERATORS=1
    resurrects both generators together."""
    if os.getenv("ITB_INDEX_TREND_GENERATORS", "0") == "1":
        fresh = await generate_index_trend_signals()
    else:
        fresh = []
        log.debug("index_trend_generator_killed",
                  reason="edge -21.8 pts over 14d; ITB_INDEX_TREND_GENERATORS=1 to re-enable")
    user_id = await users_data.ensure_user(uid)
    row = await db.query_one(
        "SELECT raw_json FROM signals_cache WHERE user_id = :u", {"u": user_id})
    payload = {}
    if row and row.get("raw_json"):
        try:
            payload = json.loads(row["raw_json"])
        except Exception:
            payload = {}
    sigs = payload.get("signals") or []
    kept = [s for s in sigs if not str(s.get("id", "")).startswith("IDXTREND_")]
    merged = kept + fresh
    merged.sort(key=lambda s: -(s.get("convictionPct") or 0))
    payload["signals"] = merged
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        """INSERT INTO signals_cache (user_id, generated_at, raw_json, created_at)
           VALUES (:u, :g, :r, :g)
           ON DUPLICATE KEY UPDATE generated_at=:g, raw_json=:r""",
        {"u": user_id, "g": now, "r": json.dumps(payload)})
    log.info("trend_signals_refreshed", added=len(fresh), total=len(merged))
    return {"trendCount": len(fresh), "totalCount": len(merged)}
