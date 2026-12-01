#!/usr/bin/env python3
"""Analyst dashboard — lifetime trade scorecard + the agent's learned playbook.

Serves a live page (default :9098) showing total trades W/L, the best and worst
trade ever taken, the path toward the 90%-win goal, and the Analyst agent's
accumulated lessons (what to avoid) and edge (what works).

  python scripts/analyst_dashboard.py            # one-shot text summary
  python scripts/analyst_dashboard.py --serve     # live web dashboard :9098
  python scripts/analyst_dashboard.py --html f.html
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict

import pymysql

GOAL_WIN_RATE = 90.0
DB = dict(host="127.0.0.1", port=3306, user="root", password="root",
          database="india_trade_brain")


def _conn():
    return pymysql.connect(**DB, cursorclass=pymysql.cursors.DictCursor)


def collect(strategy_id: int | None = 2) -> dict:
    c = _conn(); cur = c.cursor()
    where = "WHERE strategy_id = %s" if strategy_id is not None else ""
    args = (strategy_id,) if strategy_id is not None else ()
    cur.execute(f"""SELECT COUNT(*) n,
                      SUM(pnl>0) wins, SUM(pnl<0) losses, SUM(pnl=0) flat,
                      COALESCE(SUM(pnl),0) total,
                      COALESCE(SUM(CASE WHEN pnl>0 THEN pnl END),0) gross_win,
                      COALESCE(SUM(CASE WHEN pnl<0 THEN pnl END),0) gross_loss
                    FROM paper_trades {where}""", args)
    s = cur.fetchone()
    n = int(s["n"] or 0); wins = int(s["wins"] or 0); losses = int(s["losses"] or 0)
    win_rate = wins / n * 100 if n else 0.0
    avg_win = (s["gross_win"] / wins) if wins else 0
    avg_loss = (s["gross_loss"] / losses) if losses else 0
    pf = (s["gross_win"] / abs(s["gross_loss"])) if s["gross_loss"] else 0
    # best / worst trade ever
    cur.execute(f"SELECT symbol,pnl,exit_reason,exit_time FROM paper_trades {where} ORDER BY pnl DESC LIMIT 1", args)
    best = cur.fetchone()
    cur.execute(f"SELECT symbol,pnl,exit_reason,exit_time FROM paper_trades {where} ORDER BY pnl ASC LIMIT 1", args)
    worst = cur.fetchone()
    # per-day grades (last 15)
    cur.execute("SELECT day,grade,trades,win_rate,day_pnl FROM analyst_lessons ORDER BY day DESC LIMIT 15")
    days = cur.fetchall()
    # playbook — aggregate lessons across sessions
    cur.execute("SELECT lessons_json FROM analyst_lessons")
    avoid: dict = {}; favour: dict = {}
    for r in cur.fetchall():
        for les in json.loads(r["lessons_json"] or "[]"):
            tgt = favour if les.get("severity") == "favour" else avoid
            a = tgt.setdefault(les["tag"], {"pattern": les["pattern"],
                               "guardrail": les["guardrail"], "pnl": 0.0, "sessions": 0})
            a["pnl"] += les.get("pnl_impact", 0); a["sessions"] += 1
    # latest daily learning journal (what the analyst learned + changed today)
    digest = None
    try:
        cur.execute("SELECT day, trades, wins, pnl, skipped, narrative "
                    "FROM analyst_digests ORDER BY day DESC LIMIT 1")
        digest = cur.fetchone()
    except Exception:
        digest = None
    c.close()
    return dict(n=n, wins=wins, losses=losses, flat=int(s["flat"] or 0),
                win_rate=win_rate, total=float(s["total"]), avg_win=avg_win,
                avg_loss=avg_loss, pf=pf, best=best, worst=worst, days=days,
                avoid=sorted(avoid.values(), key=lambda x: x["pnl"])[:6],
                favour=sorted(favour.values(), key=lambda x: -x["pnl"])[:6],
                digest=digest)


def text(d: dict) -> str:
    o = []
    o.append("  ANALYST DASHBOARD — lifetime scorecard")
    o.append("  " + "═" * 52)
    o.append(f"  TOTAL TRADES: {d['n']:,}    W: {d['wins']:,}   L: {d['losses']:,}")
    o.append(f"  WIN RATE:     {d['win_rate']:.1f}%   (goal {GOAL_WIN_RATE:.0f}%)")
    o.append(f"  net P&L:      ₹{d['total']:,.0f}   profit factor {d['pf']:.2f}")
    o.append(f"  avg win +₹{d['avg_win']:,.0f}  /  avg loss ₹{d['avg_loss']:,.0f}")
    if d["best"]:
        o.append(f"  BEST trade:   {d['best']['symbol']}  +₹{float(d['best']['pnl']):,.0f}")
    if d["worst"]:
        o.append(f"  WORST trade:  {d['worst']['symbol']}  ₹{float(d['worst']['pnl']):,.0f}")
    o.append("\n  ✓ WHAT WORKS:")
    for x in d["favour"]:
        o.append(f"    {x['pattern']}")
    o.append("\n  ✗ WHAT TO AVOID (ranked by ₹ leak):")
    for x in d["avoid"]:
        o.append(f"    {x['pattern']} — ₹{x['pnl']:,.0f} / {x['sessions']} sessions")
    return "\n".join(o)


def to_html(d: dict, refresh: int = 0) -> str:
    rfs = f"<meta http-equiv=refresh content={refresh}>" if refresh else ""
    pct = min(100, d["win_rate"] / GOAL_WIN_RATE * 100)
    best = d["best"]; worst = d["worst"]
    dg = d.get("digest")
    if dg and dg.get("narrative"):
        import html as _html
        body = _html.escape(dg["narrative"]).replace("\n", "<br>")
        journal = (f"<div class=card style='border-color:#3a4a6b'>"
                   f"<h2>📓 Analyst's learning journal — {dg['day']}</h2>"
                   f"<div class=mut style='margin-bottom:8px'>{dg.get('trades',0)} trades · "
                   f"{dg.get('wins',0)}W · ₹{float(dg.get('pnl') or 0):,.0f} · "
                   f"{dg.get('skipped',0)} setups refused</div>"
                   f"<div style='line-height:1.7'>{body}</div></div>")
    else:
        journal = ("<div class=card><h2>📓 Analyst's learning journal</h2>"
                   "<div class=mut>No digest yet — generated daily after the 15:35 review.</div></div>")
    favour = "".join(f"<li><b>✓</b> {x['pattern']}</li>" for x in d["favour"]) or "<li>—</li>"
    avoid = "".join(
        f"<li><b>✗</b> {x['pattern']} <span class=rd>−₹{abs(x['pnl']):,.0f}</span> "
        f"<span class=mut>/{x['sessions']} sessions</span><br><span class=mut>→ {x['guardrail']}</span></li>"
        for x in d["avoid"]) or "<li>—</li>"
    days = "".join(
        f"<tr><td>{r['day']}</td><td><span class=g{r['grade']}>{r['grade']}</span></td>"
        f"<td class=n>{r['trades']}</td><td class=n>{r['win_rate']}%</td>"
        f"<td class=n style='color:{'#3aa675' if float(r['day_pnl'])>=0 else '#e5604d'}'>₹{float(r['day_pnl']):,.0f}</td></tr>"
        for r in d["days"]) or "<tr><td colspan=5>no sessions yet</td></tr>"
    return f"""<!doctype html><meta charset=utf-8>{rfs}
