#!/usr/bin/env bash
# Restart the backend and PROVE it came back on the new code.
#
# WHY THIS EXISTS. On 2026-08-14 the backend ran stale code for roughly eleven
# hours while several "deploys" were reported as successful. The restart command
# in use was:
#
#     kill $(pgrep -P <supervisor-pid> | head -1)
#
# The supervisor parents SIX services, so `head -1` picks whichever child the
# kernel lists first — that day it was aryad and then the frontend. The feed
# daemon was restarted repeatedly, the backend never was, and every check that
# followed said "health 200" because a perfectly healthy process WAS listening.
# It was caught only by accident, when a new field was made DB-visible and came
# back reporting the old default.
#
# Two rules follow, and this script exists to make them automatic:
#
#   1. TARGET THE LISTENER, NOT A CHILD. The backend is whatever process holds
#      TCP :3032 in LISTEN. That is the definition, and it is unambiguous.
#   2. A DEPLOY IS NOT DONE UNTIL THE PID CHANGED. `health 200` proves something
#      is serving, not that it is serving YOUR code. The pid changing is the
#      cheapest honest proof, so this fails loudly when it does not.
#
# Usage:  ops/deploy-backend.sh [--wait-seconds N]
set -euo pipefail

PORT="${ITB_BACKEND_PORT:-3032}"
WAIT="${2:-120}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
API="$REPO/paper-trade-backend/paper-trade-api"

listener() { lsof -nP -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | awk 'NR>1{print $2; exit}'; }

OLD="$(listener || true)"
if [[ -z "$OLD" ]]; then
  echo "backend is not listening on :$PORT — nothing to restart; the supervisor"
  echo "should bring it up. Check /tmp/supervisor.log."
  exit 1
fi

echo "backend pid $OLD (listening on :$PORT)"
ps -o pid,ppid,lstart -p "$OLD" | tail -1

# ── REFUSE TO SHIP AN UNDEFINED NAME ────────────────────────────────────────
# Two NameErrors reached production in two days, both in code that only runs on
# a rare path, so nothing caught them until real money was at stake:
#
#   2026-08-20  scheduler.py   `asyncio` never imported -> the 1s real-money
#                              stop loop raised every second, all session.
#   2026-08-21  trader.py      `reason` (should be `hit`) -> every live exit
#                              raised; BANKNIFTY sat 121 ticks past its stop.
#
# Both are F821, and `ruff --select F821` is scope-aware enough to catch both
# in well under a second. It runs BEFORE the child is killed, so a failing
# check leaves the running backend untouched.
RUFF="$API/.venv/bin/python -m ruff"
if $RUFF --version >/dev/null 2>&1; then
  if ! $RUFF check --select F821 --output-format=concise "$API/app" "$REPO"/ops/*.py; then
    echo "FAILED: undefined name(s) above. NOT deploying — the running backend"
    echo "is untouched. Fix them, then re-run."
    exit 1
  fi
  echo "  F821 clean"
else
  echo "  WARNING: ruff unavailable — shipping without the undefined-name check"
fi

kill -TERM "$OLD"
for _ in $(seq 1 30); do
  sleep 1
  kill -0 "$OLD" 2>/dev/null || break
done
if kill -0 "$OLD" 2>/dev/null; then
  echo "  did not exit on SIGTERM after 30s — escalating to SIGKILL"
  kill -9 "$OLD" || true
  sleep 2
fi

NEW=""
for _ in $(seq 1 "$WAIT"); do
  sleep 1
  NEW="$(listener || true)"
  [[ -n "$NEW" && "$NEW" != "$OLD" ]] && break
done

if [[ -z "$NEW" ]]; then
  echo "FAILED: nothing is listening on :$PORT after ${WAIT}s. The supervisor has"
  echo "not respawned it — check /tmp/supervisor.log and /tmp/ptapi.log."
  exit 1
fi
if [[ "$NEW" == "$OLD" ]]; then
  echo "FAILED: pid did not change ($OLD). The restart did NOT happen; whatever"
  echo "you just changed is NOT running. Do not report this as deployed."
  exit 1
fi

for _ in $(seq 1 40); do
  CODE="$(curl -s -m 5 -o /dev/null -w '%{http_code}' "localhost:$PORT/api/health" || true)"
  [[ "$CODE" == "200" ]] && break
  sleep 2
done

echo "  new backend pid $NEW  health ${CODE:-none}"
ps -o pid,ppid,lstart -p "$NEW" | tail -1
[[ "${CODE:-}" == "200" ]] || { echo "FAILED: health never reached 200"; exit 1; }
echo "DEPLOYED: $OLD -> $NEW"
