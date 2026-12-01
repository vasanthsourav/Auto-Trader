"""
Per-position advisory — "why we are in this trade, and should you stay in it".

Built 2026-08-04 in response to a measured problem, not a feature request in the
abstract: of 193 closed LIVE positions, 122 (63%) carry exit_reason
EXTERNAL_CLOSE — the user closed them by hand in the broker app rather than
letting the system's own exits run. The system's stops and trails only ever
governed a minority of trades. Users override what they cannot see the reason
for, so the fix is to make the reason legible while the position is still open.

Two things were missing:

  1. The entry rationale existed only behind ``POST /positions/explain``, which
     is gated on the paid ``managed_ai`` add-on and reads ``paper_positions``
     only. Most users, and every live position, got an upsell instead of an
     answer.
  2. There was no hold/exit view at all. The ``position_advice_*`` tables have
     modelled exactly this shape since they were created — verdict, confidence,
     ordered reasons with tone — and had zero rows. Schema without a producer.

DELIBERATELY DETERMINISTIC. No LLM call anywhere in this module. Three reasons:
it runs per position on every poll and must be free and instant; a verdict shown
beside real money must be reproducible and explainable after the fact; and an
LLM asked "should I hold?" will confabulate a rationale from thin air, which is
precisely the failure mode this is meant to cure. Every reason below is derived
from a value we actually hold.

The thresholds are not invented — they come from this book's own realised
outcomes (see ``docs/`` and the numbers quoted inline at each constant).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog

log = structlog.get_logger("position-advice")

IST = ZoneInfo("Asia/Kolkata")

# Holding-time bands, measured on this book's own closed live trades:
#   <15m   46 trades  37.0% win  -Rs 15,014
#   15-30m 27 trades  40.7% win  -Rs  6,863
#   30-60m 40 trades  52.5% win  +Rs  6,475   <- the only profitable band
#   1-2h   40 trades  52.5% win  -Rs    381
#   2h+    40 trades  30.0% win  -Rs 23,567   <- worst band in the book
# Winners resolved in 43 min on average (TRAIL_SL); losers bled for 114 min
# (SL_HIT). A position still under water past STALE_MINUTES is in the band that
# lost the most money, and that is worth saying out loud to the user.
SWEET_SPOT_MIN = int(os.getenv("ITB_ADVICE_SWEET_MIN", "30"))
SWEET_SPOT_MAX = int(os.getenv("ITB_ADVICE_SWEET_MAX", "60"))
STALE_MINUTES = int(os.getenv("ITB_ADVICE_STALE_MIN", "120"))

# Inside this many minutes of the square-off, holding is a decision about
# forced-exit slippage rather than about the trade thesis.
SQUAREOFF_WARN_MIN = int(os.getenv("ITB_ADVICE_SQUAREOFF_WARN_MIN", "20"))

# Session ends by venue (IST). Equity/index intraday is flattened at the MIS
# cutoff; MCX runs late and is flattened at 23:20 (user rule 2026-07-17).
_SESSION_END = {"NFO": (15, 15), "BFO": (15, 15), "NSE": (15, 15),
                "BSE": (15, 15), "MCX": (23, 20), "MFO": (23, 20)}

_INDEX_ROOTS = ("BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "BANKEX", "SENSEX", "NIFTY")


def _minutes_since(iso_or_dt: Any) -> float | None:
    """Minutes a position has been open, or None when the entry time is
    unusable. Never raises — this feeds a UI panel, not a trading decision."""
    if not iso_or_dt:
        return None
    try:
        dt = (iso_or_dt if isinstance(iso_or_dt, datetime)
              else datetime.fromisoformat(str(iso_or_dt).replace("Z", "+00:00")))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 60.0
    except Exception:  # noqa: BLE001
        return None


def _minutes_to_squareoff(exchange: str | None) -> float | None:
    """Minutes until this venue's forced square-off, or None outside a session."""
    hh, mm = _SESSION_END.get((exchange or "NFO").upper(), (15, 15))
    now = datetime.now(IST)
    end = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return (end - now).total_seconds() / 60.0 if end > now else None


def _index_root(symbol: str) -> str | None:
    s = (symbol or "").upper()
    return next((r for r in _INDEX_ROOTS if s.startswith(r)), None)


