#!/usr/bin/env bash
#
# bench.sh — measure arya's response time over a PERSISTENT connection, by human name.
# Emits a JSON line per run so you can diff against the legacy system's numbers.
#
#   ./ops/bench.sh quote   TCS         # GetQuote latency
#   ./ops/bench.sh related TCS  3000    # GetRelatedStocks, 3000 iterations
#   ./ops/bench.sh futures NIFTY        # GetFutureChain
#   ./ops/bench.sh chain   NIFTY        # GetOptionChain (nearest expiry)
#
# For real comparison metrics build in RELEASE (debug is ~5-10x slower):
#   ARYA_BENCH_RELEASE=1 ./ops/bench.sh quote TCS
set -uo pipefail
ARYA_DIR="${ARYA_DIR:-/path/to/home/Downloads/arya}"
source "$HOME/.cargo/env" 2>/dev/null || true
[ -f "$ARYA_DIR/ops/local.env" ] && source "$ARYA_DIR/ops/local.env"
GRPC="${GRPC:-http://127.0.0.1:50051}"
PROBE="$ARYA_DIR/target/debug/examples/mysql_probe"
REL=""; [ "${ARYA_BENCH_RELEASE:-0}" = "1" ] && REL="--release"

cmd="${1:-}"; name="${2:-}"; n="${3:-5000}"
[ -z "$cmd" ] || [ -z "$name" ] && { sed -n '3,14p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

resolve() {  # name -> token_exchange (NSE preferred); needs ARYA_MASTER_MYSQL
  : "${ARYA_MASTER_MYSQL:?set ARYA_MASTER_MYSQL (ops/local.env) to resolve names}"
  [ -x "$PROBE" ] || ( cd "$ARYA_DIR" && cargo build -q -p arya-loader --features mysql --example mysql_probe )
  ARYA_PROBE_SQL="SELECT SYMBOL FROM NSE_QUOTE WHERE SYMBOL_NAME='$1' OR TRADING_SYMBOL='$1' OR TRADING_SYMBOL='$1-EQ'
                  UNION ALL SELECT SYMBOL FROM BSE_QUOTE WHERE SYMBOL_NAME='$1' LIMIT 1" "$PROBE" 2>/dev/null | head -1
}

case "$cmd" in
  quote)    method=get_quote;              sym=$(resolve "$name") ;;
  related)  method=get_related_stocks;     sym=$(resolve "$name") ;;
  assoc)    method=get_associated_symbols; sym=$(resolve "$name") ;;
  futures)  method=get_future_chain;       sym="$name" ;;   # underlying is the name itself
  chain)    method=get_option_chain;       sym="$name" ;;
  *) echo "unknown: $cmd (use quote|related|assoc|futures|chain)"; exit 1 ;;
esac
[ -z "$sym" ] && { echo "could not resolve '$name'"; exit 1; }

echo ">> arya $method  $name → $sym   (n=$n, persistent connection${REL:+, release})"
( cd "$ARYA_DIR" && cargo run -q $REL -p arya-grpc --example bench_client -- "$GRPC" "$method" "$sym" "$n" )
