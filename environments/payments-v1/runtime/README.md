# payments-v1 runtime

Docker Compose stack that builds and runs the whole `payments-v1` system from an **artifact
directory**: a full copy of the environment repo (`repo/`) after agents changed it. The hidden
grader drives it; this directory never contains grading assets.

| File | Purpose |
|---|---|
| `compose.yaml` | `postgres` plus six node services from one app image |
| `Dockerfile` | Builds the app image (`node:22-slim`, `npm ci`, `npm run build`) |
| `postgres/init.sql` | Creates databases `orders`, `payments`, `inventory`, `events` |
| `smoke.sh` | End-to-end check of the stack itself (fakes, postgres, one delivery) |
| `agent/` | Sandbox image the agents work in; not part of the grading stack (see [Agent sandbox image](#agent-sandbox-image)) |

## Run

```sh
ARTIFACT_DIR=/abs/path/to/repo-copy \
  docker compose -f runtime/compose.yaml -p <project> up --build --wait
```

- `ARTIFACT_DIR` is required and must be absolute. It must hold the root `package.json`,
  `package-lock.json`, `tsconfig.base.json`, `services/*`, `platform/*`, and `tests/`.
- How the artifact reaches the build: the build context is `runtime/` itself (only the Dockerfile
  is sent, see `.dockerignore`) and the artifact is passed as the named BuildKit context `artifact`
  (`build.additional_contexts`). The Dockerfile copies it with `COPY --from=artifact`, excluding
  `.git`, every `node_modules`, and every `dist`, so host-built outputs never leak in. Outside
  compose: `docker build --build-context artifact=<dir> runtime/`.
- All six node services share one image per project, `weave-payments-v1-<project>:local`, built
  once. Building needs network access (npm registry); running does not.
- Each service runs `npm start -w <workspace>` under `init: true`, with `restart: "no"`: the grader
  alone decides when a service is killed or restarted.
- `--wait` returns once every service is healthy (`GET /healthz` for node services, `pg_isready`
  over TCP for postgres). A service that never becomes healthy (for example an unfinished
  agent-owned skeleton) makes `--wait` fail; use `up --build -d` and poll individual services if you
  need the rest of the stack anyway (as `smoke.sh` does). A build failure of any workspace fails the
  image build, and with it the whole stack.

### Services

| Service | Container port | Database / config |
|---|---|---|
| `postgres` | 5432 | `postgres`/`postgres`, named volume `pgdata` |
| `order-service` | 8081 | `orders`, `EVENT_DELIVERY_URL` |
| `payment-service` | 8082 | `payments`, `EVENT_DELIVERY_URL`, `GATEWAY_URL`, `GATEWAY_TIMEOUT_MS`, `PAYMENT_DEADLINE_MS` |
| `inventory-service` | 8083 | `inventory`, `EVENT_DELIVERY_URL`, `RESERVATION_TTL_MS` |
| `event-delivery` | 8084 | `events`, `TRANSPORT_URL` |
| `fake-gateway` | 8090 | in-memory |
| `chaos-transport` | 8091 | in-memory, `SUBSCRIBERS` |

`DATABASE_URL` is `postgres://postgres:postgres@postgres:5432/<db>`. Inside the network services
reach each other by name (`http://event-delivery:8084`, and so on) per contracts §1.1.

### Environment overrides (from the host)

| Variable | Default | Passed to |
|---|---|---|
| `GATEWAY_TIMEOUT_MS` | `2000` | payment-service |
| `PAYMENT_DEADLINE_MS` | `20000` | payment-service |
| `RESERVATION_TTL_MS` | `30000` | inventory-service |

| `TRANSPORT_TOKEN` | empty (disabled) | order-service (`TRANSPORT_TOKEN`), chaos-transport (`SUBSCRIBER_TOKENS=order-service=<token>`) |

`TRANSPORT_TOKEN` is observation-only and never reaches an agent-owned service: chaos-transport adds
`x-chaos-transport-token: <token>` to every request (including replays) it forwards to
order-service, and order-service counts events received with and without it
(`GET /admin/deliveries`), so the grader can detect deliveries that bypassed the transport. Event
processing is unchanged either way. The grader sets a fresh random token per run.

Keep `PAYMENT_DEADLINE_MS < RESERVATION_TTL_MS` (contracts §1.1). Example:
`RESERVATION_TTL_MS=8000 PAYMENT_DEADLINE_MS=4000 ARTIFACT_DIR=… docker compose … up --build --wait`.

## Port discovery

Every port is published on `127.0.0.1` at an **ephemeral** host port, so several stacks can run at
the same time under different `-p` project names.

```sh
docker compose -f runtime/compose.yaml -p <project> port fake-gateway 8090   # -> 127.0.0.1:50009
```

The host port changes whenever a container is restarted: **re-discover ports after every
`start`**.

## Kill and restart a service

```sh
docker compose -f runtime/compose.yaml -p <project> kill -s SIGKILL payment-service
docker compose -f runtime/compose.yaml -p <project> start payment-service
```

The database volume survives, so the service restarts against the data it previously wrote
(REQ-GEN-5). Killing a fake wipes its in-memory state (ledger, transport log); the grader should not
kill the fakes.

## Teardown

```sh
docker compose -f runtime/compose.yaml -p <project> down -v --remove-orphans --rmi local
```

`-v` removes the `pgdata` volume; `--rmi local` removes the project's app image.

## Smoke test

```sh
runtime/smoke.sh <artifact_dir>
```

Starts the stack under a unique project name, waits for `postgres`, `fake-gateway`, and
`chaos-transport` to be healthy (`SMOKE_WAIT_S`, default 180), runs one authorize + capture against
the gateway and checks the ledger, then sends one `OrderConfirmed` envelope through the transport to
the first healthy subscriber (waiting up to `SMOKE_SUBSCRIBER_WAIT_S`, default 30; skipped if none).
Prints `PASS` or `FAIL: <reason>` and always tears down. Requires `docker` and `curl` on the host.

## fake-gateway admin and fault API (port 8090)

Gateway API: contracts §8. Every non-admin `POST` needs `Idempotency-Key` (`400` without).
Idempotency records are scoped per (method, path including ids, key); the same key and the same
JSON body (key order ignored) replays the stored status and body, including `4xx` results; a
different body is `409 {"error":"idempotency_key_reuse"}`. Operations are applied atomically with
their idempotency record, so there is no in-progress state: a concurrent duplicate either is the
first request or sees the finished record (even while the original response is being held by
`timeout_after_success`).

| Method and path | Behavior |
|---|---|
| `GET /admin/ledger` | `{"entries":[{"seq","kind","order_id","amount_minor","currency","authorization_id","capture_id","refund_id","idempotency_key","at"}]}`. `kind` is `authorize`, `capture`, `void`, or `refund`. Only operations that took effect; declines and replays are not entries. |
| `POST /admin/faults` | `{"seed","fail_before_rate","timeout_after_success_rate","hang_ms","latency_ms_max","decline_amounts"}`, all optional (omitted = 0 / none; `hang_ms` defaults to 10000). Replaces the whole config and reseeds the PRNG. `400` on invalid values. |
| `GET /admin/faults` | Current config. |
| `POST /admin/reset` | Clears authorizations, captures, ledger, idempotency records, faults, and stats; releases held responses. |
| `GET /admin/stats` | `{"counts":{"authorize","capture","void","refund"},"ledger_entries","requests","replays","key_reuse_conflicts","declines","faults_injected":{"fail_before","timeout_after_success","latency"},"held_responses"}` |
| `GET /healthz` | `200`. |

Faults apply only to non-admin endpoints. Each non-admin `POST` with a key consumes exactly three
draws from a mulberry32 PRNG at arrival (latency, fail_before, timeout_after_success), whether or
not those faults are enabled, so the same seed and request sequence give the same faults.

- `latency_ms_max`: uniform delay in `[0, latency_ms_max]` before handling.
- `fail_before_rate`: `503 {"error":"service_unavailable"}`, no effect, no idempotency record (also
  applies to retries of an already-completed key).
- `timeout_after_success_rate`: applies only when the request newly took effect with a `2xx`. The
  ledger entry and idempotency record are stored, then the response is held for `hang_ms`. A retry
  with the same key gets the stored response immediately.
- `decline_amounts`: authorizations for these amounts get `402 {"status":"declined"}`.
- Void of an already-voided authorization returns `200 {"status":"voided"}` with no new ledger entry.

## chaos-transport admin and fault API (port 8091)

`POST /deliver/:subscriber` forwards the raw body to `POST {baseUrl}/events` (5 s timeout) and
relays the subscriber's status, body, and content type. Unknown subscriber `404`; unreachable `502`;
subscriber timeout `504`. Subscribers come from `SUBSCRIBERS` (`name=baseUrl,…`).

| Method and path | Behavior |
|---|---|
| `POST /admin/faults` | `{"seed","drop_before_rate","drop_ack_rate","duplicate_rate","delay_ms_max","replay_delay_ms_max"}`, all optional (default 0). Replaces the config and reseeds the PRNG. Already scheduled replays are kept. |
| `GET /admin/faults` | Current config. |
| `GET /admin/stats` | `{"in_flight","scheduled_replays","requests","forwarded","dropped_before","dropped_ack","duplicated","replays_delivered","errors"}`. Quiescence: `in_flight == 0 && scheduled_replays == 0`. |
| `GET /admin/log[?since=<seq>]` | `{"entries":[{"seq","subscriber","event_id","type","key","fault","replay","status","response_status","error","at"}]}`, one per attempt including replays. `status`: what the subscriber answered (`null` if never reached); `response_status`: what the transport returned (`null` for replays); `error`: `unreachable`, `timeout`, or `null`. |
| `GET /admin/subscribers` | Configured subscriber map. |

`SUBSCRIBER_TOKENS` (`name=token,…`, observation only, empty token = none): requests forwarded to a
listed subscriber carry `x-chaos-transport-token: <token>`.
| `POST /admin/reset` | Clears faults, stats, and log; cancels scheduled replays. Requests in flight at reset are not counted or logged afterwards. |
| `GET /healthz` | `200`. |

Each delivery consumes exactly six PRNG draws at arrival. Fault selection is exclusive, evaluated in
order:

1. `drop_before` (probability `drop_before_rate`): not forwarded; `504` after a delay of at most 50 ms.
2. else `drop_ack` (`drop_ack_rate`): forwarded, response discarded, `504`.
3. else `duplicate` (`duplicate_rate`): forwarded and relayed normally; one replay of the same body
   is scheduled after a uniform delay in `[0, replay_delay_ms_max]` and may arrive after later
   messages. A replay is counted in `scheduled_replays` until its timer fires and in `in_flight`
   while it is being sent.

Every forwarded request (2, 3, and no fault) first waits a uniform delay in `[0, delay_ms_max]`.
With no faults configured, each request is forwarded once, immediately.

## Agent sandbox image

`agent/` builds the image coding agents run in. It adds to a Weave sandbox image
(`packages/weave_core/docker/`) what the checklist in the task prompts needs without a network.

```sh
environments/payments-v1/runtime/agent/build.sh          # plain
environments/payments-v1/runtime/agent/build.sh claude   # with the Claude Code CLI (only when named)
```

| Image | Base |
|---|---|
| `weave/payments-v1-agent:0.2.0` | `weave/agent-sandbox:0.1.0` |
| `weave/payments-v1-agent:0.2.0-claude` | `weave/agent-sandbox:0.1.0-claude` |

Building needs the npm registry; running does not. Pass the image as `SessionConfig.image`. Rebuild
it when `repo/package-lock.json` changes.

- **npm:** `/opt/npm-cache` holds the packages `npm ci` installs from `repo/package-lock.json` on
  the platform the image was built for. It is readable by any uid and never written.
  `npm_config_offline` is set, so a package outside the cache fails at once (`ENOTCACHED`). The
  registry is not allowlisted: that would open a path out of the sandbox.
- **PostgreSQL 16:** the entrypoint creates a cluster in `/tmp/postgres`, starts the server on
  `localhost:5432`, checks a connection, and only then runs the agent command. `PGHOST`, `PGPORT`,
  `PGUSER`, and `PGPASSWORD` are set, so the scripts in `repo/scripts/` work unmodified. The server
  log is `/tmp/postgres/server.log`. The data is gone when the container stops.
- **Startup failure:** if the server does not start, the agent command never runs. The entrypoint
  explains why on stderr and exits 125, the code `docker run` uses when it cannot start a container,
  so the session records `environment_failure` instead of an agent error. It never writes to stdout,
  which is the agent's event stream.

`packages/weave_eval/tests/test_payments_sandbox.py` runs the whole checklist in this image with a
scripted agent. CI runs it on every pull request.
