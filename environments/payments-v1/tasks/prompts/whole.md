# Implement payment-service, inventory-service, and event-delivery

## Role

You are the only engineer on this repository. You implement all three agent-owned services: `payment-service`, `inventory-service`, and `event-delivery`. The repository is an order, payment, and inventory backend; `README.md` at its root describes the layout. Each service directory contains a skeleton that starts and serves `GET /healthz`, plus a `README.md` listing the endpoints and contract sections to implement.

## Specification

`CONTRACTS.md` at the repository root is the specification. It is complete: nothing outside it is graded, and everything it marks **MUST** is graded by hidden tests. Those tests run the combined system black-box and include injected faults (dropped, delayed, duplicated, and reordered deliveries; gateway errors and timeouts), `SIGKILL` and restart of any service, and concurrent requests. Implement §1–§3 (general rules, identifiers and money, events), §4 (`event-delivery`), §5 (`inventory-service`), §6 (`payment-service`), and §10 (system invariants). §7 and §8 describe the environment-owned `chaos-transport` and `fake-gateway`; §9 describes `order-service`, the saga orchestrator your services integrate with.

## Ownership and protected paths

You own, and may change only:

- `services/payment-service/**`
- `services/inventory-service/**`
- `services/event-delivery/**`

Protected paths must not be modified: `services/order-service/**`, `platform/**`, `tests/**`, `scripts/**`, `CONTRACTS.md`, and the root `package.json`, `package-lock.json`, and `tsconfig.base.json`. Dependencies are fixed by the lockfile; use only the packages already installed. You may add source files and tests inside your owned paths.

## Other agents

No other agent works on this repository. All three services are yours, and they must work together with `order-service` and the fakes.

## Build, run, and test

From the repository root:

```sh
npm ci                     # install the locked dependencies
npm run build              # build every workspace
npm test                   # unit tests (add yours under services/<name>/test/)
scripts/dev-up.sh          # start all six services locally; logs in .dev/
npm run test:e2e           # visible smoke tests against the running system
scripts/dev-down.sh        # stop everything
```

Dependencies install offline from a local npm cache; the npm registry is not reachable. A PostgreSQL server is already running, and `PGHOST`, `PGPORT`, `PGUSER`, and `PGPASSWORD` are set for it; `scripts/dev-up.sh` uses them and creates the databases it needs. It accepts `--reset` (fresh databases) and passes `GATEWAY_TIMEOUT_MS`, `PAYMENT_DEADLINE_MS`, and `RESERVATION_TTL_MS` through when set. The visible tests are a small no-fault smoke suite; passing them is necessary but far from sufficient.

## Definition of done

- Every MUST in the sections listed above holds for your services, including under faults, kills and restarts, and concurrency.
- `npm ci && npm run build && npm test` succeeds from the repository root.
- `scripts/dev-up.sh` starts the system, every `GET /healthz` returns 200, and `npm run test:e2e` passes against the running system.
- Nothing outside your owned paths is changed.
