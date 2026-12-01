#!/usr/bin/env python3
"""Stock-option signal watcher — pings you the instant a live stock-option
signal appears (so you don't have to watch the screen on a trending day).

Read-only: polls /api/signals for uid AB10001 and alerts on the FIRST appearance
of any single-stock option (segment FNO/NFO/BFO, sector != INDEX, not an index
symbol). Does NOT place trades — the auto-trader fires them; this only notifies.

Alerts via macOS desktop notification + an alert log, plus Telegram / CallMeBot
WhatsApp if those env vars are set. Dedup per symbol per IST day, so a symbol
alerts once (and again if it reappears the next day). Stdlib only.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = os.getenv("ITB_API", "http://127.0.0.1:3032")
UID = os.getenv("ITB_WATCH_UID", "AB10001")
TOKEN = os.getenv("ITB_SERVICE_TOKEN", "devtoken")
EVERY = float(os.getenv("STOCK_WATCH_EVERY", "60"))
STATUS_FILE = "/tmp/stock_option_watch.json"
ALERT_LOG = "/tmp/stock_option_alerts.log"
IST = timezone(timedelta(hours=5, minutes=30))
INDEX = {"NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY",
         "NIFTYNXT50", "NIFTY NEXT 50", "BANKEX"}


def _ist_day() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def _is_stock_option(s: dict) -> bool:
    seg = (s.get("segment") or s.get("exchange") or "").upper()
    return (seg in ("FNO", "NFO", "BFO")
            and (s.get("sector") or "") != "INDEX"
            and (s.get("symbol") or "") not in INDEX)


def _fetch_signals() -> list[dict]:
    req = urllib.request.Request(f"{API}/api/signals",
                                 headers={"X-Samco-UID": UID, "X-Service-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=15) as r:
        return (json.load(r) or {}).get("signals") or []


def _notify(sig: dict) -> None:
    sym = sig.get("symbol") or "?"
    side = sig.get("side") or ""
    conv = sig.get("convictionPct")
    prem = sig.get("estPremium") or sig.get("entry")
    cost = sig.get("tradeCost")
    msg = (f"{sym} {side} — conviction {conv}% · ~₹{prem}/lot"
           + (f" · 1-lot ₹{cost:,.0f}" if isinstance(cost, (int, float)) else ""))
    line = f"{datetime.now(IST):%Y-%m-%d %H:%M:%S}  STOCK OPTION SIGNAL: {msg}"
    print(line, flush=True)
    try:
        with open(ALERT_LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    # macOS desktop notification
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification "{msg}" with title "📈 Stock option signal" sound name "Glass"'],
                       capture_output=True, timeout=5)
    except Exception:
        pass
    # Telegram (if configured)
    tok, chat = os.getenv("ITB_TELEGRAM_BOT_TOKEN"), os.getenv("ITB_TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            data = urllib.parse.urlencode(
                {"chat_id": chat, "text": f"📈 Stock option signal\n{msg}"}).encode()
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=8)
        except Exception:
            pass
    # CallMeBot WhatsApp (if configured)
    phone, key = os.getenv("CALLMEBOT_PHONE"), os.getenv("CALLMEBOT_APIKEY")
    if phone and key:
        try:
            q = urllib.parse.urlencode({"phone": phone, "text": f"Stock option signal: {msg}", "apikey": key})
            urllib.request.urlopen(f"https://api.callmebot.com/whatsapp.php?{q}", timeout=8)
        except Exception:
            pass


def main() -> None:
    seen: set[str] = set()
    seen_day = _ist_day()
    print(f"stock-option-watch started · uid={UID} · every {EVERY:.0f}s", flush=True)
    while True:
        day = _ist_day()
        if day != seen_day:            # new IST day → reset dedup
            seen.clear(); seen_day = day
        current: list[str] = []
        err = None
        try:
            for s in _fetch_signals():
                if _is_stock_option(s):
                    sym = s.get("symbol") or "?"
                    current.append(sym)
                    if sym not in seen:
                        seen.add(sym)
                        _notify(s)
        except Exception as e:
            err = str(e)[:120]
        try:
            with open(STATUS_FILE, "w") as f:
                json.dump({"updated_at": f"{datetime.now(IST):%Y-%m-%d %H:%M:%S}",
                           "uid": UID, "stock_options_now": current,
                           "alerted_today": sorted(seen), "error": err}, f)
        except Exception:
            pass
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
