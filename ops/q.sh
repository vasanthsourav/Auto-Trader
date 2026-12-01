#!/usr/bin/env bash
#
# q.sh — query arya by HUMAN name (resolves name → the token_exchange symbol key, then calls gRPC).
#
#   ./ops/q.sh quote    TCS        # the quote for TCS
#   ./ops/q.sh related  TCS        # TCS's sector peers (related stocks)
#   ./ops/q.sh assoc    TCS        # TCS's cross-exchange twin (same ISIN)
#   ./ops/q.sh futures  NIFTY      # NIFTY future chain
#   ./ops/q.sh chain    NIFTY      # NIFTY option chain (nearest expiry; or pass expiry as 3rd arg)
#   ./ops/q.sh index    SENSEX     # index constituents (names with spaces ok: index "BSE IT")
#   ./ops/q.sh indexes             # list the available index names
#   ./ops/q.sh find     TCS        # just show the symbol key(s) for a name
#
# Note: index constituents load from MySQL (INDEX_DETAILS_NEW) — both NSE and BSE indexes are
# available (e.g. "Nifty 50", "BANKEX"). Use ./ops/q.sh indexes to list what's loaded.
# Equity commands (quote/related/assoc/find) need ARYA_MASTER_MYSQL set to resolve the name → key.
set -uo pipefail
source "$HOME/.cargo/env" 2>/dev/null || true
ARYA_DIR="${ARYA_DIR:-/path/to/home/Downloads/arya}"
# Auto-load local test config (DB endpoints) so you don't export them each session.
[ -f "$ARYA_DIR/ops/local.env" ] && source "$ARYA_DIR/ops/local.env"
GRPC="${GRPC:-localhost:50051}"
PROTO_DIR="$ARYA_DIR/crates/arya-grpc/proto"
PROBE="$ARYA_DIR/target/debug/examples/mysql_probe"

g() { grpcurl -plaintext -import-path "$PROTO_DIR" -proto arya.proto "$@" 2>/dev/null; }
sql() { ARYA_PROBE_SQL="$1" "$PROBE" 2>/dev/null; }
need_db() {
  if [ -z "${ARYA_MASTER_MYSQL:-}" ]; then
    echo "ARYA_MASTER_MYSQL is not set. Either:"
    echo "  • put it in ops/local.env (gitignored), or"
    echo "  • export ARYA_MASTER_MYSQL='mysql://user:pass@host:3306/quote_data'"
    exit 1
  fi
  [ -x "$PROBE" ] || ( cd "$ARYA_DIR" && cargo build -q -p arya-loader --features mysql --example mysql_probe )
}

# name → "SYMBOL\tTRADING_SYMBOL\tEXCHANGE", preferring NSE; matches symbol name or trading symbol.
resolve() {
  local name="$1"
  sql "SELECT SYMBOL, TRADING_SYMBOL, 'NSE' FROM NSE_QUOTE
         WHERE SYMBOL_NAME='$name' OR TRADING_SYMBOL='$name' OR TRADING_SYMBOL='$name-EQ'
       UNION ALL
       SELECT SYMBOL, TRADING_SYMBOL, 'BSE' FROM BSE_QUOTE
         WHERE SYMBOL_NAME='$name' OR TRADING_SYMBOL='$name'
       LIMIT 1" | head -1
}

cmd="${1:-}"; arg="${2:-}"
usage() { sed -n '3,17p' "$0" | sed 's/^# \{0,1\}//'; }
case "$cmd" in
  indexes|lists) ;;                                 # no argument needed
  "") usage; exit 1 ;;
  *) [ -z "$arg" ] && { usage; exit 1; } ;;
esac

case "$cmd" in
  find)
    need_db
    echo "symbol keys for '$arg':"
    sql "SELECT SYMBOL, TRADING_SYMBOL, SYMBOL_NAME, 'NSE' FROM NSE_QUOTE WHERE SYMBOL_NAME='$arg' OR TRADING_SYMBOL LIKE '$arg%'
         UNION ALL SELECT SYMBOL, TRADING_SYMBOL, SYMBOL_NAME, 'BSE' FROM BSE_QUOTE WHERE SYMBOL_NAME='$arg' OR TRADING_SYMBOL LIKE '$arg%'
         LIMIT 10" | awk -F'\t' '{printf "  %-12s %-14s %-14s %s\n",$1,$2,$3,$4}'
    ;;
  quote|related|assoc)
    need_db
    row=$(resolve "$arg"); sym="${row%%$'\t'*}"
    [ -z "$sym" ] && { echo "no symbol found for '$arg'"; exit 1; }
    echo "resolved '$arg' → $sym"
    case "$cmd" in
      quote)
        g -d "{\"symbol\":\"$sym\"}" "$GRPC" arya.v1.QuoteService/GetQuote | python3 -c "
