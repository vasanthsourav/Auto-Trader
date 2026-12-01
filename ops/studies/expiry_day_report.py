"""Expiry-day report — rocket + closing-auction (CAS) recorder. READ-ONLY.

RUN IT THE SAME DAY, AFTER 15:40. Samco's chart API drops an expired weekly's
history by the next morning ("No Data Found" on the 6-Oct NIFTY 22700CE on
7-Oct), so the would-have outcome of every skipped rocket trigger is only
computable on the day. The 1-minute candles fetched here are archived to
~/.greenbook/expiry-candles-<day>.json so later studies keep them.

    cd paper-trade-backend/paper-trade-api
    set -a; . ../../ops/local.env; . ../../ops/load-secrets.sh; set +a
    PYTHONPATH=. .venv/bin/python ../../ops/studies/expiry_day_report.py [--day 2026-10-08]

Writes ~/.greenbook/expiry-report-<day>.md and prints the same.

Rocket would-have model (1-min bars, current rules): entry at the trigger's
first-seen LTP; ratchet arms at RATCHET_ARM_MULT x entry and exits at
RATCHET_KEEP of the running peak when a bar's low touches it; otherwise out at
the last bar (index: settlement ≈ last traded). Bars are coarse — a ratchet hit
inside a bar fills at the floor, never better.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics as st
import sys
from datetime import date, datetime, timedelta, timezone

API = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                   "paper-trade-backend", "paper-trade-api"))
sys.path.insert(0, API)

from app.database import client as db  # noqa: E402
from app.services import expiry_rocket as R  # noqa: E402
from app.services import samco3, samco_auth  # noqa: E402
from app.services.user_context import using_uid  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
OUT_DIR = os.path.expanduser("~/.greenbook")
QUOTE_UID = os.getenv("ITB_REPORT_QUOTE_UID", "AB10001")
ARCHIVE_BAND_PCT = float(os.getenv("ITB_REPORT_ARCHIVE_BAND_PCT", "1.5"))


def _ist(ts: object) -> str:
    """DB timestamps are UTC (naive). -> 'HH:MM:SS' IST."""
    if ts is None:
        return "-"
    d = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
    return d.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%H:%M:%S")


def _f(v: object) -> float:
    try:
        return float(v) if v not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


async def _bars(token: str, day: str) -> list[dict]:
    """1-min bars as [{t: 'HH:MM' IST, o, h, l, c}] via samco3.candles."""
    from datetime import datetime as _dt, timezone as _tz
    raw = await samco3.candles(token, start_iso=f"{day}T09:15:00", end_iso=f"{day}T15:45:00")
    return [{"t": _dt.fromtimestamp(b["t"] / 1000, _tz.utc).strftime("%H:%M"),
             "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"]} for b in raw]


def would_have(entry: float, bars_after: list[dict]) -> tuple[float, float, str]:
    """(exit price, peak, how) under the ratchet rule."""
    peak, armed_floor = entry, None
    for b in bars_after:
        if armed_floor is not None and b["l"] <= armed_floor:
            return armed_floor, peak, f"ratchet {b['t']}"
        peak = max(peak, b["h"])
        armed_floor = R.ratchet_floor(entry, peak)
    last = bars_after[-1]["c"] if bars_after else entry
    return last, peak, "close"


async def rocket_section(day: str, archive: dict) -> list[str]:
    out = ["## Rocket", ""]
    sigs = await db.query(
        "SELECT symbol, trading_sym, underlying, side, strike, first_seen, prev_close, ltp, mult, "
        "spot_dist_pct, und_move_pct, score, taken_by FROM expiry_rocket_signals WHERE day=:d "
        "ORDER BY first_seen", {"d": day})
    trades = await db.query(
        "SELECT u.samco_uid uid, t.symbol, t.entry_price, t.exit_price, t.qty, t.pnl, t.exit_reason, "
        "t.entry_time, t.exit_time FROM paper_trades t JOIN users u ON u.id=t.user_id "
        "WHERE t.generator='expiry-rocket' AND DATE(CONVERT_TZ(t.entry_time,'+00:00','+05:30'))=:d "
        "ORDER BY t.entry_time", {"d": day})
    out.append(f"Triggers recorded: **{len(sigs)}** · taken by someone: "
               f"**{sum(1 for s in sigs if s['taken_by'])}** · paper trades: **{len(trades)}**")
    if trades:
        out += ["", "| account | contract | entry | exit | qty | P&L | why | in → out (IST) |",
                "|---|---|---|---|---|---|---|---|"]
        for t in trades:
            out.append(f"| {t['uid']} | {t['symbol']} | {_f(t['entry_price']):.2f} | "
                       f"{_f(t['exit_price']):.2f} | {t['qty']} | {_f(t['pnl']):+,.0f} | "
                       f"{t['exit_reason']} | {_ist(t['entry_time'])} → {_ist(t['exit_time'])} |")
        out.append(f"\nRocket paper P&L: **₹{sum(_f(t['pnl']) for t in trades):+,.0f}** "
                   "(fills at LTP — optimistic on wide spreads)")
    if not sigs:
        out += ["", "No trigger all day. Check the log for `expiry_rocket_quote_cap`, the mover "
                "gate (index needs ≥ ITB_ROCKET_INDEX_MIN_MOVE_PCT) and `arya_feed_stale`."]
        return out
    rows = []
    for s in sigs:
        bars = archive.get(s["symbol"]) or await _bars(s["symbol"], day)
        archive[s["symbol"]] = bars
        t0 = _ist(s["first_seen"])[:5]
        after = [b for b in bars if b["t"] > t0]
        entry = _f(s["ltp"])
        exit_px, peak, how = would_have(entry, after)
        rows.append((s, entry, exit_px, peak, how))
    out += ["", "Would-have, every trigger (taken or not):", "",
            "| first seen | contract | prev | entry | mult | peak | exit | x entry | how | taken |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for s, entry, exit_px, peak, how in rows:
        out.append(f"| {_ist(s['first_seen'])} | {s['trading_sym']} | {_f(s['prev_close']):.2f} | "
                   f"{entry:.2f} | {_f(s['mult']):.1f} | {peak:.2f} | {exit_px:.2f} | "
                   f"{exit_px / entry if entry else 0:.2f} | {how} | {s['taken_by'] or ''} |")
    taken = [x for x in rows if x[0]["taken_by"]]
    skipped = [x for x in rows if not x[0]["taken_by"]]
    for name, grp in (("taken", taken), ("skipped", skipped)):
        if grp:
            mult = [x[2] / x[1] for x in grp if x[1]]
            out.append(f"\n{name}: n={len(grp)}, median exit/entry {st.median(mult):.2f}x, "
                       f"winners {sum(1 for m in mult if m > 1)}/{len(mult)}")
    out.append("\nThe question this answers: does the ranking's pick beat the triggers it skipped?")
    return out


async def cas_section(day: str) -> list[str]:
    out = ["## Closing auction (CAS)", ""]
    idx = await db.query(
        "SELECT ts, underlying, ltp, ind_cls, imb_qty, cas_key FROM cas_ticks "
        "WHERE day=:d AND kind='index' ORDER BY underlying, ts", {"d": day})
    if not idx:
        return out + ["No cas_ticks for this day — was the recorder deployed and "
                      "ITB_CAS_SETTLE=1 in the live process (`ps eww`)?"]
    for u in sorted({r["underlying"] for r in idx}):
        rs = [r for r in idx if r["underlying"] == u]
        with_ind = [r for r in rs if r["ind_cls"] is not None]
        out.append(f"### {u}")
        out.append(f"Ticks {len(rs)} ({_ist(rs[0]['ts'])}–{_ist(rs[-1]['ts'])}); casKey "
                   f"{sorted({r['cas_key'] for r in rs if r['cas_key']})}")
        # Freeze: the longest run of identical index LTPs.
        best, run_start, prev = (0, None, None), None, None
        for i, r in enumerate(rs):
            if prev is not None and r["ltp"] == prev:
                if run_start is None:
                    run_start = i - 1
                if i - run_start > best[0]:
                    best = (i - run_start, run_start, i)
            else:
                run_start = None
            prev = r["ltp"]
        if best[1] is not None:
            a, b = rs[best[1]], rs[best[2]]
            out.append(f"Index frozen at {_f(a['ltp']):,.2f} from {_ist(a['ts'])} to {_ist(b['ts'])}")
        final = _f(rs[-1]["ltp"])
        out.append(f"Last index print recorded: {final:,.2f}")
        if not with_ind:
            out.append("**indClsPrc never populated** — Samco does not publish an indicative "
                       "close for this index (or the field name differs). The CAS idea needs "
                       "another source for this exchange.")
            continue
        vals = [_f(r["ind_cls"]) for r in with_ind]
        out.append(f"indClsPrc first seen {_ist(with_ind[0]['ts'])} at {vals[0]:,.2f}; range "
                   f"{min(vals):,.2f}–{max(vals):,.2f}; last {vals[-1]:,.2f} at {_ist(with_ind[-1]['ts'])}; "
                   f"final vs first {vals[-1] - vals[0]:+,.2f}")
        imb = [r["imb_qty"] for r in with_ind if r["imb_qty"] is not None]
        if imb:
            out.append(f"imbQty first {imb[0]:,} last {imb[-1]:,}")
        cands = await db.query(
            "SELECT ts, trading_sym, side, strike, ind_cls, value_at_ind, ask, edge_ratio, reason, taken_by "
            "FROM cas_candidates WHERE day=:d AND underlying=:u ORDER BY ts", {"d": day, "u": u})
        if cands:
            reasons: dict[str, int] = {}
            for c in cands:
                reasons[c["reason"] or "VALID"] = reasons.get(c["reason"] or "VALID", 0) + 1
            out.append(f"Candidates evaluated {len(cands)}: {reasons}")
            ratios = [_f(c["edge_ratio"]) for c in cands if c["edge_ratio"] is not None]
            if ratios:
                q = sorted(ratios)
                out.append(f"value/ask: median {st.median(q):.2f}, p90 {q[int(len(q) * 0.9) - 1]:.2f}, "
                           f"max {q[-1]:.2f} (entry rule needs ≥ ITB_CAS_EDGE_MULT)")
            valid = [c for c in cands if c["reason"] is None]
            if valid:
                out.append(f"First valid {_ist(valid[0]['ts'])} {valid[0]['trading_sym']} value "
                           f"{_f(valid[0]['value_at_ind']):.2f} vs ask {_f(valid[0]['ask']):.2f}")
        # Did the options lag? ask of each depth strike vs its value at the FINAL close.
        opt = await db.query(
            "SELECT ts, trading_sym, side, strike, ltp, ask FROM cas_ticks WHERE day=:d AND "
            "underlying=:u AND kind='option' AND ask IS NOT NULL ORDER BY trading_sym, ts",
            {"d": day, "u": u})
        if opt and final:
            out += ["", "Lag check — ask vs value at the final close, per depth strike:", "",
                    "| strike | first ask w/ indicative | value@final | best ask/value seen (time) |",
                    "|---|---|---|---|"]
            first_ind_ts = with_ind[0]["ts"]
            for sym in sorted({o["trading_sym"] for o in opt}):
                os_ = [o for o in opt if o["trading_sym"] == sym and o["ts"] >= first_ind_ts]
                if not os_:
                    continue
                k, side = _f(os_[0]["strike"]), os_[0]["side"]
                v = max(0.0, final - k) if side == "CE" else max(0.0, k - final)
                cheapest = min(os_, key=lambda o: _f(o["ask"]))
                out.append(f"| {sym} | {_f(os_[0]['ask']):.2f} | {v:.2f} | "
                           f"{_f(cheapest['ask']):.2f} ({_ist(cheapest['ts'])}) |")
    trades = await db.query(
        "SELECT u.samco_uid uid, t.symbol, t.entry_price, t.exit_price, t.qty, t.pnl, t.meta_json "
        "FROM paper_trades t JOIN users u ON u.id=t.user_id WHERE t.generator='cas-settle' "
        "AND DATE(CONVERT_TZ(t.entry_time,'+00:00','+05:30'))=:d", {"d": day})
    out.append(f"\nCAS paper trades: {len(trades)}")
    for t in trades:
        m = json.loads(t["meta_json"] or "{}")
        honest = (_f(m.get("intrinsicAtClose")) - _f(m.get("askAtEntry"))) * int(t["qty"] or 0)
        out.append(f"- {t['uid']} {m.get('tradingSymbol')} entry {_f(t['entry_price']):.2f} "
                   f"(ask {m.get('askAtEntry')}) → {_f(t['exit_price']):.2f}, book P&L "
                   f"{_f(t['pnl']):+,.0f}; at-ask vs official intrinsic {honest:+,.0f}")
    return out


async def archive_near_strikes(day: str, archive: dict) -> int:
    """Keep the day's 1-min path for strikes near the close — gone tomorrow."""
    d = datetime.fromisoformat(day).replace(hour=12, tzinfo=IST)
    R._contracts_cache.update(day=None, rows=[])
    cs = [c for c in R.contracts_expiring_today(d) if R.is_index(c["underlying"])]
    n = 0
    for u in sorted({c["underlying"] for c in cs}):
        spot_bars = await _bars(R.INDEX_SPOT[u], day)
        archive[R.INDEX_SPOT[u]] = spot_bars
        ref = spot_bars[-1]["c"] if spot_bars else 0
        if not ref:
            continue
        for c in cs:
            if c["underlying"] == u and abs(c["strike"] - ref) / ref * 100 <= ARCHIVE_BAND_PCT \
                    and c["symbol"] not in archive:
                archive[c["symbol"]] = await _bars(c["symbol"], day)
                n += 1
    return n


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default=datetime.now(IST).date().isoformat())
    day = ap.parse_args().day
    date.fromisoformat(day)
    samco3.set_session(QUOTE_UID, await samco_auth.get_token_for(QUOTE_UID))
    archive: dict = {}
    with using_uid(QUOTE_UID):
        lines = [f"# Expiry-day report {day}", ""]
        for section in (rocket_section(day, archive), cas_section(day)):
            try:
                lines += await section + [""]
            except Exception as e:  # noqa: BLE001 — one section failing must not lose the other
                lines += [f"(section failed: {e})", ""]
        try:
            n = await archive_near_strikes(day, archive)
            lines.append(f"Archived 1-min bars: {len(archive)} instruments ({n} near-strike) → "
                         f"expiry-candles-{day}.json")
        except Exception as e:  # noqa: BLE001
            lines.append(f"(archive failed: {e})")
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, f"expiry-candles-{day}.json"), "w") as f:
        json.dump(archive, f)
    text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, f"expiry-report-{day}.md"), "w") as f:
        f.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