<title>Analyst Dashboard</title>
<style>
 body{{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:30px}}
 .wrap{{max-width:880px;margin:0 auto}} h1{{font-size:20px;margin:0 0 2px}} .sub{{color:#8a93a6;margin:0 0 18px}}
 .kpis{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px}}
 .kpi{{flex:1;min-width:120px;background:#171a21;border:1px solid #262b36;border-radius:12px;padding:14px}}
 .kpi .v{{font-size:24px;font-weight:700}} .kpi .l{{color:#8a93a6;font-size:11px;text-transform:uppercase;letter-spacing:.04em}}
 .w{{color:#3aa675}} .lo{{color:#e5604d}}
 .goal{{background:#171a21;border:1px solid #262b36;border-radius:12px;padding:16px;margin-bottom:18px}}
 .bar{{height:14px;background:#222834;border-radius:7px;overflow:hidden;margin-top:8px}}
 .bar>i{{display:block;height:100%;background:linear-gradient(90deg,#e5604d,#e8a13f,#3aa675);width:{pct:.0f}%}}
 .cols{{display:flex;gap:14px;flex-wrap:wrap}} .col{{flex:1;min-width:330px;background:#171a21;border:1px solid #262b36;border-radius:12px;padding:16px}}
 ul{{margin:6px 0 0;padding-left:18px}} li{{margin:7px 0}} .rd{{color:#e5604d}} .mut{{color:#6b7585;font-size:12px}}
 h2{{font-size:13px;text-transform:uppercase;color:#8a93a6;margin:0 0 4px}}
 table{{width:100%;border-collapse:collapse;margin-top:16px}} td,th{{padding:6px 8px;border-bottom:1px solid #232834;text-align:left}}
 th{{color:#8a93a6;font-size:11px;text-transform:uppercase}} .n{{text-align:right;font-variant-numeric:tabular-nums}}
 .card{{background:#171a21;border:1px solid #262b36;border-radius:12px;padding:16px;margin-top:16px}}
 .gA{{color:#3aa675;font-weight:700}} .gB{{color:#8bc34a;font-weight:700}} .gC{{color:#e8a13f;font-weight:700}} .gD{{color:#e5604d;font-weight:700}}
 .be{{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:18px}}
 .be>div{{flex:1;min-width:200px;background:#171a21;border:1px solid #262b36;border-radius:12px;padding:14px}}
</style>
<div class=wrap>
 <h1>Analyst Dashboard — Agentic Bounce + News</h1>
 <p class=sub>Lifetime scorecard &amp; the agent's learned playbook · auto-updates</p>

 <div class=kpis>
   <div class=kpi><div class=v>{d['n']:,}</div><div class=l>Total trades</div></div>
   <div class=kpi><div class="v w">{d['wins']:,}</div><div class=l>Wins</div></div>
   <div class=kpi><div class="v lo">{d['losses']:,}</div><div class=l>Losses</div></div>
   <div class=kpi><div class=v>{d['win_rate']:.1f}%</div><div class=l>Win rate</div></div>
   <div class=kpi><div class=v style="color:{'#3aa675' if d['total']>=0 else '#e5604d'}">₹{d['total']:,.0f}</div><div class=l>Net P&amp;L · PF {d['pf']:.2f}</div></div>
 </div>

 <div class=goal>
   <h2>🎯 Goal — LLM analyst target: {GOAL_WIN_RATE:.0f}% win rate</h2>
   <div>Currently <b>{d['win_rate']:.1f}%</b> → goal <b>{GOAL_WIN_RATE:.0f}%</b>. The analyst pushes here by learning which setups win and refusing the rest.</div>
   <div class=bar><i></i></div>
 </div>

 <div class=be>
   <div><div class=l style="color:#8a93a6;font-size:11px;text-transform:uppercase">🏆 Best trade ever</div>
     <div class=v style="font-size:20px;font-weight:700;color:#3aa675">+₹{float(best['pnl']):,.0f}</div>
     <div class=mut>{best['symbol']} · {best['exit_reason']}</div></div>
   <div><div class=l style="color:#8a93a6;font-size:11px;text-transform:uppercase">💥 Worst trade ever</div>
     <div class=v style="font-size:20px;font-weight:700;color:#e5604d">₹{float(worst['pnl']):,.0f}</div>
     <div class=mut>{worst['symbol']} · {worst['exit_reason']}</div></div>
 </div>

 <div class=cols>
   <div class=col><h2>✓ What works (take more)</h2><ul>{favour}</ul></div>
   <div class=col><h2>✗ What to avoid</h2><ul>{avoid}</ul></div>
 </div>

 {journal}

 <div class=card><h2>Recent sessions (graded by the analyst)</h2>
   <table><tr><th>Day</th><th>Grade</th><th class=n>Trades</th><th class=n>Win%</th><th class=n>P&amp;L</th></tr>{days}</table>
 </div>
</div>"""


def serve(port: int, refresh: int = 20):
    import http.server, socketserver, traceback
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/", "/index.html"):
                self.send_response(404); self.end_headers(); return
            # Never let a transient DB hiccup in collect() kill the handler —
            # serve a 200 with an error banner instead, so the supervisor's
            # health check still sees a live port (was crash-looping: 916 restarts).
            try:
                html = to_html(collect(), refresh=refresh).encode()
            except Exception:
                html = (f"<!doctype html><meta http-equiv=refresh content={refresh}>"
                        f"<body style='font:14px sans-serif;background:#0f1115;color:#e6e6e6;padding:30px'>"
                        f"<h2>Analyst dashboard — refreshing…</h2><pre>{traceback.format_exc()[-800:]}</pre>").encode()
            try:
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html))); self.end_headers()
                self.wfile.write(html)
            except (BrokenPipeError, ConnectionResetError):
                pass
        def log_message(self, *a): pass
    # ThreadingHTTPServer: the browser auto-refresh + the supervisor health check
    # hit concurrently; a single-threaded server blocks on a slow collect() and
    # the health check times out → supervisor restarts → port-bind race → crash.
    class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True   # avoid "address already in use" on restart
    print(f"Analyst dashboard live at  http://localhost:{port}/  (refresh {refresh}s)")
    Srv(("0.0.0.0", port), H).serve_forever()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", nargs="?", type=int, const=9098, metavar="PORT")
    ap.add_argument("--html", metavar="FILE")
    ap.add_argument("--all", action="store_true", help="all strategies, not just agentic")
    a = ap.parse_args()
    sid = None if a.all else 2
    if a.serve:
        serve(a.serve); return
    d = collect(sid)
    if a.html:
        open(a.html, "w").write(to_html(d)); print(f"wrote {a.html}")
    else:
        print(text(d))


if __name__ == "__main__":
    main()
