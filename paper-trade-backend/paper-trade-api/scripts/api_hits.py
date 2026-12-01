#!/usr/bin/env python3
"""External-API-hits dashboard for the paper-trade backend.

Every outbound call the backend makes to a third-party API (Samco GraphQL,
yahoo-finance, the LLM gateway, news, recows, …) is logged as an
``external_call.request`` line. This tool aggregates those into the numbers
management asks for: how many external API hits per minute, and how many in
a single day, broken down by service.

Note: quote / option-chain traffic that now resolves from arya (our in-memory
replica) does NOT appear here — that's the point. This counts only calls that
actually left the box.

Usage:
  api_hits.py                      # today's brief summary (IST)
  api_hits.py --date 2026-06-22    # a specific day
  api_hits.py --watch              # live per-minute dashboard (refreshes 5s)
  api_hits.py --html report.html   # export a management-ready HTML report
  api_hits.py --log /path/to.log   # point at a different log file
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_LOG = "/private/tmp/ptapi.log"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# 2026-06-22T03:41:00.216785Z ... external_call.request ... api=samco3.search
_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)Z")
_REQ = "external_call.request"
_RESP = "external_call.response"
_API = re.compile(r"api=(\S+)")
_OK = re.compile(r"\bok=(True|False)\b")
_LAT = re.compile(r"latency_ms=([\d.]+)")


def _parse(log_path: str):
    """Yield (ist_dt, kind, api, ok, latency) for every external_call line."""
    with open(log_path, "r", errors="replace") as f:
        for raw in f:
            if "external_call" not in raw:
                continue
            line = _ANSI.sub("", raw)
            m = _TS.match(line)
            if not m:
                continue
            ts = m.group(1)
            try:
                dt = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(IST)
            except ValueError:
                continue
            am = _API.search(line)
            if not am:
                continue
            api = am.group(1)
            if _REQ in line:
                yield dt, "req", api, None, None
            elif _RESP in line:
                okm = _OK.search(line); latm = _LAT.search(line)
                ok = (okm.group(1) == "True") if okm else None
                lat = float(latm.group(1)) if latm else None
                yield dt, "resp", api, ok, lat


def collect(log_path: str, day: datetime.date):
    reqs_by_api = Counter()
    per_minute = Counter()        # "HH:MM" -> hits
    per_hour = Counter()          # "HH" -> hits
    resp_ok = Counter(); resp_fail = Counter()
    latencies = defaultdict(list)
    first = last = None
    for dt, kind, api, ok, lat in _parse(log_path):
        if dt.date() != day:
            continue
        if kind == "req":
            reqs_by_api[api] += 1
            per_minute[dt.strftime("%H:%M")] += 1
            per_hour[dt.strftime("%H")] += 1
            first = dt if first is None else min(first, dt)
            last = dt if last is None else max(last, dt)
        else:
            if ok is True: resp_ok[api] += 1
            elif ok is False: resp_fail[api] += 1
            if lat is not None: latencies[api].append(lat)
    return dict(reqs_by_api=reqs_by_api, per_minute=per_minute, per_hour=per_hour,
               resp_ok=resp_ok, resp_fail=resp_fail, latencies=latencies,
               first=first, last=last)


def _bar(n, mx, width=24):
    if mx <= 0:
        return ""
    return "█" * max(0, round(n / mx * width))


def summary_text(day, d) -> str:
    total = sum(d["reqs_by_api"].values())
    out = []
    out.append(f"  SAMCO Paper-Trade — External API Hits")
    out.append(f"  {day.strftime('%a %d %b %Y')} (IST)")
    out.append("  " + "═" * 56)
    if total == 0:
        out.append("  No external API hits recorded for this day.")
        return "\n".join(out)
    fails = sum(d["resp_fail"].values()); oks = sum(d["resp_ok"].values())
    resp_total = fails + oks
    succ = (oks / resp_total * 100) if resp_total else 0.0
    span = ""
    if d["first"] and d["last"]:
        mins = max(1, int((d["last"] - d["first"]).total_seconds() // 60) + 1)
        active = len(d["per_minute"])
        avg = total / mins
        peak_min, peak_n = d["per_minute"].most_common(1)[0]
        span = (f"  Window:        {d['first'].strftime('%H:%M')} → {d['last'].strftime('%H:%M')} IST"
                f"  ({mins} min span, {active} active)")
    out.append(f"  TOTAL HITS TODAY:   {total:,}")
    if span:
        out.append(span)
        out.append(f"  Rate:          avg {avg:.1f}/min   ·   peak {peak_n}/min @ {peak_min} IST")
    out.append(f"  Success:       {succ:.1f}%   ({fails} failed of {resp_total} responses)")
    all_lat = [x for v in d["latencies"].values() for x in v]
    if all_lat:
        all_lat.sort()
        p50 = all_lat[len(all_lat)//2]; p95 = all_lat[min(len(all_lat)-1, int(len(all_lat)*0.95))]
        out.append(f"  Latency:       p50 {p50:.0f}ms · p95 {p95:.0f}ms")
    out.append("")
    out.append("  BY SERVICE")
    mx = d["reqs_by_api"].most_common(1)[0][1]
    for api, n in d["reqs_by_api"].most_common():
        out.append(f"    {api:<18} {n:>6,}  ({n/total*100:4.1f}%)  {_bar(n, mx)}")
    out.append("")
    out.append("  BY HOUR (IST)")
    hmx = max(d["per_hour"].values())
    for h in sorted(d["per_hour"]):
        n = d["per_hour"][h]
        out.append(f"    {h}:00  {n:>6,}  {_bar(n, hmx, 30)}")
    return "\n".join(out)


def watch(log_path: str):
    try:
        while True:
            day = datetime.now(IST).date()
            d = collect(log_path, day)
            os.system("clear")
            total = sum(d["reqs_by_api"].values())
            now = datetime.now(IST)
            print(f"  LIVE — External API hits   {now.strftime('%H:%M:%S')} IST   (Ctrl-C to exit)")
            print("  " + "═" * 56)
            print(f"  Today so far: {total:,} hits")
            # last 15 minutes per-minute bars
            print("\n  Last 15 minutes (hits/min):")
            mx = max(d["per_minute"].values()) if d["per_minute"] else 1
            for i in range(14, -1, -1):
                t = (now - timedelta(minutes=i)).strftime("%H:%M")
                n = d["per_minute"].get(t, 0)
                marker = " ←now" if i == 0 else ""
                print(f"    {t}  {n:>4}  {_bar(n, mx, 30)}{marker}")
            print("\n  By service (today):")
            for api, n in d["reqs_by_api"].most_common(8):
                print(f"    {api:<18} {n:>6,}")
            time.sleep(5)
    except KeyboardInterrupt:
        print("\n  bye")


def to_html(day, d, refresh_secs: int = 0) -> str:
    refresh = f"<meta http-equiv=refresh content={refresh_secs}>" if refresh_secs else ""
    total = sum(d["reqs_by_api"].values())
    fails = sum(d["resp_fail"].values()); oks = sum(d["resp_ok"].values())
    resp_total = fails + oks
    succ = (oks / resp_total * 100) if resp_total else 0.0
    avg = peak_n = peak_min = 0
    if d["first"] and d["last"]:
        mins = max(1, int((d["last"] - d["first"]).total_seconds() // 60) + 1)
        avg = total / mins
        peak_min, peak_n = d["per_minute"].most_common(1)[0]
    rows = "".join(
        f"<tr><td>{api}</td><td class=n>{n:,}</td><td class=n>{n/total*100:.1f}%</td>"
        f"<td><div class=bar style='width:{n/max(1,total)*100:.1f}%'></div></td></tr>"
        for api, n in d["reqs_by_api"].most_common()
    )
    hmx = max(d["per_hour"].values()) if d["per_hour"] else 1
    hours = "".join(
        f"<div class=hbar><span class=hl>{h}:00</span>"
        f"<div class=hb style='width:{d['per_hour'][h]/hmx*100:.0f}%'></div>"
        f"<span class=hn>{d['per_hour'][h]:,}</span></div>"
        for h in sorted(d["per_hour"])
    )
    return f"""<!doctype html><meta charset=utf-8>{refresh}
