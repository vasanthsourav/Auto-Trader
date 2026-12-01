#!/usr/bin/env python3
"""Mission Control — one screen for the whole SAMCO paper-trading stack.

Aggregates everything that was scattered across 3 dashboards + logs + DB
queries into a single live page, with CONTROLS that write straight to the DB
the backend reads (no restart needed):

  • Service health + arya feed (from the supervisor's status feed)
  • Regime, corpus, today/all-time win-rate vs the 90% goal
  • Open option positions + open credit spreads + live P&L
  • "Why no trades" — the top entry-gate blocks right now
  • Pending analyst auto-tuning proposals  → Approve / Reject buttons
  • Strategies                              → Activate / Pause toggles

  python scripts/mission_control.py --serve     # live page on :9097
"""
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.parse
from collections import Counter
from datetime import datetime, timezone

import sys
import pymysql

# reuse the analyst + api-hits collectors so this is the single pane
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import analyst_dashboard as _ad
except Exception:
    _ad = None
try:
    import api_hits as _ah
except Exception:
    _ah = None

DB = dict(host="127.0.0.1", port=3306, user="root", password="root", database="india_trade_brain")
APP_URL = "http://localhost:3000/"
SUP_STATUS = "/tmp/supervisor_status.json"
PT_LOG = "/private/tmp/ptapi.log"
GOAL = 90.0
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _conn():
    return pymysql.connect(**DB, cursorclass=pymysql.cursors.DictCursor)


def _log_tail(n=4000) -> list[str]:
    try:
        with open(PT_LOG, errors="replace") as f:
            return [ _ANSI.sub("", l) for l in f.readlines()[-n:] ]
    except Exception:
        return []


def collect() -> dict:
    out: dict = {"now": datetime.now(timezone.utc).astimezone().strftime("%H:%M:%S")}
    # services + feed
    try:
        out["sup"] = json.load(open(SUP_STATUS))
    except Exception:
        out["sup"] = {"services": {}, "feed": {}}
    # regime + gate blocks from the log
    lines = _log_tail()
    regime = "—"
    for l in reversed(lines):
        m = re.search(r"regime=([A-Z_]+)", l)
        if "regime_classified" in l and m:
            regime = m.group(1); break
    out["regime"] = regime
    blocks = Counter()
    for l in lines[-1500:]:
        if "auto_fire_rejected" in l:
            r = re.search(r"reason=(.*?)(?:$| uid=)", l)
            if r:
                key = r.group(1).strip()[:60]
                blocks[key] += 1
    out["blocks"] = blocks.most_common(4)
    # DB
    c = _conn(); cur = c.cursor()
    cur.execute("SELECT * FROM corpus_accounts WHERE user_id=1"); out["corpus"] = cur.fetchone() or {}
    for label, where in (("today", "AND DATE(exit_time)=CURDATE()"), ("all", "")):
        cur.execute(f"SELECT COUNT(*) n, SUM(pnl>0) w, COALESCE(SUM(pnl),0) p FROM paper_trades WHERE strategy_id=2 {where}")
        out[f"trades_{label}"] = cur.fetchone()
    cur.execute("SELECT symbol,side,qty,entry_price,ltp,unrealised,exchange FROM paper_positions WHERE qty>0 ORDER BY updated_at DESC LIMIT 12")
    out["positions"] = cur.fetchall()
    try:
        cur.execute("SELECT underlying,type,credit,max_loss,unrealised,status FROM spread_positions WHERE status='OPEN' ORDER BY entry_time DESC LIMIT 8")
        out["spreads"] = cur.fetchall()
    except Exception:
        out["spreads"] = []
    try:
        cur.execute("SELECT id,param,current_value,proposed_value,rationale FROM analyst_proposals WHERE status='pending' ORDER BY created_at DESC")
        out["proposals"] = cur.fetchall()
    except Exception:
        out["proposals"] = []
    cur.execute("SELECT id,name,type,status FROM strategies WHERE user_id=1 ORDER BY id")
    out["strategies"] = cur.fetchall()
    # shadow / counterfactual learning — taken vs skipped win-rate (the gates' value)
    try:
        cur.execute("SELECT taken, win FROM shadow_trades WHERE status='closed' AND win IS NOT NULL "
                    "AND day >= CURDATE() - INTERVAL 30 DAY")
        sr = cur.fetchall()
        tk = [r for r in sr if r["taken"]]; sk = [r for r in sr if not r["taken"]]
        twr = round(sum(r["win"] for r in tk) / len(tk) * 100, 1) if tk else 0.0
        swr = round(sum(r["win"] for r in sk) / len(sk) * 100, 1) if sk else 0.0
        out["shadow"] = {"total": len(sr), "taken_wr": twr, "taken_n": len(tk),
                         "skip_wr": swr, "skip_n": len(sk), "gate_value": round(twr - swr, 1)}
    except Exception:
        out["shadow"] = {}
    # analyst's latest daily learning journal
    try:
        cur.execute("SELECT day, trades, wins, pnl, skipped, narrative "
                    "FROM analyst_digests ORDER BY day DESC LIMIT 1")
        out["digest"] = cur.fetchone()
    except Exception:
        out["digest"] = None
    c.close()
    # absorbed sections (analyst scorecard + external API hits)
    try:
        out["analyst"] = _ad.collect(2) if _ad else {}
    except Exception:
        out["analyst"] = {}
    try:
        import datetime as _dt
        out["hits"] = _ah.collect(_ah.DEFAULT_LOG, _dt.datetime.now(_ah.IST).date()) if _ah else {}
    except Exception:
        out["hits"] = {}
    return out


