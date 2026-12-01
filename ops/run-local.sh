#!/usr/bin/env bash
#
# run-local.sh — ONE command to bring the whole Green Book stack up locally.
#
#   ./ops/run-local.sh            # preflight → bootstrap → start → wait healthy
#   ./ops/run-local.sh stop       # stop what this script started
#   ./ops/run-local.sh status     # what is listening right now
#
# Three tiers, started in dependency order:
#
#   aryad (Rust engine)      :50051 gRPC   :9090 /metrics /healthz /readyz
#   paper-trade-api (FastAPI) :3032        /api/healthz
#   trade-terminal (Vite)     :3000        proxies /itb → :3032
#
# The frontend port is vite.config.ts's 3000 by default, overridable:
#   FE_PORT=3100 ./ops/run-local.sh      (strictPort is on, so it must be free)
#
# Idempotent. A port already listening is REUSED, not restarted — so running
# this twice is safe, and it will not fight a stack the supervisor is running.
#
# aryad runs on its SYNTHETIC universe unless ARYA_MASTER_MYSQL is exported in
# your shell. The real feed needs the quote_data DSN; see ops/local.env.example.
#
# The self-healing path (auto-restart + alerts) is ops/supervisor.py under
# com.greenbook.supervisor.plist. This script is the manual, foreground path.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
API="$ROOT/paper-trade-backend/paper-trade-api"
FRONTEND="$ROOT/trade-terminal"

# Same log paths the supervisor uses, so its tooling keeps working.
LOG_ARYAD=/tmp/aryad.log
LOG_API=/tmp/ptapi.log
LOG_FE=/tmp/frontend.log
PIDDIR=/tmp

# Shared dev token. The backend reads ITB_SERVICE_TOKEN from its env; the vite
# proxy reads the SAME env var first. Both must see one value or every /itb
# call 401s (incident 2026-07-06, see vite.config.ts).
ITB_SERVICE_TOKEN="${ITB_SERVICE_TOKEN:-devtoken}"
export ITB_SERVICE_TOKEN

MYSQL_BIN="${MYSQL_BIN:-/opt/homebrew/opt/mysql@8.4/bin/mysql}"

# Docker Desktop does not always symlink its CLI onto PATH. Fall back to the
# binary inside the app bundle so the DB step works whether or not `docker` is
# linked.
DOCKER="${DOCKER:-$(command -v docker || true)}"
[ -n "$DOCKER" ] || DOCKER=/Applications/Docker.app/Contents/Resources/bin/docker

# vite.config.ts sets 3000 with strictPort. FE_PORT overrides it via the CLI
# flag, which wins over the config file — needed when another local project
# already owns 3000.
FE_PORT="${FE_PORT:-3000}"

red()  { printf '\033[31m%s\033[0m\n' "$*" >&2; }
ok()   { printf '  \033[32mok\033[0m   %s\n' "$*"; }
info() { printf '  \033[36m··\033[0m   %s\n' "$*"; }
die()  { red "FAIL: $*"; exit 1; }

listening() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

port_pid() { lsof -nP -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -1; }

