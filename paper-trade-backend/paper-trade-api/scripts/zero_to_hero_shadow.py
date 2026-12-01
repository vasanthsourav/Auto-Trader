#!/usr/bin/env python3
"""Zero->Hero expiry — FORWARD SHADOW observer (zero risk, real premiums).

Watches live EXPIRY power hours, and when the zero-to-hero triggers fire it
records what it WOULD have entered (real OTM premium from the live chain),
then tracks that shadow position minute-by-minute against the real chain and
logs the outcome. It NEVER places an order — pure observation to collect a
real, honest sample of hit-rate / multiple / slippage before any live rupee.

Spec: docs/strategy-zero-to-hero-expiry.md

Data:
  * /api/signals        → index spot (underlyingLtp) + current expiryISO
  * /api/option-chain    → real OTM premiums (defensive parse; raw shape is
                           dumped to the ledger on first contact so the exact
                           Samco field names auto-confirm on the first live run)

Ledger: /tmp/zh_shadow_ledger.jsonl   Status: /tmp/zh_shadow_status.json
Stdlib only.  Run detached (like ops/stock-option-watch.py).
"""
from __future__ import annotations

import json, os, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

API   = os.getenv("ITB_API", "http://127.0.0.1:3032")
UID   = os.getenv("ITB_WATCH_UID", "AB10001")
TOKEN = os.getenv("ITB_SERVICE_TOKEN", "devtoken")
EVERY = float(os.getenv("ZH_SHADOW_EVERY", "30"))
IST   = timezone(timedelta(hours=5, minutes=30))
LEDGER = "/tmp/zh_shadow_ledger.jsonl"
STATUS = "/tmp/zh_shadow_status.json"

# ── strategy params (mirror the spec; tune there) ──────────────────────────
INDICES        = {"BANKNIFTY": 2, "SENSEX": 1, "NIFTY": 1}   # name -> expiry weekday (0=Mon)
POWER_WINDOWS  = [(("09:20", "10:30")), (("13:30", "15:00"))]
HARD_CUTOFF    = "15:15"
OTM_PCT        = 0.008
MOM_MIN        = 0.0015          # 0.15% thrust over the lookback
MOM_LOOKBACK_S = 15 * 60         # 15 min
PREM_BAND      = (8.0, 30.0)
TARGET_MULT    = 2.0
TRAIL_BUF      = 0.27
TRAIL_FLOOR    = 2.0
TIMESTOP_S     = 12 * 60
TIMESTOP_MULT  = 1.3
PREM_FLOOR     = 0.55
MAX_ATTEMPTS   = 3

_first_chain_dumped = False


def _now(): return datetime.now(IST)
def _hm(t): return t.strftime("%H:%M")
def _within(win):
    h = _hm(_now()); return win[0] <= h <= win[1]
def _in_power_hour(): return any(_within(w) for w in POWER_WINDOWS)
def _is_expiry_today(name): return _now().weekday() == INDICES.get(name)