def _pill(up):
    return ('<span class="pill up">●</span>' if up else '<span class="pill dn">●</span>')


def to_html(d: dict, refresh: int = 10) -> str:
    cp = d.get("corpus") or {}
    cur_corp = float(cp.get("current_corpus") or 0)
    td = d.get("trades_today") or {}; al = d.get("trades_all") or {}
    twr = (int(td.get("w") or 0)/int(td["n"])*100) if td.get("n") else 0
    awr = (int(al.get("w") or 0)/int(al["n"])*100) if al.get("n") else 0
    goalpct = min(100, awr/GOAL*100)
    svc = (d.get("sup") or {}).get("services", {})
    feed = (d.get("sup") or {}).get("feed", {})
    svc_html = "".join(f'{_pill(v.get("up"))}<span class=sv>{n}</span>' for n,v in svc.items()) or "—"
    feed_html = (f'<span class="pill {"dn" if feed.get("stale") else "up"}">●</span> feed '
                 f'{"STALE → samco3" if feed.get("stale") else "live"}')
    def _dir(p):
        s = (p["symbol"] or "").upper(); side = p["side"]
        if (p.get("exchange") or "").upper() == "MCX" or not s.endswith(("CE", "PE")):
            d_ = "LONG" if side == "BUY" else "SHORT"  # futures: long/short, no CE/PE
            return f"{side} · <b style='color:{'#3aa675' if side=='BUY' else '#e5604d'}'>{d_}</b>"
        return f"{side} <b>{'CE' if s.endswith('CE') else 'PE'}</b>"
    pos = "".join(
        f"<tr><td>{p['symbol']}</td><td>{_dir(p)}</td><td class=n>{p['qty']}</td>"
        f"<td class=n>{p['entry_price']}</td><td class=n>{p['ltp']}</td>"
        f"<td class=n style='color:{'#3aa675' if float(p['unrealised'] or 0)>=0 else '#e5604d'}'>{float(p['unrealised'] or 0):,.0f}</td></tr>"
        for p in d.get("positions", [])) or "<tr><td colspan=6 class=mut>no open positions</td></tr>"
    spreads = "".join(
        f"<tr><td>{s['underlying']}</td><td>{s['type']}</td><td class=n>{s['credit']}</td>"
        f"<td class=n>{float(s['max_loss']):,.0f}</td>"
        f"<td class=n style='color:{'#3aa675' if float(s['unrealised'] or 0)>=0 else '#e5604d'}'>{float(s['unrealised'] or 0):,.0f}</td></tr>"
        for s in d.get("spreads", [])) or "<tr><td colspan=5 class=mut>no open spreads (sleeve opt-in)</td></tr>"
    props = "".join(
        f"<div class=prop><div><b>{p['param']}</b> {p['current_value']} → <b>{p['proposed_value']}</b>"
        f"<div class=mut>{p['rationale']}</div></div>"
        f"<form method=post action=/approve style=display:inline><input type=hidden name=id value={p['id']}>"
        f"<button class=ok>Approve</button></form>"
        f"<form method=post action=/reject style=display:inline><input type=hidden name=id value={p['id']}>"
        f"<button class=no>Reject</button></form></div>"
        for p in d.get("proposals", [])) or "<div class=mut>no pending proposals</div>"
    strats = "".join(
        f"<div class=strat><span>{s['name']} <span class=mut>({s['type']})</span></span>"
        f"<form method=post action=/strategy style=display:inline>"
        f"<input type=hidden name=id value={s['id']}>"
        f"<input type=hidden name=status value={'paused' if s['status']=='active' else 'active'}>"
        f"<button class={'on' if s['status']=='active' else 'off'}>{s['status']}</button></form></div>"
        for s in d.get("strategies", []))
    blocks = "".join(f"<li>{n}× — {r}</li>" for r,n in d.get("blocks", [])) or "<li class=mut>no recent blocks</li>"
    # absorbed: analyst scorecard + API hits
    an = d.get("analyst") or {}
    best = an.get("best") or {}; worst = an.get("worst") or {}
    favour = "".join(f"<li>✓ {x['pattern']}</li>" for x in (an.get("favour") or [])[:3]) or "<li class=mut>—</li>"
    avoid = "".join(f"<li>✗ {x['pattern']} <span class=mut>₹{x['pnl']:,.0f}</span></li>" for x in (an.get("avoid") or [])[:3]) or "<li class=mut>—</li>"
    dg = d.get("digest")
    if dg and dg.get("narrative"):
        import html as _html
        _body = _html.escape(dg["narrative"]).replace("\n", "<br>")
        journal = (f'<div class="card full" style="border-color:#3a4a6b"><h2>📓 Analyst learning journal — {dg["day"]}</h2>'
                   f'<div class=mut style="margin-bottom:8px">{dg.get("trades",0)} trades · {dg.get("wins",0)}W · '
                   f'₹{float(dg.get("pnl") or 0):,.0f} · {dg.get("skipped",0)} setups refused · '
                   f'<a href="http://localhost:9098/" target=_blank style="color:#6ad">full analyst ↗</a></div>'
                   f'<div style="line-height:1.7">{_body}</div></div>')
    else:
        journal = ('<div class="card full"><h2>📓 Analyst learning journal</h2>'
                   '<div class=mut>Generated daily after the 15:35 review.</div></div>')
    sh = d.get("shadow") or {}
    gv = sh.get("gate_value")
    gv_col = "#5c6" if (gv or 0) > 0 else "#e66" if (gv or 0) < 0 else "#888"
    hits = d.get("hits") or {}
    reqs = hits.get("reqs_by_api") or {}
    tot_hits = sum(reqs.values()) if reqs else 0
    svc_items = reqs.most_common(6) if hasattr(reqs, "most_common") else sorted(reqs.items(), key=lambda x: -x[1])[:6]
    by_svc = "".join(f"<tr><td>{k}</td><td class=n>{v}</td></tr>" for k, v in svc_items) or "<tr><td colspan=2 class=mut>no calls yet</td></tr>"
    return f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content={refresh}>
