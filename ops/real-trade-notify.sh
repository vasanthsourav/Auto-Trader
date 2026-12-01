#!/bin/zsh
# Mac banner for every REAL-MONEY fill (2026-08-06, user request).
#
# Tails the API log for the `live_order_fired` alert that execute.py raises the
# moment a live order comes back with an order number, and puts it on screen.
#
# WHY A TAILER AND NOT ONLY THE IN-PROCESS HOOK: the in-process call was added
# while the market was open and real positions were live, so it could not be
# activated without a restart. This delivers the same banner with zero risk to
# the trading process, and keeps working as a belt-and-braces channel after the
# hook goes live (both are idempotent — worst case you see it twice).
#
# Paper fills are NOT announced. The banner means money actually moved.
LOG=${1:-/private/tmp/ptapi.log}
/usr/bin/tail -n 0 -F "$LOG" 2>/dev/null | while read -r line; do
  case "$line" in
    *LIVE_EXIT\ *|*"LIVE_EXIT "*)
      # LIVE_EXIT uid=... sym=NIFTY...CE reason=TRAIL_HIT ltp=123.4 pnl=-456
      clean=$(printf '%s' "$line" | sed 's/\x1b\[[0-9;]*m//g')
      sym=$(printf '%s' "$clean"  | sed -n 's/.*sym=\([^ ]*\).*/\1/p')
      rsn=$(printf '%s' "$clean"  | sed -n 's/.*reason=\([^ ]*\).*/\1/p')
      pnl=$(printf '%s' "$clean"  | sed -n 's/.*pnl=\([^ ]*\).*/\1/p')
      /usr/bin/osascript -e "display notification \"${rsn} · P&L ${pnl}\" with title \"LIVE SOLD: ${sym}\" subtitle \"real money closed\" sound name \"Glass\"" >/dev/null 2>&1
      ;;
    *live_order_fired*)
      # detail=BUY 175 × TITAN @ ₹114.85 (order 260806000010198)
      body=$(printf '%s' "$line" | sed 's/\x1b\[[0-9;]*m//g' \
             | sed -n 's/.*detail=\(.*\) event_key=.*/\1/p')
      [ -z "$body" ] && body="a real order filled"
      /usr/bin/osascript -e "display notification \"${body//\"/\\\"}\" with title \"LIVE ORDER FILLED\" subtitle \"real money\" sound name \"Glass\"" >/dev/null 2>&1
      ;;
  esac
done
