#!/usr/bin/env bash
# Smoke test for the payments-v1 runtime.
#
#   runtime/smoke.sh <artifact_dir>
#
# Brings the stack up under a unique project name, waits for postgres, fake-gateway, and
# chaos-transport to be healthy, performs one authorize+capture against fake-gateway and one
# delivery through chaos-transport to a running subscriber (if any), prints PASS or FAIL, and always
# tears the stack down (containers, volumes, and the project's image).
set -euo pipefail

if [[ $# -ne 1 || ! -d "$1" ]]; then
  echo "usage: $0 <artifact_dir>" >&2
  exit 2
fi

ARTIFACT_DIR="$(cd "$1" && pwd)"
export ARTIFACT_DIR
RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="payments-v1-smoke-$$-$(date +%s)"
WAIT_S="${SMOKE_WAIT_S:-180}"

dc() { docker compose -f "$RUNTIME_DIR/compose.yaml" -p "$PROJECT" "$@"; }

result=FAIL
reason="unknown"
teardown() {
  dc down -v --remove-orphans --rmi local >/dev/null 2>&1 || true
  if [[ "$result" == PASS ]]; then
    echo "PASS"
  else
    echo "FAIL: $reason"
    exit 1
  fi
}
trap teardown EXIT

echo "project: $PROJECT"
echo "artifact: $ARTIFACT_DIR"

reason="build or start failed"
dc up --build --detach

health() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$(dc ps -aq "$1")" 2>/dev/null || echo missing; }

reason="postgres, fake-gateway, or chaos-transport not healthy within ${WAIT_S}s"
deadline=$((SECONDS + WAIT_S))
for svc in postgres fake-gateway chaos-transport; do
  until [[ "$(health "$svc")" == healthy ]]; do
    (( SECONDS < deadline )) || exit 1
    sleep 1
  done
  echo "healthy: $svc"
done

GW="http://$(dc port fake-gateway 8090)"
TR="http://$(dc port chaos-transport 8091)"
echo "fake-gateway: $GW  chaos-transport: $TR"

json_field() { sed -n "s/.*\"$1\":\"\\([^\"]*\\)\".*/\\1/p"; }

reason="fake-gateway authorize failed"
ORDER="smoke-$PROJECT"
auth=$(curl -sf -X POST "$GW/authorizations" -H 'content-type: application/json' \
  -H "idempotency-key: smoke-auth-$ORDER" \
  -d "{\"order_id\":\"$ORDER\",\"amount_minor\":1999,\"currency\":\"EUR\"}")
auth_id=$(printf '%s' "$auth" | json_field authorization_id)
[[ -n "$auth_id" ]] || exit 1

reason="fake-gateway capture failed"
cap=$(curl -sf -X POST "$GW/authorizations/$auth_id/capture" -H 'content-type: application/json' \
  -H "idempotency-key: smoke-capture-$ORDER" -d '{}')
[[ "$(printf '%s' "$cap" | json_field status)" == captured ]] || exit 1

reason="fake-gateway ledger does not show authorize+capture"
ledger=$(curl -sf "$GW/admin/ledger")
[[ "$ledger" == *'"kind":"authorize"'* && "$ledger" == *'"kind":"capture"'* ]] || exit 1
echo "gateway: authorize+capture recorded"

# Give subscribers (which may be unfinished skeletons) a short grace period to become healthy.
sub_deadline=$((SECONDS + ${SMOKE_SUBSCRIBER_WAIT_S:-30}))
until [[ "$(health order-service)" == healthy || "$(health payment-service)" == healthy || "$(health inventory-service)" == healthy ]]; do
  (( SECONDS < sub_deadline )) || break
  sleep 1
done

delivered="none (no healthy subscriber)"
for sub in order-service payment-service inventory-service; do
  [[ "$(health "$sub")" == healthy ]] || continue
  reason="delivery through chaos-transport to $sub failed"
  # OrderConfirmed for an unknown order: routed to nobody in the real system, so it is a no-op for
  # any subscriber. Any HTTP status other than 502/504 proves the transport reached it.
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$TR/deliver/$sub" -H 'content-type: application/json' \
    -d "{\"event_id\":\"00000000-0000-4000-8000-000000000001\",\"type\":\"OrderConfirmed\",\"key\":\"00000000-0000-4000-8000-000000000002\",\"producer\":\"order-service\",\"occurred_at\":\"2026-01-01T00:00:00.000Z\",\"payload\":{\"order_id\":\"00000000-0000-4000-8000-000000000002\"}}")
  [[ "$code" != 502 && "$code" != 504 && "$code" != 000 ]] || exit 1
  log=$(curl -sf "$TR/admin/log")
  [[ "$log" == *"\"subscriber\":\"$sub\""* ]] || exit 1
  delivered="$sub (status $code)"
  break
done
echo "transport: delivered to $delivered"

result=PASS
