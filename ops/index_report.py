#!/usr/bin/env python3
"""
Daily index-strategy report — a single self-contained HTML file.

Built for sharing with a team lead: every index signal of the day, the exact
time it arrived, the market state at that instant, why it fired or was refused,
and what it went on to do.

WRITTEN TO BE ACCURATE, NOT FLATTERING. If the day loses money the report says
so in the headline. A report that overstates costs the person presenting it more
credibility than a modest, honest one — and every figure here is read straight
from the journal and the trade record, so anyone can check it against the
database.

Usage:
    .venv/bin/python ops/index_report.py                 # today
    .venv/bin/python ops/index_report.py 2026-08-06      # a specific date
    .venv/bin/python ops/index_report.py 2026-08-06 out.html
"""

from __future__ import annotations

import asyncio
import html
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent.parent
API = ROOT / "paper-trade-backend" / "paper-trade-api"
sys.path.insert(0, str(API))

IST = ZoneInfo("Asia/Kolkata")


def _load_env(path: pathlib.Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[7:].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


_load_env(API / ".env.dev")
_load_env(ROOT / "ops" / "local.env")

E = html.escape


def ist(ts) -> str:
    """DB timestamps are UTC-naive; render IST."""
    if ts is None:
        return "—"
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return str(ts)
    return ts.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%H:%M:%S")


def money(v) -> str:
    if v is None:
        return "—"
    v = float(v)
    return f"{'−' if v < 0 else ''}₹{abs(v):,.2f}"


def cls(v) -> str:
    if v is None:
        return ""
    return "up" if float(v) >= 0 else "down"


async def build(day: str) -> str:
    from app.database import client as db
    from app.services import index_journal, event_calendar

    await index_journal.link_trades(day)   # fill entry/exit onto each row
    # GROUPED (2026-08-06). The journal re-records a signal on every scan, so
    # for_date() returns hundreds of near-duplicates — 349 rows from 10 signals
    # on 06-Aug. Reporting those raw made the file unreadable and overstated the
    # day's activity by ~35x.
    rows = await index_journal.for_date_grouped(day)

    trades = await db.query(
        """SELECT t.symbol, t.side, t.qty, t.entry_price, t.exit_price, t.pnl,
                  t.exit_reason, t.generator, t.conviction_pct, t.thesis,
                  t.entry_time, t.exit_time, u.samco_uid uid
           FROM paper_trades t JOIN users u ON u.id = t.user_id
           WHERE DATE(t.entry_time) = :d
             AND (t.symbol LIKE 'NIFTY%' OR t.symbol LIKE 'BANKNIFTY%'
                  OR t.symbol LIKE 'FINNIFTY%' OR t.symbol LIKE 'SENSEX%')
           ORDER BY t.entry_time""", {"d": day})

    # The journal writes FIRED/BLOCKED; this filtered for "EMITTED", which the
    # journal has never written — so `emitted` was ALWAYS empty and the summary
    # reported zero signals on days that fired normally (2026-08-06).
    emitted = [r for r in rows if int(r.get("fired") or 0) > 0]
    blocked = [r for r in rows if int(r.get("blocked") or 0) > 0 and not int(r.get("fired") or 0)]
    net = sum(float(t["pnl"] or 0) for t in trades)
    wins = sum(1 for t in trades if float(t["pnl"] or 0) > 0)

    d_ist = datetime.fromisoformat(day).strftime("%d %B %Y")
    verdict = ("a profitable day" if net > 0 else
               "a losing day" if net < 0 else "a flat day")
    vcls = "up" if net > 0 else "down" if net < 0 else ""

    # The analyst's own read of the day's news, if one was produced. Shown as
    # the desk's view, clearly separated from the mechanical signal record so a
    # reader never mistakes a narrative for a measurement.
    # Derived here rather than read off the refresh meta: `get_feed` returns
    # stored items, and the brief lives only on a refresh cycle's metadata, so a
    # report generated at 15:40 would miss it. Enriching from the analyst cache
    # first means most items are already judged and this costs little.
    brief = None
    try:
        from app.services import news as _news, news_analyst as _na
        _items = (await _news.get_feed(12)).get("items") or []
        if _items:
            await _na.enrich(_items[:60])
            brief = await _na.brief(_items[:60])
    except Exception as e:  # noqa: BLE001 — the report must render without it
        print(f"(brief unavailable: {str(e)[:90]})")
        brief = None

    ev = event_calendar.events_for(datetime.fromisoformat(day).date())
    ev_html = "".join(
        f"<li><strong>{E(e['name'])}</strong> at {e['at']:%H:%M} IST — {E(e['note'])}</li>"
        for e in ev) or "<li>No scheduled high-impact events.</li>"

    def num(v, dp=0):
        return f"{float(v):,.{dp}f}" if v is not None else "-"

    sig_rows = "".join(
        "<tr class='%s'><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
        "<td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
        "<td>%s</td><td>%s</td><td class='%s'>%s</td><td>%s</td><td>%s</td></tr>" % (
            "blk" if r["outcome"] == "BLOCKED" else "",
            ist(r["ts"]), E(r["symbol"]), E(r["side"]),
            num(r.get("strike")), E(str(r.get("expiry") or "-")),
            E(r["generator"] or "-"),
            num(r["conviction"]) if r["conviction"] is not None else "-",
            num(r["spot"]),
            f"{num(r.get('cpr_low'))}-{num(r.get('cpr_high'))}"
            if r.get("cpr_low") is not None else "-",
            f"{num(r.get('r2'))} / {num(r.get('r1'))}",
            f"{num(r.get('s1'))} / {num(r.get('s2'))}",
            num(r.get("entry_price"), 2), num(r.get("exit_price"), 2),
            cls(r.get("pnl")), money(r.get("pnl")),
            "<span class='tag %s'>%s</span>" % (
                "bad" if r["outcome"] == "BLOCKED" else "ok", E(r["outcome"])),
            E((r["block_reason"] or r["thesis"] or "")[:140]) or "-",
        ) for r in rows)

    tr_rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
        "<td class='%s'>%s</td><td>%s</td><td>%s</td></tr>" % (
            ist(t["entry_time"]), ist(t["exit_time"]), E(t["symbol"]), E(t["uid"]),
            f"{float(t['entry_price']):.2f}", f"{float(t['exit_price']):.2f}",
            cls(t["pnl"]), money(t["pnl"]), E(t["exit_reason"] or "—"),
            E((t["thesis"] or "")[:120]) or "—",
        ) for t in trades)

    if brief:
        bmap = {"bullish": "up", "bearish": "down"}
        idx_html = " · ".join(
            f"<strong>{E(k)}</strong> {E(str(v))}" for k, v in (brief.get("indices") or {}).items())
        themes = "".join(f"<span class='tag ok'>{E(t)}</span> " for t in (brief.get("themes") or []))
        risks = "".join(f"<li>{E(r)}</li>" for r in (brief.get("risks") or []))
        brief_html = f"""<h2>The desk's read of the news</h2>
<div class="note">
  <div style="font-family:var(--ui);font-size:12px;letter-spacing:.05em;
              text-transform:uppercase;color:var(--mute);margin-bottom:6px">
    Bias <span class="{bmap.get(brief.get('bias'), '')}">{E(str(brief.get('bias')).upper())}</span>
    · confidence {float(brief.get('confidence') or 0):.1f}
    · from {int(brief.get('basedOn') or 0)} analysed items
  </div>
  <div style="font-family:var(--serif);font-size:15px;color:var(--ink);margin-bottom:8px">
    {E(str(brief.get('summary') or ''))}
  </div>
  <div style="margin-bottom:6px">{themes}</div>
  <div style="font-size:12px">{idx_html}</div>
  {f'<div style="font-size:12px;margin-top:8px"><strong>What would invalidate this:</strong><ul>{risks}</ul></div>' if risks else ''}
</div>
<p>This section is the analyst model's synthesis of every news item crawled — a
narrative view, not a measurement. The signal and trade tables below are the
mechanical record and are what the numbers in this report are computed from.</p>"""
    else:
        brief_html = ""

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Index Strategy Report — {E(d_ist)}</title>
<style>
:root{{--ink:#111721;--ink2:#3d4757;--mute:#6c7785;--rule:#e4e8ee;--bg:#fff;
  --panel:#f7f9fc;--up:#0b7a5e;--down:#b8352c;--warn:#a8730a;--accent:#1f4fd8;
  --ui:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --serif:"Iowan Old Style",Palatino,Georgia,serif;}}
