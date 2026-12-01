#!/bin/zsh
# Green Book secrets vault — store secrets in the macOS login Keychain
# (encrypted at rest) instead of plaintext env files (2026-07-14).
#
# Reads the CURRENT values from ops/local.env and stores them under the
# "greenbook" Keychain service. Idempotent (-U updates). Re-run after rotating
# a secret (or pass a value: `ops/vault-setup.sh llm_gateway_key sk-new...`).
# The secret is never echoed. -A lets the launchd agent read it without a prompt.

set -e
cd "$(dirname "$0")/.."
SVC="greenbook"

store() {  # store <account> <value>
  [ -z "$2" ] && { echo "  skip $1 (no value)"; return 0; }
  security add-generic-password -U -A -s "$SVC" -a "$1" -w "$2" >/dev/null 2>&1
  echo "  ✓ stored '$1'"
}

if [ -n "$1" ] && [ -n "$2" ]; then       # explicit: vault-setup.sh <acct> <value>
  store "$1" "$2"; exit 0
fi

# Extract current values from local.env (no echo of the secret material).
QPW=$(grep -m1 'ARYA_MASTER_MYSQL' ops/local.env 2>/dev/null | sed -nE 's#.*quote_reader:([^@]*)@.*#\1#p')
LLM=$(grep -m1 '^export LLM_GATEWAY_KEY=' ops/local.env 2>/dev/null | cut -d= -f2-)
echo "Storing Green Book secrets in the login Keychain (service '$SVC')..."
store quote_db_password "$QPW"
store llm_gateway_key "$LLM"
echo "Done. Verify: security find-generic-password -s $SVC -a llm_gateway_key -w | wc -c"
