"""Live signal queue for the dashboard (2026-07-17) — the trades "in line",
grouped by segment (INDEX / STOCK / MCX) with conviction and WHY each will or
won't fire, so the user can see the pipeline on the dashboard instead of asking.

Read-only: computes nothing that touches an order. Each candidate is annotated
with the same gates the live entry path applies — segment on/off, the reversal
filter, real-chain cost, affordability — so "will it fire?" is honest.
"""
from __future__ import annotations

import os
import datetime as _dt
import os as _os
import time as _time
from datetime import date, datetime, timezone
from typing import Any

import structlog

log = structlog.get_logger("signal_queue")

_INDEX = {"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "MIDCPNIFTY", "BANKEX"}
# Mirror the entry path: the reversal filter only BLOCKS a fire when it's
# actually enforced (same env `entry.py` reads). When unset it's shadow-only,
# so the queue must not present it as a blocker.
_REV_ENFORCED = bool(os.getenv("ITB_REVERSAL_FILTER_SIGNAL", "").strip())

# Which qualifying credit spreads exist is a market-wide read (index chains), not
# user-specific, and the scan fetches option chains (~5s cold). Cache it briefly
# so the panel's 30s refresh doesn't re-scan every time.
_QUAL_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_QUAL_TTL_S = 45.0


async def warm_spread_scan(uid: str | None = None) -> dict[str, Any]:
    """Refresh the credit-spread scan OFF the request path (2026-07-31).

    The 45s cache above stops a hot panel re-scanning, but nothing ever filled
    it in the background — so the first caller after every process start (or any
    gap longer than the TTL) paid the full ~5s chain scan and the panel sat on
    "Loading…". Measured cold 5.9s vs warm 0.8s.

    A scheduler job calls this on a cadence shorter than the TTL, so the cache is
    never cold when a user arrives. Best-effort: on failure the stale entry is
    left in place and the request path still works exactly as before."""
    from app.services import spread_signals as _ss
    t0 = _time.time()
    try:
        data = await _ss.scan_all_credit_spreads(uid)
    except Exception as e:  # noqa: BLE001 — a warm-up must never raise
        log.info("spread_scan_warm_failed", err=str(e)[:120])
        return {"ok": False, "error": str(e)[:120]}
    if data is not None:
        _QUAL_CACHE.update(at=_time.time(), data=data)
    return {"ok": True, "candidates": len(data or []),
            "ms": round((_time.time() - t0) * 1000)}


def _seg_of(underlying: str, exch: str, tok: str) -> str:
    if (tok or "").endswith("_MFO") or (exch or "").upper() in ("MCX", "MFO"):
        return "MCX"
    if (underlying or "").upper() in _INDEX:
        return "INDEX"
    return "STOCK"


# ── Whole-queue cache + background warmer (2026-08-07) ───────────────────────
# build() measured 3.1-5.6s during market hours: it prices every candidate and
# re-runs the gate stack. That is fine as a scheduled computation and hopeless
# as a request handler — the panel could not refresh faster than its own cost,
# so asking for it more often just queued requests against the broker.
#
# So the cost moves OFF the request path: a scheduler job recomputes each
# (uid, book) on a cadence, and the endpoint serves whatever is in hand,
# instantly. The UI can then poll at 1s and always get the freshest completed
# scan rather than waiting on a fresh one.
#
# STALENESS IS EXPLICIT. Every response carries `asOf` and `ageMs` so the panel
# can show how old the read is. A cached signal that silently looks live is how
# a user acts on a gate decision that no longer holds.
_Q_CACHE: dict[str, dict[str, Any]] = {}
_Q_MAX_AGE_S = float(_os.getenv("ITB_QUEUE_CACHE_MAX_AGE_S", "20"))


def _q_key(uid: str, book: str) -> str:
    return f"{uid}::{book}"


async def build_cached(uid: str, book: str = "live") -> dict[str, Any]:
    """Serve the last completed scan; build inline only if nothing usable exists.

    The inline fallback matters on the first request after a restart — better a
    slow first paint than an empty panel.
    """
    key = _q_key(uid, book)
    hit = _Q_CACHE.get(key)
    now = _time.time()
    if hit and (now - hit["at"]) <= _Q_MAX_AGE_S:
        age = int((now - hit["at"]) * 1000)
        return {**hit["data"], "asOf": hit["iso"], "ageMs": age, "cached": True}
    data = await build(uid, book)
    _Q_CACHE[key] = {"at": now, "iso": _dt.datetime.now(
        _dt.timezone.utc).isoformat(), "data": data}
    return {**data, "asOf": _Q_CACHE[key]["iso"], "ageMs": 0, "cached": False}


async def warm_queue(uid: str, book: str = "live") -> dict[str, Any]:
    """Recompute one (uid, book) into the cache. Called by the scheduler.

    Best-effort: on failure the previous entry is LEFT IN PLACE rather than
    cleared, so a transient broker error degrades freshness instead of blanking
    the panel.
    """
    t0 = _time.time()
    try:
        data = await build(uid, book)
    except Exception as e:  # noqa: BLE001
        log.info("queue_warm_failed", uid=uid, book=book, err=str(e)[:120])
        return {"ok": False}
    _Q_CACHE[_q_key(uid, book)] = {
        "at": _time.time(),
        "iso": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "data": data}
    return {"ok": True, "ms": int((_time.time() - t0) * 1000)}


async def build(uid: str, book: str = "live") -> dict[str, Any]:
    """{segments: {INDEX/STOCK/MCX: {enabled, threshold, candidates:[...]}}}

    `book` selects the affordability base (parity 2026-07-20): "paper" prices
    candidates against the practice corpus cash so the panel works in paper mode
    (the live-margin read is 0 for a user with no live session); "live" uses the
    real broker margin. Thresholds, enables, real-chain cost, reversal filter and
    DTE are book-agnostic — identical pipeline, just a different wallet."""
    from app.services import signals as sig_mod, reversal_shadow as rs, samco3, samco_auth
    from app.live_sleeve import execute as ex
    from app.repositories import users as users_data

    # Bind the user's own session so margin + quote reads work (they hit the
    # broker under the account's session; without this available_margin reads 0).
    _sid = await samco_auth.get_token_for(uid)
    _prev = None
    if _sid:
        _prev = samco3.current_session()
        samco3.set_session(uid, _sid, await samco_auth.get_order_token_for(uid))

    prof = await users_data.get_profile(uid) or {}
    if book == "live":
        # Segment on/off + thresholds for the LIVE book MUST come from
        # live_settings, NEVER the paper profile (2026-07-23): the panel was
        # showing Index/MCX ON — flags the user turned OFF for real money — because
        # it read the paper profile. The real fire gate (trader.py) already reads
        # live_settings; this aligns the display with what actually fires.
        from app.live_sleeve import settings as _lset
        _ls = await _lset.get(uid)
        enabled = {
            "INDEX": bool(_ls.get("enableIndexOptions")),
            "STOCK": bool(_ls.get("enableStockOptions")),
            "MCX": bool(_ls.get("enableMcx")),
        }
        thr = {
            "INDEX": float(_ls.get("indexThreshold") or prof.get("indexThreshold") or prof.get("successThreshold") or 55),
            "STOCK": float(_ls.get("stockThreshold") or prof.get("successThreshold") or 55),
            "MCX": float(_ls.get("mcxThreshold") or prof.get("mcxThreshold") or 55),
        }
    else:
        enabled = {
            "INDEX": prof.get("enableIndexOptions", True) is not False,
            "STOCK": prof.get("enableStockOptions", True) is not False,
            "MCX": prof.get("enableMcx", True) is not False,
        }
        thr = {
            "INDEX": float(prof.get("indexThreshold") or 55),
            "STOCK": float(prof.get("successThreshold") or 55),
            "MCX": float(prof.get("mcxThreshold") or 55),
        }

    # The card must reason with the SAME numbers the entry path uses, or it
    # drifts from the engine — see the conviction-ceiling note below.
    _seg_key = {"INDEX": "index", "STOCK": "stock", "MCX": "mcx"}
    try:
        _win = prof.get("convictionWindow") or {}
        _cw_lo = {k: float((_win.get(v) or {}).get("min", 55)) for k, v in _seg_key.items()}
        _cw_hi = {k: float((_win.get(v) or {}).get("max", 100)) for k, v in _seg_key.items()}
    except Exception:  # noqa: BLE001 — display must never break on a settings read
        _cw_lo = _cw_hi = None
    def _eff_floor(seg: str) -> float:
        """The bar a signal must actually clear = the strictest live gate."""
        return max(float(thr.get(seg, 0)),
                   float((_cw_lo or {}).get(seg, 0)))

    try:
        from app.services import entry as _entry_gate
        # Time-based and identical for every index candidate — evaluate once.
        _index_win = await _entry_gate._index_window_check(uid)
    except Exception:  # noqa: BLE001 — display must never break on a gate import
        _entry_gate, _index_win = None, None

    # avail_ok distinguishes a real balance from a FAILED funds read. When the
    # read fails (blank Samco payload / dropped session), we must NOT render every
    # candidate as "no funds" against a phantom ₹0 (2026-07-21: account held
    # ₹12k+ but a flaky read showed ₹0). On a failed read we skip the affordability
    # gate entirely and flag the funds line as unavailable.
    avail_ok = True
    if book == "paper":
        # Paper affordability = practice corpus cash (no live broker margin).
        from app.repositories import corpus as corpus_data
        _c = await corpus_data.get_corpus(uid) or {}
        avail = float(_c.get("current_corpus") or 0)
    else:
        try:
            avail, avail_ok = await ex.available_margin_status(uid)
        except Exception:  # noqa: BLE001
            avail, avail_ok = 0.0, False
    ex._load_scrip()

    # ── Engine state for an HONEST "will it fire?" (user 2026-07-20) — replicate
    # the real entry gates so READY means it genuinely fires this cycle and every
    # other status shows the true reason. All best-effort with a timeout: a failed
    # or slow lookup degrades that one check, never the panel.
    import asyncio as _aio
    from app.services import (paper_broker as _pb, spread_broker as _sb,
                              spread_engine as _se, spread_signals as _ss)
    from app.repositories import corpus as _corpus

    async def _safe(coro, default):
        try:
            return await _aio.wait_for(coro, timeout=5)
        except Exception:  # noqa: BLE001
            return default

    import time as _time
    from collections import Counter as _Counter
    _open_pos = await _safe(_pb.get_positions(), []) or []
    _open_spreads = await _safe(_sb.list_open_spreads(uid), []) or []
    _spread_cap = await _safe(_se.max_open_spreads(), 999)
    _now = _time.time()
    if _QUAL_CACHE["data"] is not None and (_now - _QUAL_CACHE["at"]) < _QUAL_TTL_S:
        _qual = _QUAL_CACHE["data"]
    else:
        _qual = await _safe(_ss.scan_all_credit_spreads(uid), None)  # None ⇒ scan unavailable
        if _qual is not None:
            _QUAL_CACHE.update(at=_now, data=_qual)
    if book == "live":
        # Live cap MUST come from the real order book + live_settings — NOT the
        # shared corpus counter, which paper fills also bump. Reading corpus here
        # made the LIVE panel show a phantom "daily trade cap reached (6/6)" off
        # 6 PAPER fills while the real book had fired 0 orders (2026-07-21).
        from app.live_sleeve import book as _lbook, settings as _lset
        _ls = await _safe(_lset.get(uid), {}) or {}
        _max_trades = int(_ls.get("maxOrdersPerDay") or 0)
        _trades_today = await _safe(_lbook.orders_today(uid), 0) or 0
    else:
        _cc = await _safe(_corpus.get_corpus(uid), {}) or {}
        _trades_today = int(_cc.get("trades_today") or 0)
        _max_trades = int(prof.get("maxTradesPerDay") or 6)
    # 0 / NULL cap ⇒ no cap (never falsely block).
    _cap_reached = _max_trades > 0 and _trades_today >= _max_trades
    # Concentration cap — matches entry.py: paper is relaxed (10/underlying), live 3.
    _conc_cap = 10 if book == "paper" else int(os.getenv("ITB_MAX_POS_PER_UNDERLYING", "3") or 3)

    def _u_of(sym: str) -> str:
        try:
            return (rs._underlying_of(sym or "", None) or "").upper()
        except Exception:  # noqa: BLE001
            return ""
    _held_counts = _Counter(u for u in (_u_of(p.get("symbol")) for p in _open_pos) if u)
    _spread_set = {((sp.get("underlying") or "").upper(), sp.get("type")) for sp in _open_spreads}
    _qual_set = (None if _qual is None
                 else {((sp.get("underlying") or "").upper(), sp.get("type")) for sp in _qual})

    # Authoritative per-contract verdicts from the auto-trader's OWN decision log
    # — this is the only place the queue can see the pipeline gates the mechanical
    # checks above can't reproduce (the LLM judge, edge filter, don't-fight-index,
    # etc.). Keyed by option symbol, newest wins, recent window only so a stale
    # veto doesn't stick after conditions change.
    from app.services import strategies as _strat_svc
    from app.repositories import strategies as _strat_repo
    _RECENT_DEC_S = 1800.0  # 30 min
    _decisions: dict[str, dict[str, Any]] = {}
    try:
        _dnow = datetime.now(timezone.utc)
        for _st in (await _safe(_strat_svc.active_agentic_strategies_for(uid), []) or []):
            for _r in (await _safe(_strat_repo.recent_signal_decisions(int(_st["id"]), 60), []) or []):
                _sym = (_r.get("symbol") or "").upper()
                if not _sym or _sym in _decisions:
                    continue
                try:
                    _fa = datetime.fromisoformat((_r.get("fired_at") or "").replace("Z", "+00:00"))
                    if (_dnow - _fa).total_seconds() > _RECENT_DEC_S:
                        continue
                except Exception:  # noqa: BLE001
                    pass
                _decisions[_sym] = _r
    except Exception:  # noqa: BLE001
        _decisions = {}

    # Live regime (2026-07-20) — classify once; tag each candidate with-trend /
    # counter-trend / range so the panel shows what's fighting the tape. Shadow
    # only: informational, never blocks here.
    from app.services import regime_router as _rr
    _regime_cls = await _safe(_rr.current(), {"regime": "UNKNOWN"})
    _regime = _regime_cls.get("regime", "UNKNOWN")

    # Entry-window state, computed ONCE per request per segment (it's a clock
    # test, so it can't change between candidates in one pass). Uses the engine's
    # own gate so the card can never claim "eligible to fire" for a segment the
    # engine will refuse on time — see the note at the _win_ok call site.
    from app.services.entry import _check_entry_window as _cew
    _win_cache: dict[str, dict[str, Any]] = {}

    def _win(seg_name: str) -> dict[str, Any]:
        if seg_name not in _win_cache:
            try:
                _win_cache[seg_name] = _cew("MCX" if seg_name == "MCX" else "FNO")
            except Exception:  # noqa: BLE001 — never break the queue on a gate read
                _win_cache[seg_name] = {"ok": True}
        return _win_cache[seg_name]

    def _win_ok(seg_name: str) -> bool:
        return bool(_win(seg_name).get("ok", True))

    def _win_why(seg_name: str) -> str:
        return str(_win(seg_name).get("reason") or "")

    payload = await sig_mod.get_signals(uid)
    sigs = (payload.get("signals") or [])
    out: dict[str, dict[str, Any]] = {
        seg: {"enabled": enabled[seg], "threshold": thr[seg], "candidates": []}
        for seg in ("INDEX", "STOCK", "MCX")
    }

    # REAL cost, not the estimate (2026-07-31). The panel showed the signal's
    # own estimate — which execute.py documents as running "30-42% light on
    # stock candidates and up to 100x on MCX" — so a card could read Rs 5,298
    # with a green Funds tick and then be refused at Rs 7,948 on the BUY. The
    # user only learned the real number by trying to trade.
    #
    # The estimate was used because a per-candidate quote cost ~3.8s cold. That
    # is no longer true: the arya subscription holds ticks in memory and the
    # batched RPC is ~10ms, so we price every candidate in ONE round trip and
    # the number on the card is the number the order will need.
    _real_px: dict[str, float] = {}
    try:
        _toks = [t for t in (ex.resolve_tradable_sym(x) for x in sigs) if t]
        if _toks:
            from app.services.grpc import stream as _stream
            _stream.subscribe(_toks, owner="signals")
            for _t in _toks:
                _v = _stream.latest(_t)
                if _v:
                    _real_px[_t] = _v
            _miss = [t for t in _toks if t not in _real_px]
            if _miss:
                from app.services.grpc import grpc_client as _arya
                for _q in await _arya.get_multi_quote(_miss):
                    _tk, _l = str(_q.get("token") or ""), float(_q.get("ltp") or 0)
                    if _tk and _l > 0:
                        _real_px[_tk] = _l
    except Exception as e:  # noqa: BLE001 — fall back to the estimate, never fail
        log.info("queue_real_price_failed", err=str(e)[:120])

    for s in sigs:
        try:
            tok = ex.resolve_tradable_sym(s)
            m = ex.contract_meta(tok) if tok else {}
            und = (m.get("sn") or s.get("symbol") or "").upper()
            seg = _seg_of(und, (s.get("exchange") or m.get("exc") or ""), tok or "")
            conv = float(s.get("convictionPct") or 0)
            lot = int(m.get("lotSiz") or s.get("lotSize") or 0)
            # Cost = the signal's own estimate. The panel is INFORMATIONAL and
            # must load instantly; a per-candidate live quote made this a ~3.8s
            # cold call that left the dashboard panel stuck on "Loading…" and the
            # 30s poll perpetually slow (2026-07-20). Estimate is close enough
            # for a "what's in line" view.
            _px = _real_px.get(tok or "")
            _cost_src = "estimate"
            if _px and lot > 0:
                # Units, not lots: MCX quotes are per unit and the lot multiplies.
                cost = float(_px) * lot
                _cost_src = "live"
            else:
                cost = float(s.get("tradeCost") or 0)
                if not cost and lot > 0:
                    cost = float(s.get("entry") or s.get("estPremium") or 0) * lot
            # Reversal filter is enforcement-only (shadow) — skip the slow
            # per-candidate candle read here; it never blocks the queue anymore.
            fpass = None
            # DTE
            dte = None
            try:
                d, mo, y = (m.get("exp") or "").split("/")
                dte = (date(2000 + int(y), int(mo), int(d)) - date.today()).days
            except Exception:  # noqa: BLE001
                dte = None
            # Why it will / won't fire — first blocking reason wins.
            if not tok:
                status, why = "blocked", "contract not tradable"
            elif not enabled[seg]:
                status, why = "disabled", f"{seg.lower()} options turned off"
            elif conv < _eff_floor(seg):
                # TWO floors are live, not one: trader.py still enforces the old
                # per-segment threshold AND entry.py enforces the conviction
                # window. A signal must clear BOTH, so the card shows whichever
                # binds — using only the window would print READY on a signal the
                # threshold refuses.
                status, why = "waiting", (
                    f"conviction {conv:.0f}% below the {seg.lower()} floor "
                    f"of {_eff_floor(seg):.0f}%")
            elif _cw_hi is not None and conv > _cw_hi.get(seg, 100):
                # A CEILING IS NOT A THRESHOLD (2026-08-10). This card used to
                # compare conviction against a single floor, so a 95% signal read
                # as comfortably PASSING while the entry path refused it for
                # being ABOVE the window. That is how the whole board can look
                # READY and never fire. Every reason below is now DELEGATED to
                # the real gate in app/services/entry.py rather than restated
                # here — restating it is exactly what caused the drift.
                status, why = "blocked", (
                    f"conviction {conv:.0f}% above the {seg.lower()} ceiling "
                    f"of {_cw_hi[seg]:.0f}% — the highest-scoring signals lost the most")
            elif _entry_gate is not None and not _entry_gate._premium_floor_check(
                    _seg_key[seg], s)["ok"]:
                status, why = "blocked", _entry_gate._premium_floor_check(
                    _seg_key[seg], s)["reason"]
            elif seg == "INDEX" and _index_win is not None and not _index_win["ok"]:
                status, why = "waiting", _index_win["reason"]
            elif _cap_reached:
                status, why = "blocked", f"daily trade cap reached ({_trades_today}/{_max_trades})"
            elif not _win_ok(seg):
                # ENTRY WINDOW (2026-08-03, permanent fix). The card used to show
                # MCX candidates as "eligible to fire" all evening, because the
                # only thing that could contradict the optimistic estimate was the
                # engine's own decision row — and that lookup is keyed by the
                # engine's `symbol` (token form, e.g. 573626_MFO) while this side
                # looks up `optionSymbol` (human form, CRUDEOIL17AUG267600PE).
                # Family-deduped candidates (CRUDEOILM against CRUDEOIL) get no
                # decision row of their own at all, so nothing ever overrode them.
                #
                # The window is a pure clock+segment test, so it needs no lookup.
                # Calling entry._check_entry_window — the SAME function the engine
                # gates on — means the card and the engine cannot drift: change the
                # cutoff (or ITB_MCX_ENTRY_CUTOFF) and both move together.
                status, why = "blocked", (_win_why(seg) or "outside entry window")
            elif dte is not None and dte < 1:
                status, why = "blocked", "0DTE — expires today"
            elif seg == "INDEX":
                # Index momentum is expressed as a CREDIT SPREAD, not an option buy.
                _want = "bull_put" if s.get("side") == "CE" else "bear_call"
                _wl = _want.replace("_", " ")
                if (und, _want) in _spread_set:
                    status, why = "blocked", f"already running a {_wl} spread on {und}"
                elif len(_open_spreads) >= _spread_cap:
                    status, why = "blocked", f"max open spreads reached ({len(_open_spreads)}/{_spread_cap})"
                elif _qual_set is not None and (und, _want) not in _qual_set:
                    status, why = "waiting", f"→ {_wl} spread — none clears the credit/RoR bar yet"
                else:
                    status, why = "ready", f"→ {_wl} credit spread — eligible to fire"
            elif _held_counts.get(und, 0) >= _conc_cap:
                status, why = "blocked", f"position cap reached on {und} ({_held_counts[und]}/{_conc_cap})"
            elif cost and avail > 0 and cost > avail:
                # Gate on funds only when we have a POSITIVE balance (fresh read,
                # or the last-known-good value on a transient Samco blank). A true
                # unknown (avail == 0, no recent cache) must NOT masquerade as
                # "no funds" — skip the gate rather than show ₹0 (2026-07-24).
                status, why = "no-funds", f"needs ₹{cost:,.0f} > ₹{avail:,.0f} available"
            else:
                status, why = "ready", "passes all gates — eligible to fire"
            # Authoritative override — the engine actually evaluated this exact
            # contract. Its verdict wins over the optimistic mechanical estimate,
            # so a candidate the LLM judge (or another pipeline gate) skipped can
            # never show READY. Only reasons the mechanical pass didn't already
            # catch are surfaced here.
            _dec = _decisions.get((s.get("optionSymbol") or "").upper())
            if _dec and status == "ready" and _dec.get("decision") in ("skipped", "rejected"):
                _rt = (_dec.get("reason_text") or _dec.get("reason_code") or "").strip()
                _code = _dec.get("reason_code") or ""
                if _code == "llm_judge":
                    status, why = "blocked", f"AI judge held it: {_rt}"
                elif _rt:
                    status, why = "blocked", f"engine skipped: {_rt}"
            _align = _rr.align(s.get("side"), _regime)[0]
            out[seg]["candidates"].append({
                # `id` and `lotSize` carry through so the Signals page can offer a
                # manual BUY (2026-07-29): the id is what POST /api/signals/buy
                # re-reads the signal by, and lotSize seeds the quantity input.
                "id": s.get("id"), "lotSize": s.get("lotSize"),
                "display": m.get("tsym") or s.get("optionSymbol") or s.get("symbol"),
                "symbol": und, "side": s.get("side"), "strike": s.get("strike"),
                "convictionPct": round(conv, 1), "costInr": round(cost) if cost else None,
                "costSource": _cost_src,
                "dte": dte, "filterPass": fpass, "status": status, "why": why,
                "regimeAlignment": _align,
            })
        except Exception as e:  # noqa: BLE001 — one bad signal never breaks the panel
            log.info("signal_queue_item_failed", err=str(e)[:90])

    if _prev is not None:
        samco3.set_session(*_prev)
    for seg in out:
        out[seg]["candidates"].sort(key=lambda c: -(c.get("convictionPct") or 0))

    # One fire per STRATEGY per cycle: the FNO strategy (index + stock) fires the
    # single highest-conviction READY candidate each cycle; MCX fires its own. Mark
    # the rest so the user sees they're queued, not stuck. Only the top of each
    # group keeps a plain READY.
    def _mark_queue(seg_keys: tuple[str, ...]) -> None:
        ready = [c for k in seg_keys for c in out[k]["candidates"] if c["status"] == "ready"]
        ready.sort(key=lambda c: -(c.get("convictionPct") or 0))
        for i, c in enumerate(ready):
            if i == 0:
                c["why"] = "next to fire — " + c["why"]
            else:
                c["why"] = c["why"] + " · queued behind higher-conviction this cycle"
    _mark_queue(("INDEX", "STOCK"))
    _mark_queue(("MCX",))

    return {"segments": out, "availableInr": round(avail),
            "fundsOk": avail_ok,  # False ⇒ funds read failed; UI shows "unavailable", not ₹0
            "regime": _regime, "trendPct": _regime_cls.get("trend_pct"),
            "at": datetime.now().isoformat(timespec="seconds")}