def _pct(a: float, b: float) -> float | None:
    return ((a - b) / b * 100.0) if b else None


async def advise_one(pos: dict[str, Any]) -> dict[str, Any]:
    """Verdict + ordered reasons for a single open position.

    Reason `tone` is one of good / bad / neutral and drives both the copy and
    the confidence arithmetic. The first reason is ALWAYS the entry rationale:
    the user's complaint is that they don't know why they are in the trade, so
    that answer leads regardless of what the verdict turns out to be.
    """
    reasons: list[dict[str, Any]] = []
    entry = float(pos.get("entry") or 0)
    ltp = pos.get("ltp")
    ltp = float(ltp) if ltp is not None else None
    side = (pos.get("side") or "").upper()
    sym = pos.get("displaySymbol") or pos.get("symbol") or ""

    # ---- 1. Why we are in this trade (always first) ----------------------
    gen = pos.get("generator")
    conv = pos.get("convictionPct")
    thesis = (pos.get("thesis") or "").strip()
    gen_label = {
        "bounce-news": "Agentic Bounce + News",
        "index-intel": "Index Intelligence",
        "index-trend": "Index Trend",
        "mcx-momentum": "Commodity Momentum",
    }.get(gen or "", gen or None)
    if gen_label and conv:
        entry_txt = f"Opened by {gen_label} at {float(conv):.0f}% conviction"
    elif gen_label:
        entry_txt = f"Opened by {gen_label}"
    elif thesis:
        entry_txt = "Opened on a signal from the auto-trader"
    else:
        # Adopted / manually opened positions genuinely have no engine rationale.
        # Say so rather than inventing one.
        entry_txt = "Adopted position — no engine entry rationale on record"
    if thesis:
        entry_txt += f" — {thesis[:140]}"
    reasons.append({"tone": "neutral", "text": entry_txt, "source": "entry"})

    # ---- 1b. Does the CURRENT setup support this position? ----------------
    # (2026-08-12, user request.) A manually-opened trade has no recorded
    # thesis, so "no rationale on record" was the whole answer and the operator
    # was left to judge it alone — on the positions where they most need a
    # second opinion, because nothing else in the system is watching them.
    #
    # We cannot know WHY it was opened. We CAN read whether the market is
    # supporting it RIGHT NOW, which is the question that actually decides
    # hold-or-sell: is the underlying moving the way this option needs, and is
    # there a reversal forming against it? Built from the same detectors the
    # entry engine uses, so the answer is consistent with how the book trades.
    # Runs for every position; it is simply load-bearing for adopted ones.
    opt_side = (pos.get("optionType") or "").upper()
    if opt_side not in ("CE", "PE"):
        _s = str(pos.get("symbol") or pos.get("displaySymbol") or "").upper()
        opt_side = "CE" if _s.endswith("CE") else ("PE" if _s.endswith("PE") else "")
    _root2 = _index_root(str(pos.get("symbol") or "") + str(pos.get("displaySymbol") or ""))
    if not _root2:
        import re as _re2
        _m2 = _re2.match(r"^([A-Z&-]+?)(?:\d{2}[A-Z]{3}|\d{2}\d{4,})",
                         str(pos.get("displaySymbol") or pos.get("symbol") or "").upper())
        _root2 = _m2.group(1) if _m2 else None
    if opt_side and _root2:
        try:
            from . import samco3 as _s3b
            _q = await _s3b.get_quote(_root2)
            _chg = float(_q.get("changePct") or 0)
            _wants_up = opt_side == "CE"
            _helping = (_chg > 0) if _wants_up else (_chg < 0)
            if abs(_chg) < 0.15:
                reasons.append({
                    "tone": "neutral",
                    "text": f"{_root2} is flat today ({_chg:+.2f}%) — nothing is driving "
                            f"this {opt_side} either way; it is decaying while it waits",
                    "source": "setup"})
            else:
                reasons.append({
                    "tone": "good" if _helping else "bad",
                    "text": (f"{_root2} is {_chg:+.2f}% today — "
                             + (f"moving the way a {opt_side} needs"
                                if _helping else
                                f"moving AGAINST this {opt_side}; the underlying has to "
                                f"reverse for this to work")),
                    "source": "setup"})
        except Exception as e:  # noqa: BLE001 — advisory must never break the panel
            log.debug("setup_read_failed", symbol=sym, err=str(e)[:100])
        # Is a reversal forming right now? The same detector the bounce
        # generator uses — so "a bounce is setting up against you" is stated in
        # the book's own language rather than as a vague warning.
        try:
            from . import bounce_detector as _bd2
            _bars = await _bd2._fetch_candles(_root2, "NSE")
            _c5 = _bd2._resample_to_5m(_bars) if len(_bars) >= 4 else []
            _pat = _bd2._detect_bounce(_c5) if len(_c5) >= 4 else None
            if _pat:
                _pat_side = _pat.get("side")
                _with_us = _pat_side == opt_side
                reasons.append({
                    "tone": "good" if _with_us else "bad",
                    "text": (f"{_root2} is printing a {_pat.get('type')} "
                             f"({_pat_side}, strength {float(_pat.get('strength') or 0):.0f}) — "
                             + ("the reversal is in this position's favour"
                                if _with_us else
                                "that reversal runs AGAINST this position")),
                    "source": "pattern"})
        except Exception as e:  # noqa: BLE001
            log.debug("pattern_read_failed", symbol=sym, err=str(e)[:100])

    # ---- 2. Where the trade stands now -----------------------------------
    move_pct = _pct(ltp, entry) if (ltp is not None and entry) else None
    if move_pct is not None:
        tone = "good" if move_pct > 0 else ("bad" if move_pct < 0 else "neutral")
        reasons.append({
            "tone": tone,
            "text": f"{sym} is {move_pct:+.1f}% against your entry of {entry:,.2f}"
                    f" (now {ltp:,.2f})",
            "source": "pnl"})

    # ---- 3. Is the stop already protecting profit? ------------------------
    # The single most reassuring fact a holder can be told, and the one most
    # likely to stop a premature manual exit: the trade can no longer lose.
    trail_active = bool(pos.get("trailActive"))
    trail_sl = pos.get("trailSL")
    sl = pos.get("sl")
    eff_stop = float(trail_sl) if trail_sl is not None else (
        float(sl) if sl is not None else None)
    if trail_active and eff_stop is not None and entry and eff_stop >= entry:
        reasons.append({
            "tone": "good",
            "text": f"Trailing stop has ratcheted to {eff_stop:,.2f}, at or above your "
                    f"entry — this position can no longer close at a loss",
            "source": "trail"})
    elif eff_stop is not None and ltp is not None:
        dist = _pct(eff_stop, ltp)
        if dist is not None:
            reasons.append({
                "tone": "bad" if abs(dist) <= 8 else "neutral",
                "text": f"Stop sits at {eff_stop:,.2f}, {abs(dist):.1f}% away from the "
                        f"current price",
                "source": "stop"})

    # ---- 4. Progress toward target ---------------------------------------
    target = pos.get("target")
    if target is not None and ltp is not None and entry:
        tgt = float(target)
        span = tgt - entry
        if span:
            prog = (ltp - entry) / span * 100.0
            if prog >= 100:
                reasons.append({"tone": "good",
                                "text": f"Target of {tgt:,.2f} has been reached",
                                "source": "target"})
            elif prog >= 50:
                reasons.append({
                    "tone": "good",
                    "text": f"{prog:.0f}% of the way to the {tgt:,.2f} target",
                    "source": "target"})

    # ---- 5. Time in trade, against this book's measured bands -------------
    age = _minutes_since(pos.get("entryTime"))
    if age is not None:
        if age > STALE_MINUTES and (move_pct or 0) < 0:
            reasons.append({
                "tone": "bad",
                "text": f"Open {age/60:.1f}h and still negative — trades held past "
                        f"{STALE_MINUTES//60}h have been this book's worst band, while "
                        f"winners have typically resolved inside an hour",
                "source": "age"})
        elif SWEET_SPOT_MIN <= age <= SWEET_SPOT_MAX:
            reasons.append({
                "tone": "neutral",
                "text": f"Open {age:.0f} minutes — inside the window where this book's "
                        f"trades have historically resolved",
                "source": "age"})
        elif age < SWEET_SPOT_MIN:
            reasons.append({
                "tone": "neutral",
                "text": f"Only {age:.0f} minutes old — the setup has not had time to work yet",
                "source": "age"})

    # ---- 6. Forced exit approaching --------------------------------------
    to_sq = _minutes_to_squareoff(pos.get("exchange"))
    if to_sq is not None and to_sq <= SQUAREOFF_WARN_MIN:
        reasons.append({
            "tone": "bad",
            "text": f"Auto square-off in {to_sq:.0f} minutes — this will be closed at "
                    f"the market price then, whatever it is",
            "source": "squareoff"})

    # ---- 7. Does the hourly trend still agree with the position? ----------
    # Only for index underlyings, and only when it can actually be measured.
    # A None here means "we could not read it", which must never be presented
    # as agreement.
    trend_disagrees = False
    root = _index_root(str(pos.get("symbol") or "") + str(pos.get("displaySymbol") or ""))
    if root:
        try:
            from . import index_intel
            tok = next((i["token"] for i in index_intel._INDICES
                        if i["symbol"] == root and i.get("token")), None)
            t1h = await index_intel.trend_1h(tok, root) if tok else None
        except Exception:  # noqa: BLE001 — advisory must never break the panel
            t1h = None
        if t1h:
            want = "bull" if "CE" in str(pos.get("symbol", "")).upper() or side == "BUY" else "bear"
            opt = (pos.get("optionType") or "").upper()
            if opt in ("CE", "PE"):
                want = "bull" if opt == "CE" else "bear"
            if t1h["bias"] == want:
                reasons.append({
                    "tone": "good",
                    "text": f"{root} 1-hour trend is {t1h['bias']} ({t1h['movePct']:+.2f}%), "
                            f"still backing this position",
                    "source": "trend1h"})
            elif t1h["bias"] == "flat":
                reasons.append({
                    "tone": "neutral",
                    "text": f"{root} 1-hour trend is flat ({t1h['movePct']:+.2f}%) — no "
                            f"longer pushing this position either way",
                    "source": "trend1h"})
            else:
                trend_disagrees = True
                reasons.append({
                    "tone": "bad",
                    "text": f"{root} 1-hour trend has turned {t1h['bias']} "
                            f"({t1h['movePct']:+.2f}%) — the move this trade was opened "
                            f"for is no longer in force",
                    "source": "trend1h"})

    # ---- 8. Support / resistance around the UNDERLYING ---------------------
    # (2026-08-11 user request, surfaced on the admin panel 2026-08-12.)
    # Indices get floor pivots from the Mongo daily history (same levels the
    # pivot entry gate trades against, so the panel and the gate agree);
    # stocks get today's session range — honest, always available, and clearly
    # labelled as such. Uses the UNDERLYING spot, not the option premium: S/R
    # on a decaying option price is numerology.
    sr: dict[str, Any] | None = None
    try:
        import re as _re
        from . import samco3 as _s3
        _root = root      # index root, when section 7 resolved one
        if not _root:
            _m = _re.match(r"^([A-Z&-]+?)(?:\d{2}[A-Z]{3}|\d{2}\d{4,})",
                           (str(pos.get("displaySymbol") or pos.get("symbol") or "")).upper())
            _root = _m.group(1) if _m else None
        if _root:
            from . import pivots as _pv
            _lv = _pv.levels(_root)
            if _lv:                                   # index → floor pivots
                _tok = _pv.INDEX_TOKENS.get(_root)
                _spot = float((await _s3.get_quote(_tok)).get("ltp") or 0) if _tok else 0.0
                if _spot > 0:
                    _below = [v for v in (_lv["s1"], _lv["s2"], _lv["bc"], _lv["prevLow"]) if v < _spot]
                    _above = [v for v in (_lv["r1"], _lv["r2"], _lv["tc"], _lv["prevHigh"]) if v > _spot]
                    sr = {"basis": "floor pivots", "underlying": _root,
                          "spot": round(_spot, 2),
                          "support": round(max(_below), 2) if _below else round(_lv["s1"], 2),
                          "resistance": round(min(_above), 2) if _above else round(_lv["r1"], 2),
                          "s1": round(_lv["s1"], 2), "r1": round(_lv["r1"], 2),
                          "cprLow": round(_lv["bc"], 2), "cprHigh": round(_lv["tc"], 2)}
            else:                                     # stock → today's range
                _q = await _s3.get_quote(_root)
                _spot = float(_q.get("ltp") or 0)
                _hi, _lo = float(_q.get("high") or 0), float(_q.get("low") or 0)
                if _spot > 0 and _hi > _lo > 0:
                    sr = {"basis": "day range", "underlying": _root,
                          "spot": round(_spot, 2),
                          "support": round(_lo, 2), "resistance": round(_hi, 2)}
        if sr:
            _dist_s = _pct(sr["support"], sr["spot"])
            _dist_r = _pct(sr["resistance"], sr["spot"])
            _near = None
            if _dist_s is not None and abs(_dist_s) <= 0.35:
                _near = ("support", "good" if side == "BUY" and "CE" in sym.upper() else "neutral")
            elif _dist_r is not None and abs(_dist_r) <= 0.35:
                _near = ("resistance", "neutral")
            reasons.append({
                "tone": _near[1] if _near else "neutral",
                "text": (f"{sr['underlying']} {sr['spot']:,.2f} — support "
                         f"{sr['support']:,.2f} / resistance {sr['resistance']:,.2f} "
                         f"({sr['basis']})"
                         + (f"; price is AT {_near[0]}" if _near else "")),
                "source": "sr"})
    except Exception as e:  # noqa: BLE001 — advisory must never break the panel
        log.debug("sr_context_failed", symbol=sym, err=str(e)[:100])

    # ---- Verdict ---------------------------------------------------------
    # Ordered by severity: a forced exit beats a broken thesis, which beats a
    # stale loser, which beats taking profit.
    at_target = (target is not None and ltp is not None
                 and entry and (ltp - entry) >= (float(target) - entry))
    # The live setup read feeds the verdict (2026-08-12): a position whose
    # underlying is moving against it AND which has a reversal printing the
    # other way is the clearest sell case there is, and for an adopted trade it
    # is the ONLY case available — there is no entry thesis to appeal to.
    _setup_bad = any(r["source"] == "setup" and r["tone"] == "bad" for r in reasons)
    _pattern_bad = any(r["source"] == "pattern" and r["tone"] == "bad" for r in reasons)
    if to_sq is not None and to_sq <= SQUAREOFF_WARN_MIN:
        verdict, headline = "EXIT", "Close it yourself before the forced square-off"
    elif _setup_bad and _pattern_bad:
        verdict, headline = "EXIT", ("The underlying is moving against this and a "
                                     "reversal is printing the other way")
    elif trend_disagrees and (move_pct or 0) < 0:
        verdict, headline = "EXIT", "The reason for this trade has gone"
    elif _setup_bad and (move_pct or 0) < 0:
        verdict, headline = "TRIM", ("Underlying is against this position and it is "
                                     "already down — cut size or set a tighter stop")
    elif age is not None and age > STALE_MINUTES and (move_pct or 0) < 0:
        verdict, headline = "EXIT", "Stale and under water — this is the losing band"
    elif at_target:
        verdict, headline = "TRIM", "Target reached — bank some of it"
    elif trail_active and eff_stop is not None and entry and eff_stop >= entry:
        verdict, headline = "HOLD", "Risk-free — let the trailing stop do the work"
    elif (move_pct or 0) > 0:
        verdict, headline = "HOLD", "Working — the thesis is intact"
    else:
        verdict, headline = "HOLD", "Give the setup room; the stop defines the risk"

    good = sum(1 for r in reasons if r["tone"] == "good")
    bad = sum(1 for r in reasons if r["tone"] == "bad")
    confidence = max(5, min(95, 50 + good * 15 - bad * 15))

    return {
        "positionId": pos.get("id"),
        "symbol": sym,
        "verdict": verdict,
        "headline": headline,
        "confidence": confidence,
        "reasons": reasons,
        "sr": sr,
        "evaluatedAt": datetime.now(timezone.utc).isoformat(),
    }


