#!/usr/bin/env bash
# Stops the services started by scripts/dev-up.sh (SIGTERM, then SIGKILL after 10 s).
# Databases are left intact; use `scripts/dev-up.sh --reset` to start from empty databases.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEV="$ROOT/.dev"

shopt -s nullglob
pidfiles=("$DEV"/*.pid)
if ((${#pidfiles[@]} == 0)); then
  echo "nothing to stop"
  exit 0
fi

for pidfile in "${pidfiles[@]}"; do
  pid="$(cat "$pidfile")"
  if kill -0 "$pid" 2>/dev/null; then kill -TERM "$pid" 2>/dev/null || true; fi
done

deadline=$((SECONDS + 10))
for pidfile in "${pidfiles[@]}"; do
  name="$(basename "$pidfile" .pid)"
  pid="$(cat "$pidfile")"
  while kill -0 "$pid" 2>/dev/null && ((SECONDS < deadline)); do sleep 0.2; done
  if kill -0 "$pid" 2>/dev/null; then
    kill -KILL "$pid" 2>/dev/null || true
    echo "stopped $name (pid $pid, killed)"
  else
    echo "stopped $name"
  fi
  rm -f "$pidfile"
done
