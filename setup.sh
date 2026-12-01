#!/bin/sh
# One-time setup: random secrets in .env, and your settings file.
set -e
cd "$(dirname "$0")"
rand() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
if [ ! -f .env ]; then
  umask 077
  cat > .env <<EOT
DB_PASSWORD=$(rand)
DB_ROOT_PASSWORD=$(rand)
SESSION_SECRET=$(rand)
DB_ENCRYPTION_KEY=$(rand)
EOT
  echo "created .env with random secrets (keep it; DB_ENCRYPTION_KEY decrypts stored broker keys)"
else
  echo ".env exists — leaving it"
fi
[ -f settings.env ] || { cp settings.example.env settings.env; echo "created settings.env — add your LLM key"; }
echo "next: docker compose up -d --build   then open http://localhost:8080"
