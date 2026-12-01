#!/usr/bin/env bash
#
# demo.sh — ONE command to showcase arya to the team lead. Runs, in order:
#   STEP 1  Discovery feature validation  — every feature answered, PASS/FAIL table
#   STEP 2  Component relationship graph  — one object participating in every relationship
#   STEP 3  Entity cross-verification     — arya's in-memory entities == quote_data
#   STEP 4  Live feature-test dashboard   — opens Grafana + drives sustained traffic
#
# Prereqs (the script checks them):
#   - aryad running on :50051 / :9090, warm-loaded from the beta master, e.g.:
#       ARYA_MASTER_MYSQL='mysql://USER:PASSWORD@DB_HOST:3306/quote_data' \
#       cargo run -p aryad --features mysql
#     (index constituents load from the same DB — INDEX_DETAILS_NEW — no extra config)
#   - Grafana + Prometheus up (infra/docker-compose: prometheus + grafana)
#   - ARYA_MASTER_MYSQL exported (for the cross-verify SQL side)
#
#   ARYA_MASTER_MYSQL='mysql://…/quote_data' ./ops/demo.sh
#
set -uo pipefail
OPS="$(cd "$(dirname "$0")" && pwd)"
[ -f "$OPS/local.env" ] && source "$OPS/local.env"
GRPC="${GRPC:-localhost:50051}"
METRICS="${METRICS:-localhost:9090}"
GRAFANA="${GRAFANA:-http://localhost:3001/d/arya-features/arya-feature-test-metrics?refresh=5s&from=now-15m&to=now}"
: "${ARYA_MASTER_MYSQL:?set ARYA_MASTER_MYSQL (put it in ops/local.env, gitignored) for the cross-verify step}"

# ---- preflight ----------------------------------------------------------------------------------
echo "▶ preflight: checking aryad…"
if [[ "$(curl -s "$METRICS/readyz" 2>/dev/null)" != "ready" ]]; then
  echo "  ✗ aryad is not ready at $METRICS. Start it first, e.g.:"
  echo "      ARYA_MASTER_MYSQL='…' cargo run -p aryad --features mysql"
  exit 1
fi
ent=$(curl -s "$METRICS/metrics" | grep -oE 'arya_entities [0-9]+' | awk '{print $2}')
echo "  ✓ aryad ready — $ent instruments loaded in memory"
echo

echo "████████████████████████████████████████████████████████████████"
echo "  STEP 1 / 4 — DISCOVERY FEATURE VALIDATION"
echo "████████████████████████████████████████████████████████████████"
GRPC="$GRPC" "$OPS/showcase-features.sh" --validate

echo
echo "████████████████████████████████████████████████████████████████"
echo "  STEP 2 / 4 — COMPONENT RELATIONSHIP GRAPH"
echo "████████████████████████████████████████████████████████████████"
GRPC="$GRPC" "$OPS/showcase-features.sh" --relationships

echo
echo "████████████████████████████████████████████████████████████████"
echo "  STEP 3 / 4 — ENTITY CROSS-VERIFICATION  (arya ⇄ quote_data)"
echo "████████████████████████████████████████████████████████████████"
SAMPLE="${SAMPLE:-200}" "$OPS/cross-verify.sh"

echo
echo "████████████████████████████████████████████████████████████████"
echo "  STEP 4 / 4 — LIVE FEATURE-TEST DASHBOARD"
echo "████████████████████████████████████████████████████████████████"
echo "  opening: $GRAFANA"
echo "  driving sustained traffic across all features for 15 min — Ctrl-C to stop."
GRPC="$GRPC" GRAFANA="$GRAFANA" "$OPS/showcase-features.sh" --traffic
