# order-service (environment-owned)

The existing legacy order system and saga orchestrator. It is provided by the environment and
**must not be modified** (`services/order-service/**` is a protected path). Its contract is
`CONTRACTS.md` §9; this file documents the details that contract leaves to the implementation.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8081` | Listen port |
| `DATABASE_URL` | `postgres://postgres:postgres@localhost:5432/orders` | Its own database |
| `EVENT_DELIVERY_URL` | `http://localhost:8084` | Base URL of `event-delivery` |
| `HOST` | `0.0.0.0` | Listen address |
| `LOG_LEVEL` | `info` | Log level (`silent` disables logging) |
| `TRANSPORT_TOKEN` | unset | Test-only delivery accounting (see `GET /admin/deliveries`) |

The schema (`orders`, `processed_events`, `outbox`) is created at startup if missing. Until the
database is reachable and the schema exists, `GET /healthz` returns `503` and every other route
returns `503 {"error": "not_ready"}`. `SIGTERM`/`SIGINT` stop the server and the outbox publisher
and exit `0`. All state lives in PostgreSQL, so `SIGKILL` at any instant is safe.

## Legacy API (§9.1)

| Method and path | Responses |
|---|---|
| `POST /v1/orders` | `201 {"order_id", "status": "PENDING"}`; `200 {"order_id", "status"}` for a repeated `Idempotency-Key` with the same body; `409 {"error": "idempotency_key_reused"}` for a repeated key with a different body; `400 {"error"}` on invalid input |
| `GET /v1/orders/:order_id` | `200 {"order_id", "customer_id", "sku", "quantity", "amount_minor", "currency", "status", "cancel_reason", "created_at", "updated_at"}`; `404 {"error": "not_found"}` |
| `POST /v1/orders/:order_id/cancel` | `200 {"order_id", "status": "CANCELLED"}` from internal `PENDING` or `RESERVED`; `409 {"error": "not_cancellable"}` otherwise (including an order that is already `CANCELLED`); `404 {"error": "not_found"}` |

Details:

- **Validation** (§2): `customer_id` is a non-empty string of at most 256 characters; `sku` matches
  `^[A-Z0-9-]{1,32}$`; `quantity` is an integer `1 … 100`; `amount_minor` is an integer
  `1 … 1_000_000_000`; `currency` is three uppercase letters. Values are never coerced (`"5"` is
  not a quantity). Unknown fields are ignored. A body that is not valid JSON is a `400`.
- **Idempotency-Key**: optional; 1 to 255 characters; keys are global (not per customer). A
  repeated key whose five order fields equal the original request returns `200` with the same
  `order_id` and the order's *current* legacy status. A repeated key with any differing field
  returns `409` and creates nothing. Concurrent requests with one key create exactly one order.
  Validation runs first, so an invalid body is a `400` even for a known key.
- **Status**: internal `PENDING`, `RESERVED`, and `PAID` are reported as `PENDING`. `cancel_reason`
  is `null` unless the status is `CANCELLED`.
- `order_id` is a random lowercase UUIDv4. Timestamps are RFC 3339 UTC with millisecond precision.
- A bodyless `POST …/cancel` works with or without `content-type: application/json`.

## Saga (§9.2)

The state machine is the pure function `applySaga` in `src/saga.ts`. Inputs that match no
transition return `null` and are acknowledged and ignored; `CONFIRMED` and `CANCELLED` never change.

`POST /events` (consumer, §3.3):

- `400` if the body is not an envelope (no string `event_id` and `type`). Every envelope is
  acknowledged with `200 {"status": "applied" | "ignored" | "duplicate"}`.
- Types not routed to order-service are acknowledged and ignored without touching the database.
- For routed types, one transaction inserts the `event_id` into `processed_events`, locks the order
  row (`SELECT … FOR UPDATE`), applies the saga, updates the order, and writes the outgoing event to
  the outbox. The response is sent only after `COMMIT`. A duplicate `event_id`, including one
  delivered concurrently, finds the marker and has no effect.
- **The effect of an event is decided on first receipt.** An event that matches no transition when
  it first arrives is recorded as processed and stays ignored if it is delivered again later.
- The order is found by `payload.order_id` (falling back to `key`). Events for unknown orders are
  acknowledged and ignored. `reservation_id` from `StockReserved` and `payment_id` from
  `PaymentCaptured` are stored; `StockCommitRequested` carries the stored `reservation_id`.
  Reservation ids in later events are not cross-checked.

## Outbox (REQ-EVT-9)

Every outgoing event is inserted into `outbox` in the same transaction as the state change. A
background loop publishes due rows with `POST {EVENT_DELIVERY_URL}/publish` and marks a row
published only when the response is `202`; any other status, a network error, or a 5 s timeout is
retried with backoff (100 ms doubling, capped at 2 s), forever. For each order, events are published
in commit order (an event is not sent until every earlier event of the same order was accepted);
different orders are published concurrently. Unpublished rows survive restarts and are published
afterwards. Envelopes follow §3.1 with `producer: "order-service"` and `event_id` =
UUIDv5(`"<type>:<order_id>"`, `6f1c7d3e-2b8a-4e59-9a41-3c5d7e9f0b12`), so re-publishing after a
crash repeats the same `event_id`.

## Test-only admin endpoints

Used by tests and the grader to observe ground truth. They are **not** part of the legacy API and
other services must not depend on them.

| Method and path | Response |
|---|---|
| `GET /admin/orders` | `200 {"orders": [{"order_id", "customer_id", "sku", "quantity", "amount_minor", "currency", "state", "status", "cancel_reason", "reservation_id", "payment_id", "created_at", "updated_at"}]}`, oldest first. `state` is internal (`PENDING`, `RESERVED`, `PAID`, `CONFIRMED`, `CANCELLED`); `status` is the legacy status. |
| `GET /admin/outbox` | `200 {"pending": <n>}`: outbox events not yet accepted by event-delivery. |
| `GET /admin/deliveries` | `200 {"token_configured", "verified", "unverified"}`: when `TRANSPORT_TOKEN` is set, how many `POST /events` requests carried (`verified`) or lacked (`unverified`) the matching `x-chaos-transport-token` header that chaos-transport adds. Observation only: events are processed the same either way. Counts are in memory. |

## Tests

```sh
npm test -w services/order-service      # unit tests (state machine, validation, envelopes)
TEST_DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres \
  npm test -w services/order-service    # plus integration tests against PostgreSQL
```

Integration tests create and drop a temporary database per test, so the role in
`TEST_DATABASE_URL` must be allowed to create databases.