<title>SAMCO Mission Control</title>
<style>
 body{{font:13px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;background:#0d0f14;color:#e6e6e6;margin:0;padding:22px}}
 .wrap{{max-width:1100px;margin:0 auto}} h1{{font-size:18px;margin:0}} .sub{{color:#8a93a6;margin:2px 0 16px}}
 .grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}} .full{{grid-column:1/3}}
 .card{{background:#161a22;border:1px solid #252b37;border-radius:12px;padding:14px}}
 h2{{font-size:11px;text-transform:uppercase;color:#8a93a6;margin:0 0 10px;letter-spacing:.05em}}
 .pill{{font-size:11px;margin-right:3px}} .up{{color:#3aa675}} .dn{{color:#e5604d}}
 .sv{{margin-right:12px;color:#cbd3e1}}
 .kpis{{display:flex;gap:12px;flex-wrap:wrap}} .kpi{{flex:1;min-width:90px}} .kpi .v{{font-size:20px;font-weight:700}} .kpi .l{{color:#8a93a6;font-size:10px;text-transform:uppercase}}
 .bar{{height:10px;background:#222834;border-radius:5px;overflow:hidden;margin-top:6px}} .bar>i{{display:block;height:100%;background:linear-gradient(90deg,#e5604d,#e8a13f,#3aa675);width:{goalpct:.0f}%}}
 table{{width:100%;border-collapse:collapse}} td,th{{padding:5px 7px;border-bottom:1px solid #20262f;text-align:left}} th{{color:#8a93a6;font-size:10px;text-transform:uppercase}} .n{{text-align:right;font-variant-numeric:tabular-nums}} .mut{{color:#6b7585}}
 .prop{{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid #20262f}}
 .strat{{display:flex;justify-content:space-between;align-items:center;padding:5px 0}}
 button{{border:0;border-radius:6px;padding:5px 11px;font-weight:600;cursor:pointer;font-size:12px}}
 .ok{{background:#1f6f4a;color:#fff}} .no{{background:#5a2230;color:#fff;margin-left:5px}} .on{{background:#1f6f4a;color:#fff}} .off{{background:#444b58;color:#cbd3e1}}
 ul{{margin:4px 0;padding-left:18px}} li{{margin:3px 0}}
 .regime{{font-weight:700;color:#6ad}}
</style>
<div class=wrap>
 <h1>🛰 SAMCO Mission Control</h1>
 <p class=sub>updated {d['now']} · goal {GOAL:.0f}% win · regime <span class=regime>{d['regime']}</span> · <a href="{APP_URL}" target=_blank style="color:#6ad">open trading app ↗</a></p>

 <div class="card full" style="margin-bottom:14px">
   <h2>Services &amp; feed</h2>{svc_html} &nbsp; | &nbsp; {feed_html}
 </div>

 <div class="card full" style="margin-bottom:14px">
   <h2>Performance vs goal</h2>
   <div class=kpis>
     <div class=kpi><div class=v>₹{cur_corp:,.0f}</div><div class=l>Corpus</div></div>
     <div class=kpi><div class=v>{int(td.get('n') or 0)}</div><div class=l>Trades today</div></div>
     <div class=kpi><div class=v>{twr:.0f}%</div><div class=l>Win today</div></div>
     <div class=kpi><div class=v>{awr:.0f}%</div><div class=l>Win all-time</div></div>
     <div class=kpi><div class=v style="color:{'#3aa675' if float(td.get('p') or 0)>=0 else '#e5604d'}">₹{float(td.get('p') or 0):,.0f}</div><div class=l>P&amp;L today</div></div>
     <div class=kpi><div class=v>{int(cp.get('consecutive_losses') or 0)}/6</div><div class=l>Loss streak</div></div>
   </div>
   <div class=bar><i></i></div>
   <div class=mut style="margin-top:4px">all-time win {awr:.1f}% → goal {GOAL:.0f}%</div>
 </div>

 <div class=grid>
   <div class=card><h2>Open positions</h2><table><tr><th>Symbol</th><th>Side</th><th class=n>Qty</th><th class=n>Entry</th><th class=n>LTP</th><th class=n>Unrl</th></tr>{pos}</table></div>
   <div class=card><h2>Open credit spreads</h2><table><tr><th>Idx</th><th>Type</th><th class=n>Credit</th><th class=n>MaxLoss</th><th class=n>Unrl</th></tr>{spreads}</table></div>
   <div class=card><h2>Why no/which trades — recent gate blocks</h2><ul>{blocks}</ul></div>
   <div class=card><h2>Strategies (click to toggle)</h2>{strats}</div>
   <div class=card><h2>Analyst — what works / avoid</h2>
     <div class=mut style="margin-bottom:6px">🏆 {best.get('symbol','—')} +₹{float(best.get('pnl',0) or 0):,.0f} &nbsp; 💥 {worst.get('symbol','—')} ₹{float(worst.get('pnl',0) or 0):,.0f} &nbsp;·&nbsp; <a href="http://localhost:9098/" target=_blank style="color:#6ad">full analyst ↗</a></div>
     <ul>{favour}{avoid}</ul></div>
   <div class=card><h2>Shadow learning — gates' value (30d)</h2>
     <div class=mut style="margin-bottom:6px">Counterfactual: did the trades the gates <b>picked</b> beat the ones they <b>refused</b>?</div>
     <div class=kpi><div class=v style="color:{gv_col}">{('+' if (gv or 0)>0 else '')}{gv if gv is not None else '—'}</div><div class=l>gate value (taken − skipped win%)</div></div>
     <table>
       <tr><td>taken</td><td class=n>{sh.get('taken_wr','—')}% win · n={sh.get('taken_n',0)}</td></tr>
       <tr><td>skipped (would-be)</td><td class=n>{sh.get('skip_wr','—')}% win · n={sh.get('skip_n',0)}</td></tr>
       <tr><td>resolved candidates</td><td class=n>{sh.get('total',0)}</td></tr>
     </table></div>
   <div class=card><h2>External API hits today</h2>
     <div class=kpi style="margin-bottom:6px"><div class=v>{tot_hits:,}</div><div class=l>total external calls · <a href="http://localhost:9099/" target=_blank style="color:#6ad">detail ↗</a></div></div>
     <table>{by_svc}</table></div>
   {journal}
   <div class="card full"><h2>Analyst auto-tuning proposals (approve to apply live)</h2>{props}</div>
 </div>
</div>"""


def _do_post(path: str, body: bytes):
    qs = urllib.parse.parse_qs(body.decode())
    c = _conn(); cur = c.cursor()
    try:
        if path == "/approve":
            pid = int(qs["id"][0])
            cur.execute("SELECT param,proposed_value FROM analyst_proposals WHERE id=%s", (pid,))
            p = cur.fetchone()
            if p:
                now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                cur.execute("""INSERT INTO system_tuning (param,value,source,updated_at)
                               VALUES (%s,%s,'mission-control',%s)
                               ON DUPLICATE KEY UPDATE value=VALUES(value),updated_at=VALUES(updated_at)""",
                            (p["param"], str(p["proposed_value"]), now))
                cur.execute("UPDATE analyst_proposals SET status='approved' WHERE id=%s", (pid,))
        elif path == "/reject":
            cur.execute("UPDATE analyst_proposals SET status='rejected' WHERE id=%s", (int(qs["id"][0]),))
        elif path == "/strategy":
            st = qs["status"][0]
            if st in ("active", "paused"):
                cur.execute("UPDATE strategies SET status=%s WHERE id=%s", (st, int(qs["id"][0])))
        c.commit()
    finally:
        c.close()


def serve(port: int):
    import http.server, socketserver, traceback
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/", "/index.html"):
                self.send_response(404); self.end_headers(); return
            try:
                html = to_html(collect()).encode()
            except Exception:
                html = (f"<!doctype html><meta http-equiv=refresh content=10>"
                        f"<body style='font:14px sans-serif;background:#0f1115;color:#e6e6e6;padding:30px'>"
                        f"<h2>Mission Control — refreshing…</h2><pre>{traceback.format_exc()[-800:]}</pre>").encode()
            try:
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html))); self.end_headers()
                self.wfile.write(html)
            except (BrokenPipeError, ConnectionResetError):
                pass
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            try:
                _do_post(self.path, self.rfile.read(n))
            except Exception as e:
                print("post error", e)
            self.send_response(303); self.send_header("Location", "/"); self.end_headers()
        def log_message(self, *a): pass
    # Threaded + reusable address: the auto-refresh and the supervisor health
    # check hit concurrently; single-threaded blocking on a slow collect() caused
    # health-check timeouts → restart → port-bind race → crash-loop (718 restarts).
    class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True
    print(f"Mission Control live at http://localhost:{port}/")
    Srv(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", nargs="?", type=int, const=9097)
    a = ap.parse_args()
    if a.serve:
        serve(a.serve)
    else:
        import pprint; pprint.pprint(collect())