# Is the process holding $1 one of OURS? A port being busy is not the same as
# our service being up — 3000 and 5173 are routinely taken by other local
# projects, and "reuse whatever is listening" would silently point the browser
# at someone else's app. Compare the holder's working directory to $ROOT.
port_owner_is_ours() {
  local pid cwd
  pid="$(port_pid "$1")"; [ -n "$pid" ] || return 1
  cwd="$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | grep '^n' | head -1 | cut -c2-)"
  [ -n "$cwd" ] && case "$cwd" in "$ROOT"|"$ROOT"/*) return 0 ;; esac
  return 1
}

port_holder_desc() {
  local pid; pid="$(port_pid "$1")"; [ -n "$pid" ] || { echo "(none)"; return; }
  echo "pid $pid: $(ps -o command= -p "$pid" 2>/dev/null | cut -c1-90)"
}

# ── stop / status ──────────────────────────────────────────────────────────

stop_all() {
  local names=(frontend ptapi aryad) ports=("$FE_PORT" 3032 50051) i pidfile pid
  for i in 0 1 2; do
    local name="${names[$i]}" port="${ports[$i]}"
    pidfile="$PIDDIR/greenbook-$name.pid"
    pid=""
    [ -f "$pidfile" ] && pid="$(cat "$pidfile")"
    # Fall back to the port's holder, but ONLY if it belongs to this repo —
    # so `stop` can clean up a stack started by hand, and never kills a
    # neighbouring project that happens to sit on the same port.
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
      if port_owner_is_ours "$port"; then
        pid="$(port_pid "$port")"
      else
        info "$name: not running"
        rm -f "$pidfile"
        continue
      fi
    fi
    # `npm run dev` spawns vite as a child — reap children first, then the
    # parent, or vite keeps port 3000 after npm exits.
    pkill -TERM -P "$pid" 2>/dev/null || true
    kill -TERM "$pid" 2>/dev/null || true
    # npm's child chain is npm → sh → node(vite): killing npm's direct children
    # orphans vite, which keeps the port. Sweep the port itself, still guarded
    # by the ownership check so a neighbouring project is never touched.
    if port_owner_is_ours "$port"; then
      kill -TERM "$(port_pid "$port")" 2>/dev/null || true
    fi
    ok "$name stopped (pid $pid)"
    rm -f "$pidfile"
  done
}

show_status() {
  for spec in "aryad gRPC:50051" "aryad metrics:9090" "backend:3032" "frontend:$FE_PORT"; do
    port="${spec##*:}"; label="${spec%:*}"
    if ! listening "$port"; then
      info "$label ($port) down"
    elif port_owner_is_ours "$port"; then
      ok "$label ($port) listening"
    else
      red "  !!   $label ($port) held by a FOREIGN process — $(port_holder_desc "$port")"
    fi
  done
}

case "${1:-up}" in
  stop)   stop_all; exit 0 ;;
  status) show_status; exit 0 ;;
  up)     ;;
  *)      die "unknown command '${1}' (use: up | stop | status)" ;;
esac

# ── 1. preflight ───────────────────────────────────────────────────────────

echo "→ preflight"

if launchctl list 2>/dev/null | grep -q com.greenbook.supervisor; then
  red "com.greenbook.supervisor is loaded — it already manages this stack."
  red "Either let it run, or: launchctl unload ~/Library/LaunchAgents/com.greenbook.supervisor.plist"
  exit 1
fi

command -v cargo >/dev/null || die "cargo not found — install Rust (rustup.rs)"
ok "cargo $(cargo --version | awk '{print $2}')"

command -v node >/dev/null || die "node not found — need Node 20+"
node_major="$(node --version | sed 's/v\([0-9]*\).*/\1/')"
[ "$node_major" -ge 20 ] || die "node $(node --version) is too old — need 20+"
ok "node $(node --version)"

# The backend needs 3.11+; this box's default python3 is 3.10.
PY_BOOTSTRAP=""
for c in python3.13 python3.12 python3.11; do
  if command -v "$c" >/dev/null; then PY_BOOTSTRAP="$(command -v "$c")"; break; fi
done
[ -n "$PY_BOOTSTRAP" ] || die "no python3.11+ found — brew install python@3.12"
ok "python $("$PY_BOOTSTRAP" --version | awk '{print $2}') ($PY_BOOTSTRAP)"

# ── 2. bootstrap (idempotent; each step is a no-op once done) ───────────────

echo "→ bootstrap"

info "cargo build -p aryad (incremental)"
( cd "$ROOT" && cargo build -p aryad ) >/dev/null 2>&1 || die "cargo build failed — rerun: cd $ROOT && cargo build -p aryad"
ok "aryad binary at target/debug/aryad"

VENV_PY="$API/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  info "creating $API/.venv and installing requirements (first run, a few minutes)"
  "$PY_BOOTSTRAP" -m venv "$API/.venv"
  "$API/.venv/bin/pip" install --quiet --upgrade pip
  "$API/.venv/bin/pip" install --quiet -r "$API/requirements.txt" || die "pip install failed — see above"
fi
ok "backend venv ($("$VENV_PY" --version | awk '{print $2}'))"

# This network's gateway re-signs every TLS certificate with its own CA
# (CN=127.0.0.1, see ops/build-ca-bundle.sh). curl and the browser trust it
# via the login keychain; node does not, so npm install dies with
# SELF_SIGNED_CERT_IN_CHAIN. Export the CA for node rather than disabling
# verification — this stack sends broker passwords and tokens.
INSPECT_CA="$HOME/.greenbook/inspect-ca.pem"
CA_CN="${CA_CN:-127.0.0.1}"
if security find-certificate -a -c "$CA_CN" -p 2>/dev/null | grep -q "BEGIN CERTIFICATE"; then
  mkdir -p "$(dirname "$INSPECT_CA")"
  security find-certificate -a -c "$CA_CN" -p > "$INSPECT_CA"
  export NODE_EXTRA_CA_CERTS="$INSPECT_CA"
  info "TLS inspection CA (CN=$CA_CN) exported for node"
fi

if [ ! -d "$FRONTEND/node_modules" ]; then
  info "npm install in trade-terminal (first run)"
  ( cd "$FRONTEND" && { npm ci 2>/dev/null || npm install; } ) >/dev/null \
    || die "npm install failed — if SELF_SIGNED_CERT_IN_CHAIN, the gateway CA was not found in the login keychain"
fi
ok "frontend node_modules"

# ── 3. secrets — created once, NEVER overwritten ───────────────────────────
#
# Regenerating DB_ENCRYPTION_KEY makes every already-encrypted row unreadable.
# That is why this only ever writes the file when it does not exist.

if [ ! -f "$API/.env.dev" ]; then
  info "creating $API/.env.dev (gitignored)"
  cat > "$API/.env.dev" <<EOF
# Generated by ops/run-local.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ).
# Do NOT regenerate DB_ENCRYPTION_KEY — existing encrypted rows become unreadable.
DB_HOST=127.0.0.1
DB_PORT=3307
DB_USER=itb
DB_PASSWORD=$(openssl rand -hex 16)
DB_NAME=india_trade_brain
SESSION_SECRET=$(openssl rand -hex 32)
DB_ENCRYPTION_KEY=$(openssl rand -hex 32)
LLM_GATEWAY_KEY=
ITB_SERVICE_TOKEN=$ITB_SERVICE_TOKEN
EOF
  chmod 600 "$API/.env.dev"
fi
ok "backend .env.dev"

# ops/local.env is deliberately NOT created from the template. The template's
# ARYA_MASTER_MYSQL is a placeholder DSN, and supervisor.py overlays that file
# onto aryad's environment — a placeholder DSN makes the default (no `mysql`
# feature) build fail to load the master and crash-loop. main.py returns early
# when the file is absent, and live execution already defaults to OFF in code
# (app/live_execution/__init__.py). Copy it yourself when you have real values.
if [ -f "$ROOT/ops/local.env" ]; then
  ok "ops/local.env present (yours)"
else
  info "ops/local.env absent — fine; aryad stays synthetic, live execution off"
fi

# ── 4. database — MySQL 8.0 in Docker ──────────────────────────────────────
#
# Runs its OWN mysql container (itb-mysql) rather than the host's mysqld, so the
# unknown host-root password stops mattering. The container creates the `itb`
# user + password and the `india_trade_brain` database from the values in
# .env.dev on first boot, into the named volume `greenbook_mysql`.
#
# NOT the committed docker-compose.yml: that pins mysql:5.7 (no arm64 image),
# maps 3306 (taken by the host mysqld), and mounts sql_files/ as initdb — which
# is all ALTER TABLE and crash-loops on an empty DB. `docker run` avoids all of
# it. Host port is 3307 (3306 is the host mysqld), bound to loopback only.
#
# SCHEMA GAP: the container makes an EMPTY database. sql_files/ starts at 005 and
# is only ALTERs; the base tables (users, paper_positions, paper_trades,
# strategies, corpus_accounts — migrations 001-004) are in NEITHER the repo NOR
# the app code. So the backend boots and /api/healthz goes green, but any
# endpoint touching those tables 500s until a base dump is loaded. Load one with:
#   docker exec -i itb-mysql mysql -uitb -p<pw> india_trade_brain < base.sql
# then re-run to apply 005-009.

envdev() { grep -E "^$1=" "$API/.env.dev" 2>/dev/null | head -1 | cut -d= -f2-; }

DB_CONTAINER=itb-mysql
DB_VOLUME=greenbook_mysql

db_user="$(envdev DB_USER)"; db_user="${db_user:-itb}"
db_host="$(envdev DB_HOST)"; db_host="${db_host:-127.0.0.1}"
db_port="$(envdev DB_PORT)"; db_port="${db_port:-3307}"
db_name="$(envdev DB_NAME)"; db_name="${db_name:-india_trade_brain}"
db_pass="$(envdev DB_PASSWORD)"

DB_OK=0
if [ ! -x "$DOCKER" ] && ! command -v "$DOCKER" >/dev/null 2>&1; then
  red "  !!   docker CLI not found — cannot run the DB. Backend will be skipped."
elif ! "$DOCKER" info >/dev/null 2>&1; then
  red "  !!   Docker daemon not running — start Docker Desktop (open -a Docker)."
  red "       Backend will be skipped this run; rerun once Docker is up."
elif [ -n "$db_pass" ]; then
  if "$DOCKER" ps -q -f "name=^${DB_CONTAINER}$" | grep -q .; then
    info "$DB_CONTAINER already running"
  elif "$DOCKER" ps -aq -f "name=^${DB_CONTAINER}$" | grep -q .; then
    info "starting existing $DB_CONTAINER"
    "$DOCKER" start "$DB_CONTAINER" >/dev/null
  else
    info "creating $DB_CONTAINER (mysql:8.0 on 127.0.0.1:$db_port — first run pulls the image)"
    # Root password reuses the itb password: this is a local throwaway DB.
    "$DOCKER" run -d --name "$DB_CONTAINER" --restart unless-stopped \
      -p "127.0.0.1:${db_port}:3306" \
      -e MYSQL_ROOT_PASSWORD="$db_pass" \
      -e MYSQL_DATABASE="$db_name" \
      -e MYSQL_USER="$db_user" \
      -e MYSQL_PASSWORD="$db_pass" \
      -v "${DB_VOLUME}:/var/lib/mysql" \
      mysql:8.0 \
      --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci \
      >/dev/null || die "docker run failed for $DB_CONTAINER"
  fi

  # Wait until the itb user can actually open the database — NOT `mysqladmin
  # ping`. MySQL's entrypoint runs a temporary server while it creates the user
  # and database (initdb); ping answers "alive" during that phase, before itb
  # exists, so pinging races the init. Polling the real "USE db as itb" is the
  # only signal that means the backend can connect. First init can take ~40s.
  info "waiting for $DB_CONTAINER init (user + database)"
  i=0
  until "$DOCKER" exec "$DB_CONTAINER" mysql -u"$db_user" -p"$db_pass" \
        -e "USE \`$db_name\`" >/dev/null 2>&1; do
    i=$((i + 1))
    if [ "$i" -ge 90 ]; then
      red "  !!   $DB_CONTAINER: $db_user still cannot open $db_name after 90s"
      "$DOCKER" logs --tail 20 "$DB_CONTAINER" >&2
      break
    fi
    sleep 1
  done

  if "$DOCKER" exec "$DB_CONTAINER" mysql -u"$db_user" -p"$db_pass" \
       -e "USE \`$db_name\`" >/dev/null 2>&1; then
    DB_OK=1
    ok "mysql: $db_name reachable as $db_user on 127.0.0.1:$db_port (Docker)"
  else
    red "  !!   $DB_CONTAINER up but $db_user cannot open $db_name — see: docker logs $DB_CONTAINER"
  fi
else
  red "  !!   no DB_PASSWORD in .env.dev — cannot provision the DB."
fi

# Apply the schema once the DB is reachable. sql_files/000_base_schema.sql is a
# RECONSTRUCTED base (the repo shipped only migrations 005+; the base tables from
# 001-004 were absent). Ordered apply; 005+ ALTERs are tolerated when their
# column already exists (base includes some). A mysqldump of the real DB, loaded
# into the container, supersedes this. Idempotent: CREATE TABLE IF NOT EXISTS.
if [ "$DB_OK" -eq 1 ]; then
  applied=0
  for f in "$API"/sql_files/[0-9]*.sql; do
    [ -e "$f" ] || continue
    # `|| true`: grep exits 1 when it filters everything out (a clean apply),
    # which under `set -e` would kill the script on success.
    out="$("$DOCKER" exec -i "$DB_CONTAINER" mysql -u"$db_user" -p"$db_pass" "$db_name" \
             < "$f" 2>&1 | grep -v "Using a password" | grep -viE "Duplicate column|already exists" || true)"
    if [ -n "$out" ]; then
      red "  !!   $(basename "$f"): $out"
    else
      applied=$((applied + 1))
    fi
  done
  ntab="$("$DOCKER" exec "$DB_CONTAINER" mysql -u"$db_user" -p"$db_pass" -N -e \
    "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$db_name'" 2>/dev/null)"
  ok "schema applied ($applied files; $ntab tables). Regenerate base: python3 scripts/gen_base_schema.py"
fi

# ── 5. start (skip any port already listening) ─────────────────────────────

echo "→ start"

start_svc() { # name  port  log  workdir  command...
  local name="$1" port="$2" log="$3" wd="$4"; shift 4
  if listening "$port"; then
    if port_owner_is_ours "$port"; then
      ok "$name already listening on $port — reusing"
      return 0
    fi
    red "PORT CONFLICT: $port is held by something outside $ROOT"
    red "  $(port_holder_desc "$port")"
    red "  Stop it, or free the port, then rerun. ($name will NOT be started.)"
    return 1
  fi
  # No setsid on macOS — plain nohup, and `stop` reaps children via pkill -P.
  # `< /dev/null` matters: without it the child inherits this shell's stdin and
  # a caller that pipes this script (`run-local.sh | tail`) hangs forever
  # waiting on a pipe the backgrounded service still holds open.
  ( cd "$wd" && nohup "$@" < /dev/null > "$log" 2>&1 & echo $! > "$PIDDIR/greenbook-$name.pid" )
  info "$name started (pid $(cat "$PIDDIR/greenbook-$name.pid")) → $log"
}

ENGINE_UP=1; API_UP=0; FE_UP=1

start_svc aryad 50051 "$LOG_ARYAD" "$ROOT" ./target/debug/aryad || ENGINE_UP=0

if [ "$DB_OK" -eq 1 ]; then
  # main.py loads ops/local.env itself — do NOT source it here, or
  # ARYA_MASTER_MYSQL would leak into aryad and it stops being synthetic.
  API_UP=1
  start_svc ptapi 3032 "$LOG_API" "$API" env APP_PROFILE=dev "$VENV_PY" main.py || API_UP=0
else
  red "  !!   skipping backend — no database. Engine + frontend only."
fi

start_svc frontend "$FE_PORT" "$LOG_FE" "$FRONTEND" npm run dev -- --port "$FE_PORT" || FE_UP=0

# ── 6. wait for health, bounded ────────────────────────────────────────────

echo "→ health"

wait_for() { # label  url  log  timeout_s
  local label="$1" url="$2" log="$3" timeout="${4:-40}" i=0
  while [ "$i" -lt "$timeout" ]; do
    if curl -sf -o /dev/null --max-time 2 "$url"; then ok "$label → $url"; return 0; fi
    i=$((i + 1)); sleep 1
  done
  red "TIMEOUT after ${timeout}s: $label ($url). Last 20 lines of $log:"
  tail -20 "$log" >&2 || true
  return 1
}

rc=0
[ "$ENGINE_UP" -eq 1 ] && { wait_for "engine"   "http://127.0.0.1:9090/readyz"       "$LOG_ARYAD" 30 || rc=1; } || rc=1
[ "$API_UP"    -eq 1 ] && { wait_for "backend"  "http://127.0.0.1:3032/api/healthz"  "$LOG_API"   60 || rc=1; } || rc=1
[ "$FE_UP"     -eq 1 ] && { wait_for "frontend" "http://127.0.0.1:$FE_PORT/"         "$LOG_FE"    60 || rc=1; } || rc=1

echo
[ "$FE_UP"     -eq 1 ] && echo "  app        http://127.0.0.1:$FE_PORT"
[ "$API_UP"    -eq 1 ] && echo "  api        http://127.0.0.1:3032/api/healthz"
[ "$DB_OK"     -eq 1 ] && echo "  db         $DB_CONTAINER (mysql:8.0) on 127.0.0.1:$db_port"
[ "$ENGINE_UP" -eq 1 ] && {
  echo "  metrics    http://127.0.0.1:9090/metrics"
  echo "  grpc       127.0.0.1:50051"
  echo "             cargo run -q -p arya-grpc --example bench_client -- \\"
  echo "               http://127.0.0.1:50051 get_quote SYNEQ0_NSE 500"
}
[ "$rc" -ne 0 ] && red "  one or more services did NOT come up — see above."
echo
echo "  logs       tail -f $LOG_ARYAD $LOG_API $LOG_FE"
echo "  stop       $0 stop          (leaves the DB container running)"
[ "$DB_OK" -eq 1 ] && echo "  stop db    docker stop $DB_CONTAINER"

exit "$rc"