import sys,json; d=json.load(sys.stdin); a=d.get('attrs',{})
print(f\"  {d['symbol']}  {d.get('name','')}\")
print(f\"  last={d.get('last')}  chg%={d.get('changePercent')}  ISIN={a.get('ISIN','-')}  sector={a.get('SECTOR','-')}\")" ;;
      related)
        g -d "{\"symbol\":\"$sym\"}" "$GRPC" arya.v1.QuoteService/GetRelatedStocks | python3 -c "
import sys,json; qs=json.load(sys.stdin).get('quotes',[])
print(f'  {len(qs)} related stocks (sector peers):')
for q in qs:
    a=q.get('attrs',{}); print(f\"    {q['symbol']:<12} {a.get('TRADING_SYMBOL','?'):<14} {q.get('exchange'):<4} last={q.get('last','-')}\")" ;;
      assoc)
        g -d "{\"symbol\":\"$sym\"}" "$GRPC" arya.v1.QuoteService/GetAssociatedSymbols | python3 -c "
import sys,json
for x in json.load(sys.stdin).get('associated',[]) or [('—',)]:
    print(f\"    {x.get('symbol')}  {x.get('tradingSymbol')}  ({x.get('exchange')})\" if isinstance(x,dict) else '    (no cross-exchange twin)')" ;;
    esac ;;
  futures)
    g -d "{\"underlying\":\"$arg\"}" "$GRPC" arya.v1.QuoteService/GetFutureChain | python3 -c "
import sys,json; d=json.load(sys.stdin); fs=d.get('futures',[])
print(f\"  {arg} future chain ({d.get('exchange')}): {len(fs)} contracts\")
for f in fs: print(f\"    {f['symbol']:<12} expiry={f.get('expiry')}  last={f.get('last','-')}\")" 2>/dev/null || echo "  no futures for $arg" ;;
  chain)
    expiry="${3:-}"
    if [ -z "$expiry" ]; then
      need_db
      expiry=$(sql "SELECT EXPIRY_IN_SECONDS FROM NFO_QUOTE WHERE BASE_SYMBOL='$arg' AND OPTION_TYPE='CE' AND EXPIRY_IN_SECONDS<>'' ORDER BY EXPIRY_IN_SECONDS LIMIT 1" | head -1)
    fi
    g -d "{\"underlying\":\"$arg\",\"expiry\":$expiry}" "$GRPC" arya.v1.QuoteService/GetOptionChain | python3 -c "
import sys,json; r=json.load(sys.stdin).get('rows',[])
print(f\"  {arg} option chain @ expiry $expiry: {len(r)} strikes\")
for row in r[:6]:
    ce=row.get('ce',{}); pe=row.get('pe',{})
    print(f\"    strike {row['strike']:<9} CE last={ce.get('last','-'):<8} PE last={pe.get('last','-')}\")" 2>/dev/null || echo "  no chain for $arg" ;;
  indexes|lists)
    echo "available index constituents (beta has BSE only; NSE indexes like 'NIFTY 50' aren't loaded):"
    for ix in ALLCAP AUTO BANKEX BASMTR "BSE CD" "BSE CG" "BSE HC" "BSE IT" BSEFMC BSEIPO BSEPSU \
              CARBON CDGS GREENX LRGCAP METAL MIDSEL OILGAS POWER REALTY SENSEX SMEIPO SMLSEL \
              SNSX50 SNXT50 TECK; do
      n=$(g -d "{\"list\":\"$ix\"}" "$GRPC" arya.v1.QuoteService/GetNamedList | python3 -c "import sys,json;print(len(json.load(sys.stdin).get('quotes',[])))" 2>/dev/null || echo 0)
      [ "${n:-0}" -gt 0 ] && printf "  %-10s %s members\n" "$ix" "$n"
    done ;;
  index)
    # index names can contain spaces ("BSE IT"); take everything after the command, upper-cased.
    name=$(echo "${*:2}" | tr '[:lower:]' '[:upper:]')
    g -d "{\"list\":\"$name\"}" "$GRPC" arya.v1.QuoteService/GetNamedList | python3 -c "
import sys,json; qs=json.load(sys.stdin).get('quotes',[])
print(f'  $name constituents: {len(qs)} members')
for q in qs[:20]:
    print(f\"    {q['symbol']:<12} {q.get('attrs',{}).get('TRADING_SYMBOL','?')}\")" 2>/dev/null
    g -d "{\"list\":\"$name\"}" "$GRPC" arya.v1.QuoteService/GetNamedList | grep -q quotes || echo "  no index '$name' — run './ops/q.sh indexes' to see available ones" ;;
  *) echo "unknown command '$cmd' — try: quote related assoc futures chain index indexes find"; exit 1 ;;
esac
