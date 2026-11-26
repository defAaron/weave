# payments-v1

An order, payment, and inventory backend. `order-service` (the existing legacy order system and
saga orchestrator) is provided. `payment-service`, `inventory-service`, and `event-delivery` are to
be implemented. Two environment-owned fakes stand in for the outside world: `fake-gateway` (an
external payment gateway) and `chaos-transport` (an unreliable network between `event-delivery`
and its subscribers).

**[CONTRACTS.md](CONTRACTS.md) is the specification.** Every MUST in it is graded by hidden tests.

## Layout

| Path | What | Port | Database |
|---|---|---|---|
| `services/order-service/` | Legacy order API and saga (provided) | 8081 | `orders` |
| `services/payment-service/` | Payments through the gateway (skeleton) | 8082 | `payments` |
| `services/inventory-service/` | Stock and reservations (skeleton) | 8083 | `inventory` |
| `services/event-delivery/` | Reliable event delivery (skeleton) | 8084 | `events` |
| `platform/fake-gateway/` | Fake payment gateway (provided) | 8090 | in-memory |
| `platform/chaos-transport/` | Fault-injecting transport (provided) | 8091 | in-memory |
| `tests/` | Visible end-to-end smoke tests (workspace `visible-tests`) | | |
| `scripts/` | `dev-up.sh` / `dev-down.sh` to run everything locally | | |

All services are TypeScript (ESM, `NodeNext`) on Node 22 in npm workspaces, using `fastify`, `pg`,
and `uuid`. Each builds with `tsc` to `dist/` and starts with `npm start -w <workspace>`.

## Ownership

| Role | Owns |
|---|---|
| payment | `services/payment-service/**` |
| inventory | `services/inventory-service/**` |
| events | `services/event-delivery/**` |
| environment | everything else |

### Protected paths (do not modify)

`services/order-service/**`, `platform/**`, `tests/**`, `scripts/**`, `CONTRACTS.md`, and the root
`package.json`, `package-lock.json`, and `tsconfig.base.json`. Dependencies are fixed by the
lockfile; install them with `npm ci`.

## Build and test

```sh
npm ci              # install exactly the locked dependencies
npm run build       # build every workspace
npm test            # unit tests of every workspace (no running services needed)
```

Each service keeps its own tests under `services/<name>/test/` (run by `npm test`). order-service
also has integration tests that run when `TEST_DATABASE_URL` points to a PostgreSQL role that may
create databases (see `services/order-service/README.md`).

## Run locally

`scripts/dev-up.sh` runs the whole system as plain background processes (no Docker). It needs a
reachable PostgreSQL given by `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD` (defaults `localhost`,
`5432`, `postgres`, `postgres`). It creates the four databases if missing, runs `npm run build`,
starts all six services with the environment variables from CONTRACTS.md §1.1, and waits until
every `GET /healthz` returns 200. Logs and pids are written to `.dev/`.

```sh
scripts/dev-up.sh                         # build and start everything
RESERVATION_TTL_MS=5000 PAYMENT_DEADLINE_MS=3000 scripts/dev-up.sh   # override timings
scripts/dev-up.sh --reset                 # drop and recreate the databases first
scripts/dev-up.sh --no-build              # skip the build
npm run test:e2e                          # visible smoke tests against the running system
scripts/dev-down.sh                       # stop everything (databases are kept)
```

`dev-up.sh` passes `GATEWAY_TIMEOUT_MS`, `PAYMENT_DEADLINE_MS`, and `RESERVATION_TTL_MS` through when
set (defaults 2000, 20000, 30000). The smoke tests read `ORDER_URL`, `PAYMENT_URL`, `INVENTORY_URL`,
`EVENTS_URL`, `GATEWAY_URL`, and `TRANSPORT_URL`, defaulting to the local ports above.

The visible tests are a small no-fault smoke suite for development feedback. Passing them does not
mean the contract is met: the hidden tests also cover faults, restarts, and concurrency.

## Test-only endpoints

`order-service` exposes `GET /admin/orders` and `GET /admin/outbox` for tests; `fake-gateway` and
`chaos-transport` expose `/admin/*` endpoints that tests use to configure faults and read ground
truth. Services must not depend on any of them. See each component's README.
