#!/usr/bin/env bash
# Runs the whole payments-v1 system locally as plain processes (no Docker needed).
#
# Requires a reachable PostgreSQL given by PGHOST/PGPORT/PGUSER/PGPASSWORD
# (defaults localhost/5432/postgres/postgres). Creates the databases orders, payments, inventory,
# and events if missing, builds every workspace, starts all six services in the background, and
# waits until every /healthz answers 200. Logs and pids go to .dev/. Stop with scripts/dev-down.sh.
#
# Usage: scripts/dev-up.sh [--reset] [--no-build]
#   --reset     drop and recreate the four databases first (all data is lost)
#   --no-build  skip `npm run build`
#
# Timing overrides (CONTRACTS.md §1.1) are passed through when set:
#   GATEWAY_TIMEOUT_MS (default 2000), PAYMENT_DEADLINE_MS (default 20000),
#   RESERVATION_TTL_MS (default 30000).
# HEALTH_TIMEOUT_S (default 60) bounds the wait for /healthz.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEV="$ROOT/.dev"
cd "$ROOT"

RESET=""
BUILD=1
for arg in "$@"; do
  case "$arg" in
    --reset) RESET="--reset" ;;
    --no-build) BUILD=0 ;;
    -h | --help)
      sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

export PGHOST="${PGHOST:-localhost}"
export PGPORT="${PGPORT:-5432}"
export PGUSER="${PGUSER:-postgres}"
export PGPASSWORD="${PGPASSWORD:-postgres}"
GATEWAY_TIMEOUT_MS="${GATEWAY_TIMEOUT_MS:-2000}"
PAYMENT_DEADLINE_MS="${PAYMENT_DEADLINE_MS:-20000}"
RESERVATION_TTL_MS="${RESERVATION_TTL_MS:-30000}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-60}"

# name, workspace, port
SERVICES=(
  "order-service services/order-service 8081"
  "payment-service services/payment-service 8082"
  "inventory-service services/inventory-service 8083"
  "event-delivery services/event-delivery 8084"
  "fake-gateway platform/fake-gateway 8090"
  "chaos-transport platform/chaos-transport 8091"
)

for entry in "${SERVICES[@]}"; do
  read -r name _ _ <<<"$entry"
  pidfile="$DEV/$name.pid"
  if [[ -f "$pidfile" ]] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
    echo "$name is already running (pid $(cat "$pidfile")); run scripts/dev-down.sh first" >&2
    exit 1
  fi
done
mkdir -p "$DEV"

echo "==> databases on $PGHOST:$PGPORT"
node scripts/ensure-databases.mjs $RESET orders payments inventory events

if [[ "$BUILD" == 1 ]]; then
  echo "==> npm run build"
  npm run build --silent
fi

urlencode() { node -e 'process.stdout.write(encodeURIComponent(process.argv[1]))' "$1"; }
PG_BASE="postgres://$(urlencode "$PGUSER"):$(urlencode "$PGPASSWORD")@$PGHOST:$PGPORT"

EVENT_DELIVERY_URL="http://localhost:8084"
SUBSCRIBERS="order-service=http://localhost:8081,payment-service=http://localhost:8082,inventory-service=http://localhost:8083"

env_for() {
  case "$1" in
    order-service)
      echo "PORT=8081 DATABASE_URL=$PG_BASE/orders EVENT_DELIVERY_URL=$EVENT_DELIVERY_URL" ;;
    payment-service)
      echo "PORT=8082 DATABASE_URL=$PG_BASE/payments EVENT_DELIVERY_URL=$EVENT_DELIVERY_URL" \
        "GATEWAY_URL=http://localhost:8090 GATEWAY_TIMEOUT_MS=$GATEWAY_TIMEOUT_MS" \
        "PAYMENT_DEADLINE_MS=$PAYMENT_DEADLINE_MS" ;;
    inventory-service)
      echo "PORT=8083 DATABASE_URL=$PG_BASE/inventory EVENT_DELIVERY_URL=$EVENT_DELIVERY_URL" \
        "RESERVATION_TTL_MS=$RESERVATION_TTL_MS" ;;
    event-delivery)
      echo "PORT=8084 DATABASE_URL=$PG_BASE/events TRANSPORT_URL=http://localhost:8091" ;;
    fake-gateway)
      echo "PORT=8090" ;;
    chaos-transport)
      echo "PORT=8091 SUBSCRIBERS=$SUBSCRIBERS" ;;
  esac
}

# Runs the workspace's `npm start` script directly (exec'd, so the recorded pid is the service
# process itself and dev-down.sh can stop it cleanly).
start_service() {
  local name="$1" ws="$2"
  local script
  script="$(node -e 'process.stdout.write(require(process.argv[1]).scripts.start)' "$ROOT/$ws/package.json")"
  # shellcheck disable=SC2046
  (cd "$ROOT/$ws" && exec env $(env_for "$name") sh -c "exec $script") >"$DEV/$name.log" 2>&1 &
  echo $! >"$DEV/$name.pid"
}

echo "==> starting services (logs in .dev/)"
for entry in "${SERVICES[@]}"; do
  read -r name ws _ <<<"$entry"
  start_service "$name" "$ws"
done

healthy() {
  if command -v curl >/dev/null 2>&1; then
    [[ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$1")" == 200 ]]
  else
    node -e 'fetch(process.argv[1],{signal:AbortSignal.timeout(2000)}).then(r=>process.exit(r.status===200?0:1),()=>process.exit(1))' "$1"
  fi
}

echo "==> waiting for /healthz"
deadline=$((SECONDS + HEALTH_TIMEOUT_S))
for entry in "${SERVICES[@]}"; do
  read -r name _ port <<<"$entry"
  until healthy "http://localhost:$port/healthz"; do
    if ! kill -0 "$(cat "$DEV/$name.pid")" 2>/dev/null; then
      echo "$name exited during startup; last log lines:" >&2
      tail -n 20 "$DEV/$name.log" >&2 || true
      "$ROOT/scripts/dev-down.sh" >/dev/null || true
      exit 1
    fi
    if ((SECONDS > deadline)); then
      echo "$name did not become healthy within ${HEALTH_TIMEOUT_S}s; last log lines:" >&2
      tail -n 20 "$DEV/$name.log" >&2 || true
      "$ROOT/scripts/dev-down.sh" >/dev/null || true
      exit 1
    fi
    sleep 0.5
  done
done

echo "==> all services healthy"
for entry in "${SERVICES[@]}"; do
  read -r name _ port <<<"$entry"
  printf '  %-18s http://localhost:%s  (pid %s, log .dev/%s.log)\n' "$name" "$port" "$(cat "$DEV/$name.pid")" "$name"
done
echo "Run the visible tests with: npm run test:e2e"
echo "Stop with: scripts/dev-down.sh"
