#!/usr/bin/env bash
#
# showcase-features.sh — exercise every arya discovery feature over gRPC so the
# "arya — feature test metrics" Grafana dashboard populates, and print a PASS/FAIL summary.
#
# Assumes aryad is running on :50051 (e.g. warm-loaded from the beta master). Uses real beta symbols.
#
#   ./showcase-features.sh            # validate once, then drive sustained traffic (15 min) + open dashboard
#   ./showcase-features.sh --validate # one validation pass only
#
set -uo pipefail
ARYA_DIR="${ARYA_DIR:-/path/to/home/Downloads/arya}"
GRPC="${GRPC:-localhost:50051}"
PROTO_DIR="$ARYA_DIR/crates/arya-grpc/proto"
GRAFANA="${GRAFANA:-http://localhost:3001/d/arya-features/arya-feature-test-metrics?refresh=5s&from=now-15m&to=now}"

# Real beta symbols (token_exchange): RELIANCE=2885_NSE, BPCL=526_NSE, IOC=1624_NSE.
RELIANCE="2885_NSE"; NIFTY_EXPIRY="1779786000000"

g() { grpcurl -plaintext -import-path "$PROTO_DIR" -proto arya.proto "$@" 2>/dev/null; }

# feature | service-method | request-json | jq-ish count expression (python)
exercise_once() {
  printf "  %-22s %-8s %s\n" "FEATURE" "STATUS" "RESULT"
  printf "  %s\n" "------------------------------------------------------------"
  check "Quote"               GetQuote            "{\"symbol\":\"$RELIANCE\"}"                               "'1 quote' if d.get('symbol') else None"
  check "Batch Quotes"        GetQuotes           "{\"symbols\":[\"$RELIANCE\",\"526_NSE\",\"1624_NSE\"]}"  "str(len(d.get('quotes',[])))+' quotes'"
  check "Option Chain"        GetOptionChain      "{\"underlying\":\"NIFTY\",\"expiry\":$NIFTY_EXPIRY}"     "str(len(d.get('rows',[])))+' strikes'"
  check "Future Chain"        GetFutureChain      "{\"underlying\":\"NIFTY\"}"                               "str(len(d.get('futures',[])))+' futures ('+str(d.get('exchange',''))+')'"
  check "Associated Symbols"  GetAssociatedSymbols "{\"symbol\":\"$RELIANCE\"}"                              "str(len(d.get('associated',[])))+' linked'"
  check "Related Stocks"      GetRelatedStocks    "{\"symbol\":\"$RELIANCE\"}"                               "str(len(d.get('quotes',[])))+' sector peers'"
}

