# Secrets — vault & rotation runbook

_Last updated 2026-07-14. Secrets are stored in the **macOS login Keychain**
(encrypted at rest), NOT in plaintext files._

## Where secrets live
- **Vault:** macOS login Keychain, service name `greenbook`.
  - `quote_db_password` — beta instrument DB (aryad's `ARYA_MASTER_MYSQL`).
  - `llm_gateway_key` — OpenAI key (judge/analyst).
- **Loaded by:** `ops/load-secrets.sh` (sourced by the launchd supervisor plist
  and before any manual restart) exports them into the environment; the backend
  also falls back to the Keychain in `config/config_loader.py`.
- `ops/local.env` no longer holds these secrets (only non-secret flags remain).
- `ops/local.env.example` is the shareable template (placeholders only).

## ⚠️ These credentials are COMPROMISED — rotate them
The beta DB password and OpenAI key were previously hardcoded in `reference/`
Java configs, `.claude/settings.local.json`, and are in git history + older
backup zips. **Deleting them from files is not enough — rotate at the source so
the leaked values become useless.** This is the real fix.

### Rotate the beta DB password
1. On the beta MySQL server, change the `quote_reader` password:
   `ALTER USER 'quote_reader'@'%' IDENTIFIED BY '<newpassword>'; FLUSH PRIVILEGES;`
2. Store it in the vault: `ops/vault-setup.sh quote_db_password '<newpassword>'`
3. Restart: `launchctl kickstart -k gui/$(id -u)/com.greenbook.supervisor`
   (or kill the services; the supervisor respawns them with the new secret).
4. Verify: `tail /tmp/aryad.log` shows `loaded segment ... rows=` (no 1045).

### Rotate the OpenAI key
1. In the OpenAI dashboard: revoke the old key, create a new one.
2. `ops/vault-setup.sh llm_gateway_key 'sk-...NEWKEY...'`
3. Restart (as above). Verify: `curl -s localhost:3032/api/health | jq .startup`
   shows `llm_judge` configured.

## Manage the vault
- Store/update a secret: `ops/vault-setup.sh <account> <value>`
- Re-import both from local.env (first-time): `ops/vault-setup.sh`
- Read (length check, never print): `security find-generic-password -s greenbook -a llm_gateway_key -w | wc -c`
- Delete: `security delete-generic-password -s greenbook -a <account>`

## Rules
- **Never** put a secret back into a tracked/plaintext file. `.gitignore` covers
  `local.env`, `.env*`, `.claude`; shared zips exclude secrets, `.git`, and
  `reference/`. Verify a share with:
  `zipgrep -l 'sk-proj-' file.zip; zipgrep -l '<db-pw>' file.zip` (want no hits).
- The macOS user account is the security boundary — anyone with the Mac unlocked
  can read the Keychain. For production/multi-user, move to a real secrets
  manager (SOPS+age, Doppler, Vault) and a non-laptop host.