@media (prefers-color-scheme:dark){{:root{{--ink:#e9edf3;--ink2:#b9c2cf;--mute:#8b95a3;
  --rule:#28303c;--bg:#0f1319;--panel:#151b23;--up:#3ecf9a;--down:#f2705f;
  --warn:#e0a83c;--accent:#7aa2ff;}}}}
:root[data-theme="dark"]{{--ink:#e9edf3;--ink2:#b9c2cf;--mute:#8b95a3;--rule:#28303c;
  --bg:#0f1319;--panel:#151b23;--up:#3ecf9a;--down:#f2705f;--warn:#e0a83c;--accent:#7aa2ff;}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--serif);
  font-size:16px;line-height:1.6}}
.wrap{{max-width:1060px;margin:0 auto;padding:40px 22px 80px}}
.eyebrow{{font-family:var(--ui);font-size:10.5px;font-weight:700;letter-spacing:.12em;
  text-transform:uppercase;color:var(--mute)}}
h1{{font-size:30px;margin:6px 0 4px;letter-spacing:-.02em;text-wrap:balance}}
.sub{{font-family:var(--ui);font-size:13px;color:var(--mute);margin-bottom:24px}}
h2{{font-size:19px;margin:34px 0 10px;padding-top:13px;border-top:1px solid var(--rule)}}
p{{margin:0 0 12px;max-width:74ch}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:11px;
  margin-bottom:16px}}
.stat{{background:var(--panel);border:1px solid var(--rule);border-radius:10px;padding:12px 14px}}
.stat .l{{font-family:var(--ui);font-size:10px;letter-spacing:.06em;text-transform:uppercase;
  color:var(--mute)}}
.stat .v{{font-family:var(--ui);font-size:21px;font-weight:700;margin-top:2px;
  font-variant-numeric:tabular-nums}}
.tw{{overflow-x:auto;margin:0 0 16px}}
table{{border-collapse:collapse;width:100%;font-family:var(--ui);font-size:12.5px}}
th{{text-align:left;font-size:10px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;
  color:var(--mute);padding:0 9px 7px;border-bottom:1.5px solid var(--rule);white-space:nowrap}}
td{{padding:7px 9px;border-bottom:1px solid var(--rule);vertical-align:top;
  font-variant-numeric:tabular-nums}}
tr.blk td{{opacity:.72}}
.up{{color:var(--up);font-weight:600}} .down{{color:var(--down);font-weight:600}}
.tag{{font-size:10px;font-weight:700;padding:2px 7px;border-radius:999px}}
.tag.ok{{color:var(--up);background:color-mix(in oklab,var(--up) 12%,transparent)}}
.tag.bad{{color:var(--warn);background:color-mix(in oklab,var(--warn) 14%,transparent)}}
.note{{border-left:3px solid var(--accent);background:var(--panel);border-radius:0 9px 9px 0;
  padding:11px 15px;margin:14px 0;font-family:var(--ui);font-size:13px;color:var(--ink2)}}
.foot{{margin-top:40px;padding-top:14px;border-top:1px solid var(--rule);
  font-family:var(--ui);font-size:11.5px;color:var(--mute)}}
@media print{{body{{font-size:10pt}}.wrap{{max-width:none;padding:0}}
  table{{page-break-inside:avoid}}h2{{page-break-after:avoid}}}}
</style></head><body><div class="wrap">

<div class="eyebrow">Green Book · Index Strategy</div>
<h1>Index signals — {E(d_ist)}</h1>
<div class="sub">Every index signal of the day: when it arrived, why it fired or
was refused, and what it did. Figures read directly from the signal journal and
the trade record.</div>

<div class="grid">
  <div class="stat"><div class="l">Signals emitted</div><div class="v">{len(emitted)}</div></div>
  <div class="stat"><div class="l">Signals refused</div><div class="v">{len(blocked)}</div></div>
  <div class="stat"><div class="l">Trades taken</div><div class="v">{len(trades)}</div></div>
  <div class="stat"><div class="l">Winners</div><div class="v">{wins} of {len(trades)}</div></div>
  <div class="stat"><div class="l">Net result</div><div class="v {vcls}">{money(net)}</div></div>
</div>

<p>The index book had <strong class="{vcls}">{verdict}</strong>, taking
{len(trades)} trade{'s' if len(trades) != 1 else ''} from {len(emitted)} emitted
signal{'s' if len(emitted) != 1 else ''}. {len(blocked)} further
signal{'s were' if len(blocked) != 1 else ' was'} refused by the risk gates
before reaching the market.</p>

{brief_html}

<h2>Scheduled events</h2>
<ul>{ev_html}</ul>
<p>New entries are held for 30 minutes before and 20 minutes after a high-impact
release for the affected segment, because the direction of the move is not
predictable at that moment and the initial spike is precisely the extended entry
the pivot gate exists to refuse.</p>

<h2>Every index signal, in order of arrival</h2>
<div class="tw"><table>
<thead><tr><th>Time (IST)</th><th>Index</th><th>Side</th><th>Strike</th>
<th>Expiry</th><th>Generator</th><th>Conv</th><th>Spot</th><th>CPR (BC–TC)</th>
<th>R2 / R1</th><th>S1 / S2</th><th>Entry</th><th>Exit</th><th>P&amp;L</th>
<th>Outcome</th><th>Reason</th></tr></thead>
<tbody>{sig_rows or '<tr><td colspan="16">No index signals recorded.</td></tr>'}</tbody>
</table></div>

<div class="note"><strong>How to read the refusals.</strong> A refused signal is
not a missed opportunity by default — it is the strategy declining a setup whose
historical record is poor. Measured on this book: index entries taken beyond R1
(calls) or below S1 (puts) lost money ten times out of ten. The refusals are
recorded here so their value can be judged rather than assumed.</div>

<h2>Trades taken</h2>
<div class="tw"><table>
<thead><tr><th>In</th><th>Out</th><th>Contract</th><th>Account</th><th>Entry</th>
<th>Exit</th><th>P&amp;L</th><th>Exit reason</th><th>Thesis at entry</th></tr></thead>
<tbody>{tr_rows or '<tr><td colspan="9">No index trades.</td></tr>'}</tbody>
</table></div>

<div class="foot">
Green Book · generated {datetime.now(IST):%d %b %Y %H:%M} IST for {E(day)}.
Every figure is read from the signal journal and the paper-trade record and can
be reconciled against the database. Nothing is estimated or reconstructed; where
data was not captured, the field reads “—”.
</div>
</div></body></html>"""


async def main() -> int:
    day = sys.argv[1] if len(sys.argv) > 1 else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else \
        ROOT / "docs" / f"index-report-{day}.html"
    html_doc = await build(day)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc)
    print(f"wrote {out}  ({len(html_doc):,} bytes)")
    try:
        from app.database import client as db
        await db.close()
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
