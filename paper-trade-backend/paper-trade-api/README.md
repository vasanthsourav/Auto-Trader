# india-trade-brain-backend (Python)

API server for India Trade Brain — paper-trade desk for Indian markets (NSE/BSE/NFO).

Stack matches **samco-team's reference convention** (`llm-gateway-api`):

- **Python 3.11+** (verified on 3.13)
- **FastAPI 0.115** + **uvicorn**
- **Pydantic 2.10** (YAML config validation)
- **SQLAlchemy 2.0 async** + **aiomysql** for the MySQL data layer
- **APScheduler** for cron, **websockets** + FastAPI WS for the live tick stream
- **OpenAI SDK** (used against the Samco Gemini gateway — Gemini-only, no Claude)
- **structlog** + **asgi-correlation-id** for request-traced logging
- Docker + docker-compose for local + prod

Frontend lives in a sibling repo: **paper-trade**.

## Layout

```
main.py                          ← thin entry: `from app.main import app`
config/
  config_context.py              ← singleton: env = APP_PROFILE, config = load_config(env)
  config_loader.py               ← YAML → Pydantic + env-var overlay
  models/config.py               ← Pydantic Config model
  dev.yaml | beta.yaml | prod.yaml
app/
  main.py                        ← create_app() factory + lifespan
  controllers/                   ← FastAPI routers (auth, profile, summary, …)
  services/                      ← business logic (paper_broker, gates, monitor, …)
  repositories/                  ← MySQL data access (corpus, positions, users)
  database/client.py             ← SQLAlchemy engine + AES-256-GCM helpers
  dependencies/auth.py           ← FastAPI deps (require_uid, require_profile)
  exceptions/                    ← AppError hierarchy + handlers
  middleware/ schemas/ utils/ providers/
sql_files/                       ← numbered migrations applied via docker-entrypoint-initdb.d
logs/                            ← runtime log dir (gitignored)
Dockerfile docker-compose.yml requirements.txt
```

## Quick start (local — Docker)

```bash
cat > .env <<'EOF'
DB_USER=itb
DB_PASSWORD=changeme
DB_NAME=india_trade_brain
DB_ENCRYPTION_KEY=dev-encryption-key-not-for-production
SESSION_SECRET=dev-cookie-secret-change-me
LLM_GATEWAY_KEY=
EOF

docker compose up -d
docker compose logs -f backend
```

## Quick start (local — bare Python)

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

mysql -u root -e "CREATE DATABASE india_trade_brain DEFAULT CHARACTER SET utf8mb4"
for f in sql_files/[0-9]*.sql; do mysql -u root india_trade_brain < "$f"; done

cat > .env.dev <<EOF
DB_PASSWORD=
SESSION_SECRET=$(openssl rand -hex 32)
DB_ENCRYPTION_KEY=$(openssl rand -hex 32)
LLM_GATEWAY_KEY=
EOF

APP_PROFILE=dev python main.py
# or:
APP_PROFILE=dev uvicorn app.main:app --host 127.0.0.1 --port 3031 --reload
```

Smoke-test: `curl http://localhost:3031/api/healthz`. The dashboard is served
from the same origin, so open `http://127.0.0.1:3031/` in a browser.

## Configuration — split between YAML (config) and `.env` (secrets)

Loaded by `config/config_context.py` based on `APP_PROFILE={dev|beta|prod}`:

```
config/<profile>.yaml      ← committed: ports, hosts, CORS, trading/LLM caps
.env                       ← shared secrets (gitignored, optional)
.env.<profile>             ← per-profile secrets (gitignored)
process env                ← orchestrator-injected — final word
```

**Required-secret validation** at boot:
- `dev`: nothing required (cookie auth + samco-session encryption crash on
  first use without `SESSION_SECRET` and `DB_ENCRYPTION_KEY`, so set them anyway).
- `beta`: `DB_PASSWORD`, `DB_ENCRYPTION_KEY`, `SESSION_SECRET`.
- `prod`: same plus `LLM_GATEWAY_KEY`.

### `.env.<profile>` schema (secrets only)

```bash
DB_USER=                   # MySQL RW user (provided by DB admin)
DB_PASSWORD=
DB_ENCRYPTION_KEY=         # 32-byte hex — `openssl rand -hex 32`
SESSION_SECRET=            # 32-byte hex — `openssl rand -hex 32`
LLM_GATEWAY_KEY=           # Samco gateway key
```

Production: do not ship `.env.<profile>` files. Inject via `--env-file`,
k8s Secret + envFrom, AWS Secrets Manager, or systemd `EnvironmentFile=`.

## Deploy (production)

```bash
docker build -t itb-backend:beta .
docker run -d \
  --name itb-backend \
  --restart always \
  -p 3031:3031 \
  -e APP_PROFILE=beta \
  --env-file /etc/itb/beta.env \
  -v itb_logs:/app/logs \
  itb-backend:beta
```

Beta wired to `dbpapertrade.example.invalid` (DB `india_trade_brain`); see `config/beta.yaml`.

## Migration progress (Node → Python)

| Phase | Status |
|---|---|
| 1. FastAPI skeleton + config + healthz | ✅ |
| 2. SQLAlchemy data layer + AES-256-GCM encryption | ✅ |
| 3. /api/auth + dependencies + samco_auth | ✅ |
| 4. gates / signals / bounce-detector / paper-broker / monitor / entry / EOD | ✅ |
| 5. APScheduler — pre-market, signal-gen, EOD squareoff, macro, canary | ✅ |
| 6. /api/* surface — profile, summary, positions, signals, trades, journal, calendar, P&L | ✅ |
| 7. Layered architecture — controllers/services/repositories + Pydantic config | ✅ |
| 8. Agent runner + WebSocket /stream + full bounce-detector + RSS news | _follow-up_ |
