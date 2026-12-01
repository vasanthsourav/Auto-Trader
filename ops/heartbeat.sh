#!/bin/zsh
# Green Book heartbeat (2026-07-13) — alerts if the trading stack is DOWN or
# unhealthy during market hours, so a silent overnight death is caught before
# 9:15, not after a missed trade. Meant to run every ~5 min via launchd
# (ops/com.greenbook.heartbeat.plist). Quiet when healthy or off-hours.
#
# Phone alerts: set ITB_NTFY_TOPIC in ops/local.env to a private topic string,
# install the free "ntfy" app on your phone, and subscribe to that topic. Also
# raises a local macOS notification as a fallback.

cd "$(dirname "$0")/.." 2>/dev/null || exit 0
[ -f ops/load-secrets.sh ] && source ops/load-secrets.sh   # Telegram token lives in the Keychain
[ -f ops/local.env ] && { set -a; source ops/local.env; set +a; }

_tg() {  # Telegram (2026-11-17, the operator's phone channel); no-op if not configured
  [ -z "$ITB_TELEGRAM_BOT_TOKEN" ] || [ -z "$ITB_TELEGRAM_CHAT_ID" ] && return
  curl -s -m 8 "https://api.telegram.org/bot${ITB_TELEGRAM_BOT_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${ITB_TELEGRAM_CHAT_ID}" --data-urlencode "text=$1" >/dev/null 2>&1
}

_wa() {  # WhatsApp via CallMeBot (free); no-op if not configured
  [ -z "$CALLMEBOT_PHONE" ] && return
  local m; m=$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))" "$1" 2>/dev/null)
  curl -s -m 12 "https://api.callmebot.com/whatsapp.php?phone=${CALLMEBOT_PHONE}&text=${m}&apikey=${CALLMEBOT_APIKEY}" >/dev/null 2>&1
}

IST_HHMM=$(TZ=Asia/Kolkata date +%H%M | sed 's/^0*//'); IST_HHMM=${IST_HHMM:-0}
DOW=$(TZ=Asia/Kolkata date +%u)   # 1=Mon .. 7=Sun

# Only care on weekdays, 09:00–23:30 IST (covers NFO 15:30 + MCX 23:30).
[ "$DOW" -gt 5 ] && exit 0
[ "$IST_HHMM" -lt 900 ] && exit 0
[ "$IST_HHMM" -gt 2330 ] && exit 0

HEALTH=$(curl -s -m 6 http://127.0.0.1:3032/api/health 2>/dev/null)
OK=$(printf '%s' "$HEALTH" | python3 -c "import sys,json
try:
    d=json.load(sys.stdin); print('1' if d.get('ok') and (d.get('startup') or {}).get('ok', True) else '0')
except Exception: print('0')" 2>/dev/null)

# ── DEDUP + ESCALATION (2026-09-01) ─────────────────────────────────────────
# On 01-Sep this script sent 143 IDENTICAL "Green Book is DOWN" alerts between
# 09:17 and 21:08 — one every five minutes for the entire life of a backend that
# had booted unhealthy. Every one of them was correct. Not one was acted on, and
# the genuinely dead night before was indistinguishable from the noise.
#
# A standing fault should be ONE page that escalates, not 143. Failures are
# still logged on EVERY check (the forensic record stays complete); only the
# PAGES are throttled, at 1, 3, 6, 12, 24, 48, 96 consecutive failures —
# i.e. now, 15m, 30m, 1h, 2h, 4h, 8h. That turns today's 143 into 7.
#
# It also adds the RECOVERED notice this script never had: previously the alerts
# simply stopped, which is exactly what a silenced/ignored alert looks like.
STATE=/tmp/greenbook-heartbeat.state

if [ "$OK" = "1" ]; then
  # Recovered after a run of failures → say so once, then reset.
  if [ -s "$STATE" ]; then
    FAILS=$(cat "$STATE" 2>/dev/null || echo 0)
    DOWN_MIN=$(( FAILS * 5 ))
    RMSG="✅ Green Book RECOVERED at $(TZ=Asia/Kolkata date '+%a %H:%M IST') — healthy again after ~${DOWN_MIN} min unhealthy (${FAILS} failed checks)."
    echo "$(date '+%F %T') RECOVERED: $RMSG" >> /tmp/greenbook-heartbeat.log
    osascript -e "display notification \"$RMSG\" with title \"Green Book\"" 2>/dev/null
    [ -n "$ITB_NTFY_TOPIC" ] && curl -s -m 6 -H "Title: Green Book recovered" \
      -d "$RMSG" "https://ntfy.sh/$ITB_NTFY_TOPIC" >/dev/null 2>&1
    _wa "$RMSG"
    _tg "$RMSG"
    rm -f "$STATE"
  fi
  # Healthy → feed the EXTERNAL dead-man's-switch. Because this fires every ~5min
  # across the whole 09:00–23:30 window, a MISSING ping catches BOTH "Mac never
  # woke" AND "Mac slept/crashed mid-session" — for NFO and MCX alike. If these
  # pings stop, Healthchecks.io WhatsApps you (see ops/WAKE-GUARD.md).
  [ -n "$HEALTHCHECK_PING_URL" ] && curl -s -m 6 "$HEALTHCHECK_PING_URL" >/dev/null 2>&1
  exit 0
fi

# Unhealthy (Mac IS on, stack broken).
FAILS=$(( $(cat "$STATE" 2>/dev/null || echo 0) + 1 ))
echo "$FAILS" > "$STATE"
DOWN_MIN=$(( FAILS * 5 ))

MSG="⚠️ Green Book is DOWN/unhealthy at $(TZ=Asia/Kolkata date '+%a %H:%M IST') — backend :3032 not responding or failed its startup check. Trades may be missed."
[ "$FAILS" -gt 1 ] && MSG="$MSG (still down after ~${DOWN_MIN} min, ${FAILS} checks)"

# The log records EVERY failure — throttling pages must not cost forensics.
echo "$(date '+%F %T') ALERT[#$FAILS]: $MSG" >> /tmp/greenbook-heartbeat.log

case "$FAILS" in
  1|3|6|12|24|48|96) PAGE=1 ;;
  *) PAGE=0 ;;
esac
[ "$PAGE" = "0" ] && exit 1

osascript -e "display notification \"$MSG\" with title \"Green Book\" sound name \"Basso\"" 2>/dev/null
[ -n "$ITB_NTFY_TOPIC" ] && curl -s -m 6 -H "Title: Green Book DOWN" -H "Priority: urgent" \
  -d "$MSG" "https://ntfy.sh/$ITB_NTFY_TOPIC" >/dev/null 2>&1
_wa "$MSG"
_tg "$MSG"
exit 1