async def persist_changes(uid: str, positions: list[dict[str, Any]],
                          advice: list[dict[str, Any]]) -> int:
    """Write advice rows for positions whose verdict CHANGED, and return how
    many were written.

    Change-triggered rather than poll-triggered, deliberately. The panel polls
    every 3 seconds; persisting each evaluation would be ~20 near-identical rows
    per position per minute — noise that buries the signal and grows the table
    for nothing. What has analytical value is the transition: when a position
    went HOLD -> EXIT, what the reasons were at that moment, and what the trade
    did afterwards. That is the record needed to ask later whether the advisory
    was any good, which is the whole point of keeping history.

    The first sighting of a position is also written, so every position has an
    opening state to transition from.

    Never raises: advice is a UI affordance and must not fail a request because
    a write failed.
    """
    if not advice:
        return 0
    from app.database import client as db
    from app.repositories import users as users_data

    try:
        user_id = await users_data.ensure_user(uid)
    except Exception as e:  # noqa: BLE001
        log.warning("advice_persist_no_user", uid=uid, err=str(e))
        return 0

    by_id = {str(p.get("id")): p for p in positions}
    changed: list[dict[str, Any]] = []
    for a in advice:
        pid = str(a.get("positionId") or "")
        if not pid:
            continue
        try:
            last = await db.query_one(
                "SELECT verdict FROM position_advice_items "
                "WHERE user_id = :u AND symbol = :s "
                "ORDER BY id DESC LIMIT 1",
                {"u": user_id, "s": str(by_id.get(pid, {}).get("symbol") or a.get("symbol"))})
        except Exception:  # noqa: BLE001
            last = None
        if last and str(last.get("verdict")) == str(a.get("verdict")):
            continue
        changed.append(a)

    if not changed:
        return 0

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        batch_id = await db.insert(
            "INSERT INTO position_advice_batches (user_id, generated_at, advice_count) "
            "VALUES (:u, :g, :c)",
            {"u": user_id, "g": now, "c": len(changed)})
        for a in changed:
            pos = by_id.get(str(a.get("positionId"))) or {}
            item_id = await db.insert(
                "INSERT INTO position_advice_items "
                "(batch_id, user_id, symbol, underlying, side, qty, entry_price, ltp, "
                " sl, target, verdict, confidence, platform, raw_json, evaluated_at) "
                "VALUES (:b, :u, :sym, :und, :sd, :q, :ep, :ltp, :sl, :tg, :v, :cf, "
                "        :pf, :rj, :ev)",
                {"b": batch_id, "u": user_id,
                 "sym": str(pos.get("symbol") or a.get("symbol") or "")[:191],
                 "und": (str(pos.get("displaySymbol") or "")[:191] or None),
                 "sd": (str(pos.get("side") or "")[:16] or None),
                 "q": pos.get("qty"), "ep": pos.get("entry"), "ltp": pos.get("ltp"),
                 "sl": pos.get("sl"), "tg": pos.get("target"),
                 "v": str(a.get("verdict"))[:64], "cf": a.get("confidence"),
                 "pf": "paper",
                 "rj": json.dumps({"headline": a.get("headline"),
                                   "generator": pos.get("generator"),
                                   "convictionPct": pos.get("convictionPct")}),
                 "ev": now})
            for i, r in enumerate(a.get("reasons") or []):
                await db.insert(
                    "INSERT INTO position_advice_reasons "
                    "(advice_item_id, reason_order, tone, reason_text, source) "
                    "VALUES (:i, :o, :t, :x, :s)",
                    {"i": item_id, "o": i, "t": str(r.get("tone") or "")[:32],
                     "x": str(r.get("text") or ""), "s": str(r.get("source") or "")[:512]})
    except Exception as e:  # noqa: BLE001 — history is nice to have, not required
        log.warning("advice_persist_failed", uid=uid, err=str(e))
        return 0

    log.info("advice_persisted", uid=uid, batch=batch_id, changed=len(changed),
             verdicts=[a.get("verdict") for a in changed])
    return len(changed)


async def advise_all(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Advice for every OPEN position. Closed rows are skipped — there is no
    hold/exit decision left to make on them."""
    out: list[dict[str, Any]] = []
    for p in positions:
        if (p.get("status") or "OPEN").upper() != "OPEN":
            continue
        if not p.get("qty"):
            continue
        try:
            out.append(await advise_one(p))
        except Exception as e:  # noqa: BLE001 — one bad row must not kill the panel
            log.warning("advice_failed", symbol=p.get("symbol"), err=str(e))
    return out