check() {
  local label="$1" method="$2" req="$3" pyexpr="$4"
  local out result
  out=$(g -d "$req" "$GRPC" "arya.v1.QuoteService/$method")
  result=$(printf '%s' "$out" | python3 -c "import sys,json
try:
    d=json.load(sys.stdin); r=($pyexpr)
    print('OK|'+str(r) if r else 'EMPTY|(no data)')
except Exception as e:
    print('FAIL|'+str(e)[:40])")
  local status="${result%%|*}" detail="${result#*|}"
  local mark="✓"; [ "$status" = "OK" ] || mark="✗"
  printf "  %-22s %s %-6s %s\n" "$label" "$mark" "$status" "$detail"
}

# A narrated walkthrough of the COMPONENT RELATIONSHIP GRAPH: one canonical object, many relationships.
relationships_demo() {
  echo "════════════════════════════════════════════════════════════════"
  echo " COMPONENT RELATIONSHIP GRAPH — one object, many relationships"
  echo "════════════════════════════════════════════════════════════════"
  echo " Each instrument is ONE object in memory; every relationship below holds a"
  echo " pointer to that same object (build once, refer in many places)."
  echo

  echo " ● COMPONENT: RELIANCE ($RELIANCE)"
  g -d "{\"symbol\":\"$RELIANCE\"}" "$GRPC" arya.v1.QuoteService/GetQuote | python3 -c "
import sys,json; d=json.load(sys.stdin); a=d.get('attrs',{})
print(f\"     quote: last={d.get('last')}  ISIN={a.get('ISIN','-')}  sector={a.get('SECTOR','-')}  name={d.get('name','')}\")"
  echo "   ├─ cross-exchange twin (same ISIN) → GetAssociatedSymbols"
  g -d "{\"symbol\":\"$RELIANCE\"}" "$GRPC" arya.v1.QuoteService/GetAssociatedSymbols | python3 -c "
import sys,json
for x in json.load(sys.stdin).get('associated',[]):
    print(f\"   │     {x.get('symbol')}  {x.get('tradingSymbol')}  ({x.get('exchange')})\")"
  echo "   └─ sector peers → GetRelatedStocks"
  g -d "{\"symbol\":\"$RELIANCE\"}" "$GRPC" arya.v1.QuoteService/GetRelatedStocks | python3 -c "
import sys,json; qs=json.load(sys.stdin).get('quotes',[])
names=[q.get('attrs',{}).get('TRADING_SYMBOL','?') for q in qs[:6]]
print(f\"         {len(qs)} peers: \"+', '.join(names)+(' …' if len(qs)>6 else ''))"
  echo

  echo " ● UNDERLYING: NIFTY  (anchors its derivative chains)"
  echo "   ├─ future chain → GetFutureChain"
  g -d "{\"underlying\":\"NIFTY\"}" "$GRPC" arya.v1.QuoteService/GetFutureChain | python3 -c "
import sys,json; d=json.load(sys.stdin); fs=d.get('futures',[])
print(f\"   │     {len(fs)} {d.get('exchange')} futures: \"+', '.join(f.get('symbol','') for f in fs))"
  echo "   └─ option chain → GetOptionChain"
  g -d "{\"underlying\":\"NIFTY\",\"expiry\":$NIFTY_EXPIRY}" "$GRPC" arya.v1.QuoteService/GetOptionChain | python3 -c "
import sys,json; r=json.load(sys.stdin).get('rows',[])
print(f\"         {len(r)} strikes (CE/PE ladder); e.g. strike {r[len(r)//2]['strike']} has CE+PE\" if r else '         (none)')"
  echo

  # Index → constituents: use the first loaded index list that has members.
  local idx members=""
  for idx in BANKEX AUTO BSEPSU BSEFMC ALLCAP SMEIPO; do
    members=$(g -d "{\"list\":\"$idx\"}" "$GRPC" arya.v1.QuoteService/GetNamedList | python3 -c "
import sys,json; qs=json.load(sys.stdin).get('quotes',[])
print(str(len(qs))+'|'+', '.join(q.get('attrs',{}).get('TRADING_SYMBOL','?') for q in qs[:6])) if qs else ''" 2>/dev/null)
    [ -n "$members" ] && break
  done
  echo " ● INDEX: $idx  (membership from MySQL INDEX_DETAILS_NEW)"
  echo "   └─ constituents → GetNamedList"
  echo "         ${members%%|*} members: ${members#*|} …"
  echo
  echo " KEY: the ONE RELIANCE object above is, at the same time, in its NSE segment, its"
  echo "      sector group, its ISIN pair, and any index list — all the same pointer."
  echo "      A single price tick updates every relationship at once (no rebuild, no copies)."
}

# Modes: --validate (feature PASS/FAIL only) · --relationships (relationship graph only)
#        --traffic (sustained traffic only) · default (features + relationships + dashboard + traffic)
if [[ "${1:-}" == "--relationships" ]]; then relationships_demo; exit 0; fi

if [[ "${1:-}" != "--traffic" ]]; then
  echo "════════════════════════════════════════════════════════════════"
  echo " arya — discovery feature validation  (gRPC $GRPC)"
  echo "════════════════════════════════════════════════════════════════"
  exercise_once
fi

if [[ "${1:-}" == "--validate" ]]; then exit 0; fi

# default run also narrates the relationship graph before driving traffic
if [[ "${1:-}" != "--traffic" ]]; then echo; relationships_demo; fi

echo
echo ">> driving sustained traffic across all features for 15 min (for the dashboard)…"
echo ">> open the dashboard:  $GRAFANA"
command -v open >/dev/null && open "$GRAFANA"

END=$((SECONDS+900))
while [ $SECONDS -lt $END ]; do
  g -d "{\"symbol\":\"$RELIANCE\"}"                              "$GRPC" arya.v1.QuoteService/GetQuote            >/dev/null
  g -d "{\"symbols\":[\"$RELIANCE\",\"526_NSE\",\"1624_NSE\"]}"  "$GRPC" arya.v1.QuoteService/GetQuotes           >/dev/null
  g -d "{\"underlying\":\"NIFTY\",\"expiry\":$NIFTY_EXPIRY}"     "$GRPC" arya.v1.QuoteService/GetOptionChain      >/dev/null
  g -d "{\"underlying\":\"NIFTY\"}"                              "$GRPC" arya.v1.QuoteService/GetFutureChain      >/dev/null
  g -d "{\"symbol\":\"$RELIANCE\"}"                              "$GRPC" arya.v1.QuoteService/GetAssociatedSymbols >/dev/null
  g -d "{\"symbol\":\"$RELIANCE\"}"                              "$GRPC" arya.v1.QuoteService/GetRelatedStocks    >/dev/null
done
echo ">> traffic window ended."
