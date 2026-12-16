#!/usr/bin/env bash
# Starts PostgreSQL, waits until it accepts connections, then execs the agent command.
#
# stdout is the agent's event stream: nothing here may write to it. Problems go to stderr.
# If the server does not start, the agent never runs and the exit code is 125, the code `docker run`
# uses when it cannot start a container, so the harness records an environment failure and not a
# failure of the agent.
set -euo pipefail

readonly STARTUP_FAILED=125
# On the /tmp tmpfs: outside /workspace, which is snapshotted, and gone with the container.
readonly DATA_DIR=/tmp/postgres/data
readonly LOG_FILE=/tmp/postgres/server.log
readonly START_TIMEOUT_S=60

fail() {
  {
    echo "payments-v1-entrypoint: $1; the agent command was not run"
    if [[ -s "$LOG_FILE" ]]; then
      echo "--- last lines of $LOG_FILE"
      tail -n 20 "$LOG_FILE"
    fi
  } >&2
  exit "$STARTUP_FAILED"
}

start_postgres() {
  mkdir -p "$(dirname "$DATA_DIR")" || fail "cannot create $(dirname "$DATA_DIR")"

  # initdb runs here, not in the image, because the data directory must belong to the sandbox's uid.
  initdb --pgdata="$DATA_DIR" --username="$PGUSER" --pwfile=<(printf '%s\n' "$PGPASSWORD") \
    --auth=scram-sha-256 --encoding=UTF8 --no-sync >&2 || fail "initdb failed"

  # max_wal_size bounds the server's share of the 1 GB /tmp (the default lets WAL alone reach 1 GB).
  cat >>"$DATA_DIR/postgresql.conf" <<CONF || fail "cannot write postgresql.conf"
listen_addresses = 'localhost'
port = $PGPORT
unix_socket_directories = '/tmp'
max_wal_size = 128MB
min_wal_size = 32MB
CONF

  pg_ctl --pgdata="$DATA_DIR" --log="$LOG_FILE" --wait --timeout="$START_TIMEOUT_S" start >&2 ||
    fail "PostgreSQL did not start"

  # Over TCP with the variables the agent gets, so a wrong address or password is caught here.
  psql --no-psqlrc --dbname=postgres --command='SELECT 1' >/dev/null ||
    fail "PostgreSQL does not accept connections on $PGHOST:$PGPORT"
}

start_postgres
exec "$@"
