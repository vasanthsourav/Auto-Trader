#!/bin/zsh
# Export Green Book secrets from the macOS Keychain into the environment
# (2026-07-14). Sourced BEFORE ops/local.env by the launchd plist and by manual
# restarts, so secrets live in the Keychain (encrypted at rest), not plaintext
# files. No-op for any secret not yet stored (run ops/vault-setup.sh first).
SVC="greenbook"
_kc() { security find-generic-password -s "$SVC" -a "$1" -w 2>/dev/null; }

__q=$(_kc quote_db_password)
[ -n "$__q" ] && export ARYA_MASTER_MYSQL="mysql://quote_reader:${__q}@127.0.0.1:3306/quote_data"
__l=$(_kc llm_gateway_key)
[ -n "$__l" ] && export LLM_GATEWAY_KEY="$__l"
# Telegram phone alerts (2026-11-17): supervisor, heartbeat and the backend's
# ops_alert all read this pair. Store with:
#   security add-generic-password -s greenbook -a telegram_bot_token -w
#   security add-generic-password -s greenbook -a telegram_chat_id -w
__t=$(_kc telegram_bot_token)
[ -n "$__t" ] && export ITB_TELEGRAM_BOT_TOKEN="$__t"
__c=$(_kc telegram_chat_id)
[ -n "$__c" ] && export ITB_TELEGRAM_CHAT_ID="$__c"
unset __q __l __t __c
