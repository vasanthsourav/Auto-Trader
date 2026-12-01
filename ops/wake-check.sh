#!/bin/zsh
# Wake-guard agent (2026-07-14). Runs at 09:05 IST on trading days — AFTER the
# Mac auto-wakes (pmset) and the stack resumes. Three jobs:
#   1. Confirm the trading stack is up + healthy.
#   2. Ping the EXTERNAL dead-man's-switch (Healthchecks.io) — its absence is
#      what lets an off-Mac failure be detected: if this ping never arrives,
#      the external service WhatsApps the user "switch on your Mac".
#   3. Send a positive WhatsApp heartbeat (via CallMeBot) so the user also gets
#      an explicit "up and ready" each morning.
# All channels are best-effort; a missing env var just skips that channel.

cd "$(dirname "$0")/.." 2>/dev/null || exit 0
[ -f ops/local.env ] && { set -a; source ops/local.env; set +a; }

_wa() {  # WhatsApp via CallMeBot (free). Needs CALLMEBOT_PHONE + CALLMEBOT_APIKEY.
  [ -z "$CALLMEBOT_PHONE" ] && return
  local m; m=$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))" "$1" 2>/dev/null)
  curl -s -m 12 "https://api.callmebot.com/whatsapp.php?phone=${CALLMEBOT_PHONE}&text=${m}&apikey=${CALLMEBOT_APIKEY}" >/dev/null 2>&1
}

HEALTH=$(curl -s -m 8 http://127.0.0.1:3032/api/health 2>/dev/null)
OK=$(printf '%s' "$HEALTH" | python3 -c "import sys,json
try:
    d=json.load(sys.stdin); print('1' if d.get('ok') and (d.get('startup') or {}).get('ok',True) else '0')
except Exception: print('0')" 2>/dev/null)

STAMP=$(TZ=Asia/Kolkata date '+%H:%M IST')
if [ "$OK" = "1" ]; then
  # Dead-man's-switch success ping — external watchdog expects this daily.
  [ -n "$HEALTHCHECK_PING_URL" ] && curl -s -m 8 "$HEALTHCHECK_PING_URL" >/dev/null 2>&1
  _wa "✅ Green Book is UP for today ($STAMP). Reminder: re-login to Samco before 9:20 for live trading."
  osascript -e 'display notification "Up for the session — re-login to Samco" with title "Green Book"' 2>/dev/null
  echo "$(date '+%F %T') wake-check OK" >> /tmp/greenbook-wakecheck.log
else
  # The Mac IS on (this ran) but the stack is broken — alert directly, and do
  # NOT ping the dead-man's-switch (let the external watchdog also fire).
  _wa "⚠️ Green Book Mac is ON but the trading stack is DOWN/unhealthy ($STAMP). Fix it before 9:20."
  [ -n "$ITB_NTFY_TOPIC" ] && curl -s -m 8 -H "Priority: urgent" -d "stack unhealthy at wake-check" "https://ntfy.sh/$ITB_NTFY_TOPIC" >/dev/null 2>&1
  echo "$(date '+%F %T') wake-check UNHEALTHY" >> /tmp/greenbook-wakecheck.log
fi
