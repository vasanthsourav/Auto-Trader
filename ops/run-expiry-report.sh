#!/usr/bin/env bash
# One-shot: run ops/studies/expiry_day_report.py on the day it is scheduled for,
# by launchd (com.greenbook.expiry-report-once), then remove its own job.
# Must run THE SAME DAY: Samco drops an expired weekly's candles by next morning.
# Scheduled 2026-10-08 15:50 IST for the SENSEX weekly expiry.
#
# Do NOT run this by hand on another day: the date guard removes the schedule.
# To run the report manually, call the Python script directly (see its docstring).
set -uo pipefail

RUN_ON="${GREENBOOK_REPORT_ON:-2026-10-08}"
REPO="$HOME/green-book"
API="$REPO/paper-trade-backend/paper-trade-api"
SELF_LABEL="com.greenbook.expiry-report-once"
SELF_PLIST="$HOME/Library/LaunchAgents/$SELF_LABEL.plist"
LOG="$HOME/.greenbook/expiry-report-run-$(date +%F).log"
mkdir -p "$HOME/.greenbook"
exec >>"$LOG" 2>&1

say() { echo "$(date '+%F %T') $*"; }
remove_self() {
  rm -f "$SELF_PLIST"
  say "self-removed launchd job $SELF_LABEL"
  launchctl bootout "gui/$(id -u)/$SELF_LABEL" 2>/dev/null || true
}

say "=== expiry report start (intended for $RUN_ON) ==="
if [ "$(date +%F)" != "$RUN_ON" ]; then
  say "not $RUN_ON — refusing to run"; remove_self; exit 0
fi

( cd "$API" && set -a && . "$REPO/ops/local.env" >/dev/null 2>&1 && set +a
  [ -f "$REPO/ops/load-secrets.sh" ] && . "$REPO/ops/load-secrets.sh" >/dev/null 2>&1
  PYTHONPATH=. "$API/.venv/bin/python" "$REPO/ops/studies/expiry_day_report.py" --day "$RUN_ON" ) \
  && say "report written: ~/.greenbook/expiry-report-$RUN_ON.md" \
  || say "WARNING report exited non-zero — see above"

say "=== expiry report done ==="
remove_self