def _get(path):
    req = urllib.request.Request(API + path,
        headers={"X-Samco-UID": UID, "X-Service-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.load(r)


def _ledger(rec):
    rec = {"ts": _now().strftime("%Y-%m-%d %H:%M:%S"), **rec}
    try:
        with open(LEDGER, "a") as f: f.write(json.dumps(rec, default=str) + "\n")
    except Exception: pass
    print(json.dumps(rec, default=str), flush=True)


def _index_spot_expiry(name):
    """From /api/signals: an index candidate's underlyingLtp + expiryISO."""
    try:
        d = _get(f"/api/signals")
        for s in d.get("signals", []):
            if (s.get("symbol") == name and s.get("sector") == "INDEX"
                    and s.get("underlyingLtp") and s.get("expiryISO")):
                return float(s["underlyingLtp"]), s["expiryISO"]
    except Exception as e:
        _ledger({"event": "signals_read_err", "index": name, "err": str(e)[:120]})
    return None, None


def _parse_chain(chain, spot, call):
    """Defensive parse → [(strike, premium)]. Samco field names vary; try the
    known variants and DUMP the raw shape once so we finalize the mapping."""
    global _first_chain_dumped
    res = chain.get("chain") if isinstance(chain, dict) else chain
    rows = None
    if isinstance(res, dict):
        for k in ("opChn", "chain", "strikes", "data", "oc"):
            if isinstance(res.get(k), list): rows = res[k]; break
        if rows is None:
            for v in res.values():
                if isinstance(v, list) and v and isinstance(v[0], dict): rows = v; break
    elif isinstance(res, list):
        rows = res
    if not _first_chain_dumped:
        _first_chain_dumped = True
        _ledger({"event": "chain_shape",
                 "res_keys": list(res.keys()) if isinstance(res, dict) else "list",
                 "row0": (rows[0] if rows else None)})
    out = []
    for r in (rows or []):
        strike = r.get("strPr") or r.get("strike") or r.get("stPr") or r.get("sp")
        if call:
            prem = r.get("ceLtp") or r.get("ce_ltp") or (r.get("ce") or {}).get("ltp") or r.get("cLtp")
        else:
            prem = r.get("peLtp") or r.get("pe_ltp") or (r.get("pe") or {}).get("ltp") or r.get("pLtp")
        try:
            if strike and prem: out.append((float(strike), float(prem)))
        except (TypeError, ValueError):
            continue
    return out


def _pick_otm(chain_rows, spot, call):
    target = spot * (1 + OTM_PCT) if call else spot * (1 - OTM_PCT)
    cands = [(k, p) for k, p in chain_rows
             if (k > spot if call else k < spot) and PREM_BAND[0] <= p <= PREM_BAND[1]]
    if not cands: return None
    return min(cands, key=lambda kp: abs(kp[0] - target))


def main():
    spot_hist = {n: [] for n in INDICES}     # (epoch, spot)
    open_pos = {}                             # index -> shadow position dict
    attempts = {}                             # index -> count today
    day = _now().strftime("%Y-%m-%d")
    print(f"zh-shadow started · uid={UID} · every {EVERY:.0f}s", flush=True)
    while True:
        now = _now(); nows = now.timestamp()
        if now.strftime("%Y-%m-%d") != day:
            day = now.strftime("%Y-%m-%d"); attempts = {}; open_pos = {}
        active = []
        for name in INDICES:
            if not _is_expiry_today(name): continue
            active.append(name)
            spot, expiry = _index_spot_expiry(name)
            if not spot: continue
            hist = spot_hist[name]; hist.append((nows, spot))
            while hist and nows - hist[0][0] > MOM_LOOKBACK_S + 120: hist.pop(0)

            # ── manage an open shadow position ──
            if name in open_pos:
                pos = open_pos[name]
                rows = _parse_chain(_get(f"/api/option-chain?symbol={name}&expiry={urllib.parse.quote(expiry)}"),
                                    spot, pos["call"])
                prem = next((p for k, p in rows if k == pos["strike"]), None)
                if prem:
                    pos["peak"] = max(pos["peak"], prem)
                    mult, peakm = prem / pos["prem0"], pos["peak"] / pos["prem0"]
                    held = nows - pos["t0"]
                    exit_reason = None
                    if _hm(now) >= HARD_CUTOFF: exit_reason = "CUTOFF"
                    elif (pos["call"] and spot < pos["lvl"] * (1 - 0.0015)) or \
                         (not pos["call"] and spot > pos["lvl"] * (1 + 0.0015)): exit_reason = "LEVEL_STOP"
                    elif mult <= PREM_FLOOR: exit_reason = "PREM_FLOOR"
                    elif held >= TIMESTOP_S and peakm < TIMESTOP_MULT: exit_reason = "TIME_STOP"
                    elif peakm >= TARGET_MULT and prem <= max(pos["peak"] * (1 - TRAIL_BUF), pos["prem0"] * TRAIL_FLOOR):
                        exit_reason = "TRAIL"
                    if exit_reason:
                        realized = (0.5 * TARGET_MULT + 0.5 * mult) if exit_reason == "TRAIL" else mult
                        _ledger({"event": "shadow_exit", "index": name, "strike": pos["strike"],
                                 "side": "CE" if pos["call"] else "PE", "reason": exit_reason,
                                 "entry_prem": pos["prem0"], "exit_prem": prem,
                                 "multiple": round(realized, 2), "held_min": round(held / 60, 1)})
                        del open_pos[name]
                continue

            # ── look for a new shadow entry ──
            if not _in_power_hour() or _hm(now) >= HARD_CUTOFF: continue
            if attempts.get(name, 0) >= MAX_ATTEMPTS: continue
            old = next((s for ts, s in hist if nows - ts >= MOM_LOOKBACK_S), None)
            if not old: continue
            mom = spot / old - 1
            if abs(mom) < MOM_MIN: continue
            call = mom > 0
            rows = _parse_chain(_get(f"/api/option-chain?symbol={name}&expiry={urllib.parse.quote(expiry)}"),
                                spot, call)
            pick = _pick_otm(rows, spot, call)
            if not pick: continue
            strike, prem0 = pick
            open_pos[name] = {"strike": strike, "prem0": prem0, "peak": prem0,
                              "call": call, "lvl": spot, "t0": nows}
            attempts[name] = attempts.get(name, 0) + 1
            _ledger({"event": "shadow_entry", "index": name, "strike": strike,
                     "side": "CE" if call else "PE", "spot": spot, "mom_pct": round(mom * 100, 2),
                     "entry_prem": prem0, "attempt": attempts[name]})

        try:
            with open(STATUS, "w") as f:
                json.dump({"updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                           "expiry_indices_today": active, "in_power_hour": _in_power_hour(),
                           "open_shadows": {k: v["strike"] for k, v in open_pos.items()},
                           "attempts": attempts}, f)
        except Exception: pass
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
