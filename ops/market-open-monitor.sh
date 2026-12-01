#!/usr/bin/env bash
# Market-open monitor: wait for the feed to go live, run the arya⇄feed and arya⇄quote-API field
# validations, and track feed disconnections / reconnections / ingest gaps through the open window.
set -uo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"
source ops/local.env 2>/dev/null || true
OUT=/tmp/market-validation.log
ALOG=/tmp/aryad-feed.log
: > "$OUT"

m(){ curl -s localhost:9090/metrics 2>/dev/null | grep -m1 "$1" | awk '{print $2}'; }
say(){ echo "[$(date '+%H:%M:%S')] $*" | tee -a "$OUT"; }

prev=$(m '^arya_updates_total{kind="updated"}'); prev=${prev:-0}
disc0=$(grep -c "feed disconnected" "$ALOG" 2>/dev/null || echo 0)
idle0=$(grep -c "feed idle" "$ALOG" 2>/dev/null || echo 0)
maxgap=0; gap=0; live=0

say "monitor start — waiting for feed to go live (commodities ~09:00 IST). baseline disconnects=$disc0 idle=$idle0"

# ---- Phase A: wait for the feed to start streaming (rate jump) ----
for i in $(seq 1 200); do          # up to ~50 min
  sleep 15
  now=$(m '^arya_updates_total{kind="updated"}'); now=${now:-$prev}
  rate=$((now - prev)); prev=$now
  stale=$(m '^arya_feed_staleness_seconds_max')
  disc=$(grep -c "feed disconnected" "$ALOG" 2>/dev/null || echo 0)
  idle=$(grep -c "feed idle" "$ALOG" 2>/dev/null || echo 0)
  say "ingest=${rate}/15s staleness=${stale} reconnects=$((disc-disc0)) idle-timeouts=$((idle-idle0))"
  if [ "$rate" -gt 2000 ]; then live=1; break; fi
done

if [ "$live" = "0" ]; then
  say "feed never went live within the window (market closed / holiday / feed down). stopping."
  exit 0
fi

# ---- Phase B: run the field validations ----
say "*** FEED LIVE *** running validations"
{
  echo; echo "################ arya vs STREAMER FEED — 500 MFO, all fields ################"
} >> "$OUT"
python3 ops/compare-feed.py 500 >> "$OUT" 2>&1

# collect currently-active symbols across all segments for the quote-API check
python3 - > /tmp/mon_syms.txt 2>/dev/null <<'PY'
import socket,time,re
from collections import Counter,defaultdict
try:
    s=socket.create_connection(('127.0.0.1',11002),timeout=10); s.settimeout(15)
except Exception: raise SystemExit
buf=b''; t=time.time()
while time.time()-t<15:
    try: b=s.recv(65536)
    except Exception: break
    if not b: break
    buf+=b
s.close()
byseg=defaultdict(Counter)
for i in range(len(buf)//599):
    mm=re.search(rb'(-?[0-9]{1,7})_([A-Z]{3})',buf[i*599:i*599+40])
    if mm: byseg[mm.group(2).decode()][mm.group().decode()]+=1
for seg,n in {'NFO':120,'NSE':80,'BSE':60,'MFO':80,'BFO':60,'CDS':20}.items():
    for sym,_ in byseg[seg].most_common(n): print(sym)
PY
{
  echo; echo "################ arya vs QUOTE API — $(wc -l < /tmp/mon_syms.txt) active symbols, all segments ################"
} >> "$OUT"
python3 ops/verify-vs-prod.py $(cat /tmp/mon_syms.txt | tr '\n' ' ') >> "$OUT" 2>&1

prev=$(m '^arya_updates_total{kind="updated"}'); prev=${prev:-0}
say "validations complete — monitoring feed stability for ~15 min…"

# ---- Phase C: watch for disconnections / ingest gaps ----
for j in $(seq 1 60); do            # ~15 min
  sleep 15
  now=$(m '^arya_updates_total{kind="updated"}'); now=${now:-$prev}
  rate=$((now - prev)); prev=$now
  if [ "$rate" -lt 50 ]; then gap=$((gap+15)); [ "$gap" -gt "$maxgap" ] && maxgap=$gap; else gap=0; fi
  disc=$(grep -c "feed disconnected" "$ALOG" 2>/dev/null || echo 0)
  idle=$(grep -c "feed idle" "$ALOG" 2>/dev/null || echo 0)
  say "ingest=${rate}/15s reconnects=$((disc-disc0)) idle-timeouts=$((idle-idle0)) cur-gap=${gap}s"
done

disc=$(grep -c "feed disconnected" "$ALOG" 2>/dev/null || echo 0)
idle=$(grep -c "feed idle" "$ALOG" 2>/dev/null || echo 0)
say "================ MONITOR COMPLETE ================"
say "disconnections=$((disc-disc0))  idle-timeout-reconnects=$((idle-idle0))  longest-ingest-gap=${maxgap}s"