<title>External API Hits — {day}</title>
<style>
 body{{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:32px}}
 .card{{max-width:760px;margin:0 auto;background:#171a21;border:1px solid #262b36;border-radius:14px;padding:28px}}
 h1{{font-size:20px;margin:0 0 4px}} .sub{{color:#8a93a6;margin:0 0 20px}}
 .kpis{{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:24px}}
 .kpi{{flex:1;min-width:130px;background:#1f2430;border-radius:10px;padding:14px}}
 .kpi .v{{font-size:26px;font-weight:700}} .kpi .l{{color:#8a93a6;font-size:12px;text-transform:uppercase;letter-spacing:.04em}}
 table{{width:100%;border-collapse:collapse;margin-top:6px}} td,th{{padding:7px 8px;text-align:left;border-bottom:1px solid #232834}}
 th{{color:#8a93a6;font-weight:600;font-size:12px;text-transform:uppercase}} .n{{text-align:right;font-variant-numeric:tabular-nums}}
 .bar{{height:10px;background:#4f8cff;border-radius:5px}}
 .hbar{{display:flex;align-items:center;gap:10px;margin:3px 0}} .hl{{width:48px;color:#8a93a6}}
 .hb{{height:14px;background:#3aa675;border-radius:4px;min-width:2px}} .hn{{color:#cbd3e1;font-variant-numeric:tabular-nums}}
 h2{{font-size:13px;text-transform:uppercase;color:#8a93a6;margin:26px 0 8px}}
 .foot{{color:#5c6573;font-size:12px;margin-top:24px}}
</style>
<div class=card>
 <h1>External API Hits — Paper-Trade Backend</h1>
 <p class=sub>{day.strftime('%A, %d %B %Y')} · IST · auto-generated</p>
 <div class=kpis>
   <div class=kpi><div class=v>{total:,}</div><div class=l>Total hits (day)</div></div>
   <div class=kpi><div class=v>{avg:.1f}<span style="font-size:14px">/min</span></div><div class=l>Average rate</div></div>
   <div class=kpi><div class=v>{peak_n}<span style="font-size:14px">/min</span></div><div class=l>Peak @ {peak_min}</div></div>
   <div class=kpi><div class=v>{succ:.1f}%</div><div class=l>Success ({fails} failed)</div></div>
 </div>
 <h2>By service</h2>
 <table><tr><th>Service</th><th class=n>Hits</th><th class=n>Share</th><th></th></tr>{rows}</table>
 <h2>By hour (IST)</h2>{hours}
 <p class=foot>Counts outbound third-party API calls only. Quote / option-chain traffic served from arya (in-memory) is not counted — that load no longer leaves the box.<br>
 Updated {datetime.now(IST).strftime('%H:%M:%S')} IST{(' · auto-refreshes every %ds' % refresh_secs) if refresh_secs else ''}.</p>
</div>"""


def serve(log_path: str, port: int, refresh: int = 15):
    """Live web dashboard — regenerates today's view on every request."""
    import http.server, socketserver, traceback

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/", "/index.html"):
                self.send_response(404); self.end_headers(); return
            day = datetime.now(IST).date()
            try:
                html = to_html(day, collect(log_path, day), refresh_secs=refresh).encode()
            except Exception:
                html = (f"<!doctype html><meta http-equiv=refresh content={refresh}>"
                        f"<body style='font:14px sans-serif'><h2>refreshing…</h2>"
                        f"<pre>{traceback.format_exc()[-800:]}</pre>").encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *a):  # silence per-request stderr noise
            pass

    class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True   # threaded + reusable: no crash-loop on restart
    srv = _Srv(("0.0.0.0", port), H)
    print(f"API-hits dashboard live at  http://localhost:{port}/  (refreshes every {refresh}s, Ctrl-C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  stopped")


def main():
    ap = argparse.ArgumentParser(description="External API hits dashboard")
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--date", help="YYYY-MM-DD (IST); default today")
    ap.add_argument("--watch", action="store_true", help="live per-minute dashboard")
    ap.add_argument("--html", metavar="FILE", help="write an HTML report")
    ap.add_argument("--serve", nargs="?", type=int, const=9099, metavar="PORT",
                    help="serve a live web dashboard (default port 9099)")
    a = ap.parse_args()
    if not os.path.exists(a.log):
        sys.exit(f"log not found: {a.log}")
    if a.serve:
        serve(a.log, a.serve); return
    if a.watch:
        watch(a.log); return
    day = (datetime.strptime(a.date, "%Y-%m-%d").date() if a.date
           else datetime.now(IST).date())
    d = collect(a.log, day)
    if a.html:
        with open(a.html, "w") as f:
            f.write(to_html(day, d))
        print(f"wrote {a.html}  ({sum(d['reqs_by_api'].values()):,} hits, {day})")
    else:
        print(summary_text(day, d))


if __name__ == "__main__":
    main()
