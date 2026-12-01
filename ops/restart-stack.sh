#!/usr/bin/env bash
# One-shot restart of the Green Book stack, run by launchd
# (com.greenbook.restart-once). Scheduled 2026-10-08 08:30 IST for the SENSEX
# weekly expiry, at the operator's request after the 2026-10-01 stop.
#
# What it does, in order:
#   1. Refuses to run on any day but the intended one (a launchd calendar
#      interval without a Year repeats every year) or if the stack is already up.
#   2. Re-enables and bootstraps the five agents that were booted out and
#      `launchctl disable`d on 2026-10-01. The supervisor starts aryad, the
#      backend and the dashboard.
#   3. Waits for the backend to answer on :3032.
#   4. Runs the morning Samco login itself. If the Mac was asleep at 08:30,
#      launchd fires this job on wake (~08:55, the pmset wake time), after the
#      session-refresh agent's 08:45 / 08:50 slots have already passed.
#   5. Removes its own launchd job so it can never fire again.
#
# Log: ~/.greenbook/restart-<date>.log
set -uo pipefail

RUN_ON="${GREENBOOK_RESTART_ON:-2026-10-08}"
REPO="$HOME/green-book"
API="$REPO/paper-trade-backend/paper-trade-api"
U=$(id -u)
SELF_LABEL="com.greenbook.restart-once"
SELF_PLIST="$HOME/Library/LaunchAgents/$SELF_LABEL.plist"
LOG="$HOME/.greenbook/restart-$(date +%F).log"
mkdir -p "$HOME/.greenbook"
exec >>"$LOG" 2>&1

say() { echo "$(date '+%F %T') $*"; }
remove_self() {
  rm -f "$SELF_PLIST"
  say "self-removed launchd job $SELF_LABEL"
  launchctl bootout "gui/$U/$SELF_LABEL" 2>/dev/null || true   # ends this process
}

say "=== restart-stack start (intended for $RUN_ON) ==="

if [ "$(date +%F)" != "$RUN_ON" ]; then
  say "not $RUN_ON — refusing to run"; remove_self; exit 0
fi
if launchctl print "gui/$U/com.greenbook.supervisor" >/dev/null 2>&1; then
  say "supervisor already loaded — stack is up, nothing to do"; remove_self; exit 0
fi

for L in supervisor session-refresh heartbeat wakecheck caffeinate; do
  P="$HOME/Library/LaunchAgents/com.greenbook.$L.plist"
  [ -f "$P" ] || { [ -f "$P.disabled" ] && mv "$P.disabled" "$P"; }
  launchctl enable "gui/$U/com.greenbook.$L"
  if launchctl bootstrap "gui/$U" "$P" 2>/dev/null; then
    say "started com.greenbook.$L"
  else
    say "com.greenbook.$L: bootstrap returned non-zero (already loaded?)"
  fi
done

# The caffeinate agent's own window starts at 08:55; if we are earlier, hold the
# machine awake now so it cannot sleep between this restart and the open.
nohup /usr/bin/caffeinate -dimsu -t 3600 >/dev/null 2>&1 &

ok=""
for i in $(seq 1 60); do
  if curl -fsS -o /dev/null http://127.0.0.1:3032/api/health; then ok=1; break; fi
  sleep 5
done
if [ -n "$ok" ]; then
  say "backend healthy on :3032 after ~$((i * 5))s"
else
  say "WARNING backend did not answer on :3032 within 5 min — check $API logs"
fi

say "running morning Samco login (session_refresh.py)"
( set -a; . "$REPO/ops/local.env" >/dev/null 2>&1; set +a
  [ -f "$REPO/ops/load-secrets.sh" ] && . "$REPO/ops/load-secrets.sh" >/dev/null 2>&1
  "$API/.venv/bin/python" "$REPO/ops/session_refresh.py" ) \
  && say "session refresh finished" \
  || say "WARNING session refresh exited non-zero — see above"

say "=== restart-stack done ==="
remove_self
