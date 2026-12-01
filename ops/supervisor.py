#!/usr/bin/env python3
"""Service supervisor — keeps the SAMCO paper-trading stack alive and visible.

The whole stack kept dying silently (backend SIGTERM at 08:52, dashboards
exiting, the arya feed dropping for days) and a human had to notice. This
supervisor ends that:

  • Health-checks every service each cycle.
  • Auto-restarts the ones that die — with their EXACT command/env (aryad's
    secret DSNs are captured from the live process, never hardcoded).
  • Alerts on every state change (desktop notification + alert log;
    Telegram too when ITB_TELEGRAM_BOT_TOKEN + ITB_TELEGRAM_CHAT_ID are set).
  • Watches the arya feed staleness (alerts, doesn't restart — it's upstream).
  • Writes /tmp/supervisor_status.json every cycle for the Mission-Control UI.

Stdlib only. Run it under launchd (com.samco.supervisor.plist) so the
supervisor itself is kept alive — then the stack is genuinely self-healing.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, time as dtime, timezone, timedelta

# Project root is derived from THIS file's location (ops/supervisor.py → parent's
# parent), so renaming the project folder (e.g. arya → green-book, 2026-07-06)
# never breaks the supervisor again.
ARYA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = f"{ARYA}/paper-trade-backend/paper-trade-api"
FRONTEND = f"{ARYA}/trade-terminal"
PY = f"{API}/.venv/bin/python"

CHECK_EVERY = 20.0
FEED_STALE_S = 600.0

# ── HOW THE FEED IS JUDGED ALIVE (rewritten 2026-08-26) ─────────────────────
#
# It used to be judged by `arya_feed_staleness_seconds_max` > FEED_STALE_S.
# That gauge is the maximum age across EVERY entity in the store — and the store
# holds 215,631 instruments, thousands of which never print a trade all day. So
# the maximum only ever grows: it equals, in practice, aryad's uptime. It
# crosses 600s ten minutes after boot and then alarms forever.
#
# It is not a slightly noisy signal, it is a signal with NO information. On
# 25-Aug the feed was genuinely dead — mis-framed, ~7 usable updates/sec — and
# it read "47,600s stale". On 26-Aug the feed was healthy at ~2,100 updates/sec
# and it read "92,409s stale" and paged every 30 minutes. Identical output for
# opposite states, which is worse than no monitor: the operator learns to
# ignore it, and then misses the real outage. That is exactly what happened —
# the dead feed was found by someone noticing one option's price had stopped
# moving, not by this alert.
#
# So the feed is now judged by THROUGHPUT, which is the thing that actually
# differed: updates applied per second, measured between polls. Below the floor
# during market hours means the feed is not delivering, whatever any gauge says.
# Outside market hours a quiet feed is correct, so the check simply does not run.
IST = timezone(timedelta(hours=5, minutes=30))
# Updates/sec below which the feed is not doing its job. A live NSE+MCX session
# runs in the thousands; the dead 25-Aug feed managed 7. Anything in between is
# already bad enough to want to know about.
FEED_MIN_RATE = float(os.getenv("ITB_FEED_MIN_RATE", "50"))
# Market window in IST. Starts after the open has settled, ends with the MCX
# session — matching the backend's own `hour='9-23'` job window.
FEED_WATCH_FROM = dtime(9, 20)
FEED_WATCH_TO = dtime(23, 25)


def _in_market_window(now_ist: datetime | None = None) -> bool:
    """True while a quiet feed would be a fault rather than the correct answer."""
    n = (now_ist or datetime.now(IST))
    if n.weekday() >= 5:                      # Sat/Sun: no session to be stale in
        return False
    return FEED_WATCH_FROM <= n.time() <= FEED_WATCH_TO
# How often a STANDING feed problem is re-announced. A condition nobody is
# reminded of is a condition nobody acts on.
FEED_REALERT_S = float(os.getenv("ITB_FEED_REALERT_S", "1800"))
STATUS_FILE = "/tmp/supervisor_status.json"
ALERT_LOG = "/tmp/supervisor_alerts.log"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ── env capture (so aryad restarts identically, secrets and all) ─────────
def _capture_env(pgrep_pat: str) -> dict | None:
    try:
        pid = subprocess.run(["pgrep", "-f", pgrep_pat], capture_output=True, text=True
                             ).stdout.split()[0]
        raw = subprocess.run(["ps", "eww", pid], capture_output=True, text=True).stdout
        env = {}
        for tok in raw.split():
            if "=" in tok and tok.split("=", 1)[0].isupper():
                k, v = tok.split("=", 1)
                env[k] = v
        return {**os.environ, **env} if env else None
    except Exception:
        return None


def _load_env_file(path: str) -> dict:
    """Parse a `KEY=value` / `export KEY=value` env file (e.g. ops/local.env)."""
    env: dict = {}
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("export "):
                    line = line[len("export "):]
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return env


# Always merge the catalog DSN + feed from ops/local.env OVER whatever the live
# process had — otherwise a synthetic aryad (started without the DSN) gets its
# env captured and the supervisor keeps restarting it synthetic forever.
_LOCAL_ENV = _load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env"))
ARYA_ENV = {**(_capture_env("target/.*aryad") or dict(os.environ)), **_LOCAL_ENV}
ARYA_ENV.setdefault("ARYA_FEED_ADDR", os.getenv("ARYA_FEED_ADDR", "127.0.0.1:11002"))


def _svc_env(extra: dict) -> dict:
    return {**os.environ, **extra}


SERVICES = [
    {"name": "aryad", "check": ("tcp", 50051), "cwd": ARYA,
     "cmd": ["./target/debug/aryad"], "env": ARYA_ENV,
     "log": "/tmp/aryad.log", "cooldown": 90},
    {"name": "backend", "check": ("http", "http://127.0.0.1:3032/"), "cwd": API,
     "cmd": [PY, "main.py"], "env": _svc_env({"ITB_SERVICE_TOKEN": "devtoken"}),
     "log": "/tmp/ptapi.log", "cooldown": 15},
    {"name": "frontend", "check": ("http", "http://localhost:3000/"), "cwd": FRONTEND,
     "cmd": ["npm", "run", "dev"], "env": _svc_env({"ITB_SERVICE_TOKEN": "devtoken"}),
     "log": "/tmp/frontend.log", "cooldown": 25},
    {"name": "analyst-dash", "check": ("http", "http://localhost:9098/"), "cwd": API,
     "cmd": [PY, "scripts/analyst_dashboard.py", "--serve", "9098"], "env": dict(os.environ),
     "log": "/tmp/analyst_dash.log", "cooldown": 10},
    {"name": "apihits-dash", "check": ("http", "http://localhost:9099/"), "cwd": API,
     "cmd": [PY, "scripts/api_hits.py", "--serve", "9099"], "env": dict(os.environ),
     "log": "/tmp/apihits.log", "cooldown": 10},
    {"name": "mission-control", "check": ("http", "http://localhost:9097/"), "cwd": API,
     "cmd": [PY, "scripts/mission_control.py", "--serve", "9097"], "env": dict(os.environ),
     "log": "/tmp/mission_control.log", "cooldown": 10},
]


# aryad is optional (2026-12-01): the code defaults to the Samco API alone and
# only this machine runs the local replica. Supervise it only when ARYA_ENABLED=1.
if os.getenv("ARYA_ENABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
    SERVICES = [s for s in SERVICES if s["name"] != "aryad"]


def _healthy(check) -> bool:
    kind = check[0]
    try:
        if kind == "tcp":
            with socket.create_connection(("127.0.0.1", check[1]), timeout=3):
                return True
        else:
            req = urllib.request.Request(check[1], method="GET")
            with urllib.request.urlopen(req, timeout=4):
                return True
    except Exception as e:
        # any HTTP response (even 404/401) means the port is alive
        return "HTTP Error" in str(type(e).__name__) or getattr(e, "code", None) is not None


def _start(svc) -> str | None:
    """Launch a service. Returns None on success, else why it could not start.

    A LAUNCH FAILURE MUST NOT KILL THE SUPERVISOR (2026-11-17). `target/` was
    deleted, so `./target/debug/aryad` raised FileNotFoundError out of Popen,
    out of main(), and the whole supervisor died; launchd's KeepAlive respawned
    it 884 times in one morning and none of the six services ever started —
    backend, dashboard and all — for weeks. One unlaunchable service now costs
    only that service, and says so.
    """
    try:
        with open(svc["log"], "a") as lf:
            subprocess.Popen(svc["cmd"], cwd=svc["cwd"], env=svc["env"],
                             stdout=lf, stderr=lf, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError as e:
        return f"{type(e).__name__}: {e}"
    return None


def _notify(title: str, msg: str) -> None:
    line = f"{_now()}  {title}: {msg}"
    print(line, flush=True)
    try:
        with open(ALERT_LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    # macOS desktop notification
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification "{msg}" with title "SAMCO Supervisor — {title}"'],
                       capture_output=True, timeout=5)
    except Exception:
        pass
    # Phone via ntfy — the same private topic the heartbeat and the backend's
    # ops_alert use. A desktop notification alone reached nobody for a month.
    topic = os.getenv("ITB_NTFY_TOPIC")
    if topic:
        try:
            req = urllib.request.Request(
                f"https://ntfy.sh/{topic}", data=msg.encode("utf-8"), method="POST",
                headers={"Title": f"Green Book supervisor - {title}",
                         "Priority": "urgent" if title.isupper() else "default"})
            urllib.request.urlopen(req, timeout=6)
        except Exception:
            pass
    # Telegram (optional — activates when configured)
    tok, chat = os.getenv("ITB_TELEGRAM_BOT_TOKEN"), os.getenv("ITB_TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            data = urllib.parse.urlencode(
                {"chat_id": chat, "text": f"🛰 SAMCO — {title}\n{msg}"}).encode()
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=6)
        except Exception:
            pass


def _feed_metrics() -> tuple[float | None, float | None]:
    """(staleness_max_seconds, updates_total). Either may be None if unreadable.

    Staleness is still reported — it is useful context once you know it is a
    max-over-everything — but it is no longer what decides the alarm.
    """
    stale = updates = None
    try:
        with urllib.request.urlopen("http://127.0.0.1:9090/metrics", timeout=3) as r:
            for ln in r.read().decode().splitlines():
                if ln.startswith("arya_feed_staleness_seconds_max"):
                    stale = float(ln.split()[1])
                elif ln.startswith('arya_updates_total{kind="updated"}'):
                    updates = float(ln.split()[1])
    except Exception:
        return None, None
    return stale, updates


def main() -> None:
    state = {s["name"]: {"up": None, "restarts": 0, "last_restart": None,
                         "cooldown_until": 0.0, "launch_error": None,
                         "launch_alert_at": 0.0} for s in SERVICES}
    feed_was_stale = None
    feed_alert_at = 0.0        # when the feed condition was last announced
    feed_alert_at_s = 0.0      # the RATE at that announcement
    feed_prev = None           # (updates_total, monotonic_ts) from the last poll
    _notify("started", f"watching {len(SERVICES)} services")
    while True:
        status = {"updated_at": _now(), "services": {}, "feed": {}}
        for svc in SERVICES:
            n = svc["name"]; st = state[n]
            up = _healthy(svc["check"])
            if up != st["up"]:
                if st["up"] is not None:  # skip first-cycle noise
                    _notify("recovered" if up else "DOWN", n)
                st["up"] = up
            if not up and time.time() >= st["cooldown_until"]:
                err = _start(svc)
                st["restarts"] += 1
                st["last_restart"] = _now()
                st["cooldown_until"] = time.time() + svc["cooldown"]
                if err is None:
                    st["launch_error"] = None
                    _notify("restarting", f"{n} (#{st['restarts']})")
                else:
                    # A missing binary will not fix itself: page now, then once
                    # an hour while it persists, not every cooldown.
                    fresh = err != st["launch_error"]
                    if fresh or time.time() - st["launch_alert_at"] >= 3600:
                        _notify("CANNOT START", f"{n}: {err} (attempt #{st['restarts']})")
                        st["launch_alert_at"] = time.time()
                    st["launch_error"] = err
            status["services"][n] = {"up": up, "restarts": st["restarts"],
                                     "last_restart": st["last_restart"],
                                     "launch_error": st["launch_error"]}
        # arya feed health (alert only)
        #
        # A ONE-SHOT TRANSITION ALERT IS NOT A MONITOR (2026-08-20).
        #
        # This fired only when `is_stale` CHANGED, and the first observation was
        # deliberately suppressed (`feed_was_stale is not None`). So a feed that
        # went stale once and stayed stale was announced exactly ONCE and then
        # never again. On 2026-08-20 that was a single line at 09:02 IST —
        # "FEED STALE: arya staleness 610s" — after which staleness climbed to
        # 11,080s, an 18x deterioration, in total silence. The operator asked,
        # reasonably, why nobody told them.
        #
        # Two changes. A standing problem is RE-announced periodically, so it
        # cannot fall off the end of a scrollback. And a material deterioration
        # is announced immediately, because "610s stale" and "11,080s stale"
        # are not the same message even though they are the same boolean.
        stale_s, updates = _feed_metrics()
        _tnow = time.time()
        rate = None
        if updates is not None:
            if feed_prev is not None:
                _du, _dt = updates - feed_prev[0], _tnow - feed_prev[1]
                # A counter that went BACKWARDS means aryad restarted; skip that
                # interval rather than reporting a negative rate.
                if _dt > 0 and _du >= 0:
                    rate = _du / _dt
            feed_prev = (updates, _tnow)
        # Only judge the feed while a quiet one would be wrong, and only once a
        # rate has actually been measured (the first poll has no interval).
        in_window = _in_market_window()
        is_stale = in_window and rate is not None and rate < FEED_MIN_RATE
        _rate_txt = f"{rate:.0f} updates/s" if rate is not None else "rate unknown"
        if is_stale != feed_was_stale and feed_was_stale is not None:
            _notify("feed recovered" if not is_stale else "FEED STALE",
                    f"{_rate_txt} (floor {FEED_MIN_RATE:.0f}/s)")
            feed_alert_at, feed_alert_at_s = _tnow, (rate or 0.0)
        elif is_stale:
            _due = (_tnow - feed_alert_at) >= FEED_REALERT_S
            # "worse" now means the throughput HALVED since we last said so.
            _worse = rate is not None and feed_alert_at_s and rate <= feed_alert_at_s / 2
            if _due or _worse:
                _notify("FEED STILL STALE",
                        f"{_rate_txt}, floor {FEED_MIN_RATE:.0f}/s — quotes "
                        f"routed to samco3")
                feed_alert_at, feed_alert_at_s = _tnow, (rate or 0.0)
        feed_was_stale = is_stale
        status["feed"] = {"staleness_s": stale_s, "stale": is_stale,
                          "updates_per_s": (round(rate, 1) if rate is not None else None),
                          "min_rate": FEED_MIN_RATE, "in_market_window": in_window,
                          # The supervisor does not decide routing — the backend's
                          # own probe does (samco3._arya_feed_stale). Saying
                          # "routing to samco3" here was an ASSUMPTION, and on
                          # 2026-08-20 it was wrong for three hours: this said
                          # stale while the backend's blind NIFTY-only probe said
                          # healthy and kept every quote on arya.
                          "note": ("stale — backend should be routing to samco3"
                                   if is_stale else "live")}
        try:
            with open(STATUS_FILE, "w") as f:
                json.dump(status, f)
        except Exception:
            pass
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
