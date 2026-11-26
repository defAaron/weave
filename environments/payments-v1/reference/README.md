# payments-v1 reference implementation (grader QA only)

**Never shown to agents.** This directory holds a reference implementation of the three
agent-owned services, used to check that the hidden grader can award a perfect score and to QA its
checks. It was written from `tasks/contracts.md` alone, independently of `hidden/`.

| Path | Contents |
|---|---|
| `services/payment-service/`, `services/inventory-service/`, `services/event-delivery/` | Drop-in replacements for `repo/services/<name>/` (same package names, scripts, dependencies, tsconfig) |
| `build-artifact.sh <dest>` | Copies `repo/` (without `node_modules`, `dist`, `.dev`, `.git`) to `<dest>` and overlays the three services |
| `tests/` | End-to-end robustness suite against the compose runtime (Python 3, standard library only) |

## Usage

```sh
reference/build-artifact.sh /tmp/ref-artifact          # <dest> must not exist or be empty
cd /tmp/ref-artifact && npm ci && npm run build && npm test
# optional DB-backed service tests (role must be allowed to CREATE DATABASE):
TEST_DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres npm test

# full robustness suite (builds its own artifact and compose stack, always tears down):
python3 environments/payments-v1/reference/tests/robustness.py [--runs 3] [--only storm,contention]
```

The suite runs every scenario on one stack (`runtime/compose.yaml`, unique `-p` project), and after
each one stops all faults, waits for quiescence (transport `in_flight == 0 && scheduled_replays ==
0`, event-delivery pending 0, order outbox pending 0, every order terminal, no pending payment, no
reserved stock, two quiet polls in a row) and checks REQ-SYS-1 … REQ-SYS-5 over **every order
placed so far**, plus reference hygiene (one authorization per order, each captured or voided;
payment status consistent with the order). Scenarios: `happy_path`, `decline`,
`insufficient_stock` (insufficient, zero, unknown SKU), `customer_cancel` (30 orders cancelled at
staggered points under gateway latency), `contention` (20 concurrent orders for 5 units → exactly 5
confirmed; mixed quantities under 50% duplicates), `transport_chaos` (drop before/after, 30%
duplicates with replays up to 2 s, delays), `gateway_chaos` (timeouts after success, 5xx before),
`delivery_semantics` (publish validation, dedup, routing, <1 s latency, per-key order under 60% drops,
independence from a killed subscriber), `payment_direct` (cancel-before-request tombstone,
8 concurrent duplicate `PaymentRequested`, duplicate cancels → one refund), `expiry_mid_payment`
(TTL 2.5 s, capture response held past expiry → `reservation_expired` + refund),
`deadline_exceeded` (authorization held past a 1 s deadline → `payment_failed` + void),
`expiry_mixed` (random latency around deadline and TTL with duplicates), `sigkill_event_delivery`,
`sigkill_payment` (also: SIGKILL while a capture that took effect is held), `sigkill_inventory`
(also: reservation expires while inventory is down; expiry within 2 s of `expires_at`), and
`storm` (all faults, contention, cancels, and a SIGKILL of each service).

## Common design

- **Everything that matters is in PostgreSQL.** In-memory state (which workers run, wake-ups) is an
  optimization only; every loop rediscovers its work from the database at startup and on a periodic
  scan, so `SIGKILL` at any instant is safe (REQ-GEN-5).
- **Startup.** The HTTP server listens immediately; `/healthz` and every other route answer `503`
  until `CREATE TABLE IF NOT EXISTS …` (under an advisory lock) succeeded; background loops start
  only then (REQ-GEN-2, REQ-GEN-3). Configuration comes only from the §1.1 variables (REQ-GEN-1).
- **Consumers ack after commit.** `POST /events` returns `200` only after its transaction committed
  (REQ-EVT-8); `400` only for a body that is not an envelope; non-routed types and malformed
  payloads are acknowledged and ignored. Idempotency is **state-based**: each event type occurs once
  per order (REQ-EVT-2), and every handler is a conditional function of the order's row, so a
  duplicate, a late replay, or a concurrent duplicate finds the state it already produced (REQ-EVT-6,
  REQ-EVT-7). An `inbox` table records the first receipt of each `event_id` for diagnostics only.
- **Outbox (payment, inventory).** Outgoing events are inserted into `outbox` in the same
  transaction as the state change, with `event_id = uuidv5("<type>:<order_id>", ns)` and
  `ON CONFLICT (event_id) DO NOTHING`. A publisher drains due rows to `POST /publish`, oldest
  unpublished row per order first (per-order commit order), marks a row published only on `202`,
  and retries other outcomes with backoff (50 ms doubling to 1 s) forever (REQ-EVT-1 … 3, REQ-EVT-9).
  It is woken on commit and polls every 100 ms.

## event-delivery

- **Tables.** `events(seq bigserial, event_id unique, type, key, envelope jsonb)` and
  `deliveries(subscriber, event_seq, key, attempts, acked_at)`, one row per routed subscriber
  (routing table = §3.2 exactly, REQ-EVT-4; `OrderConfirmed` gets none).
- **Publish.** Validates the envelope (all six §3.1 fields, UUID `event_id`, parseable
  `occurred_at`, object `payload`, type in §3.2; unknown fields kept and forwarded), then one
  transaction: `pg_advisory_xact_lock(hash(key))`, insert the event (`ON CONFLICT DO NOTHING`), insert
  its deliveries; `202` after commit (REQ-DEL-1). A known `event_id` → `202`, nothing new
  (REQ-DEL-2). The per-key advisory lock makes `seq` order equal acceptance (commit) order per key.
- **Per-key ordering (REQ-DEL-4).** One sequential *lane* per (subscriber, key) with unacked rows.
  A lane reads its lowest-`seq` unacked delivery, sends it to `POST {TRANSPORT_URL}/deliver/<sub>`,
  retries until a `2xx`, records `acked_at`, and only then reads the next one. Head-of-line blocking
  is therefore confined to that (subscriber, key).
- **Independence and fairness (REQ-DEL-5).** Lanes run concurrently. Requests share a FIFO limiter
  (256 slots) held only while a request is open, never during backoff, so failing lanes cannot
  starve healthy ones.
- **Retries (REQ-DEL-3).** Backoff 100 ms doubling to a 2 s cap (downward jitter only), forever.
  Request timeout 60 s: the transport always answers within its delay + 5 s, and a short client
  timeout could let an abandoned attempt be forwarded after the lane's next event.
- **Latency (REQ-DEL-6).** `/publish` wakes the affected lanes in-process after commit; a `dirty`
  flag closes the race with a lane that just found no work. A 1 s safety-net scan
  (`SELECT DISTINCT subscriber, key … WHERE acked_at IS NULL`, partial index) and the startup scan
  resume every lane after a restart.
- **`GET /admin/pending`** = `count(*) WHERE acked_at IS NULL` (REQ-DEL-7).

## inventory-service

- **Tables.** `stock(sku, available, reserved, sold, initial)` with `CHECK (… >= 0)`;
  `reservations(order_id PK, reservation_id unique, sku, quantity, state, expires_at)` where `state`
  is `active | committed | released | expired` (a reservation) or `rejected` (StockRejected) or
  `cancelled` (tombstone). One row per order ⇒ at most one reservation per order (REQ-INV-3).
- **Lock order** everywhere: reservation row, then stock row (no deadlocks; deadlock/serialization
  errors are retried anyway).
- **Reserve (REQ-INV-1/2/3).** One transaction: claim the order with
  `INSERT … ON CONFLICT (order_id) DO NOTHING` (a concurrent duplicate blocks on the key and then
  no-ops; a tombstone also makes it a no-op), then the atomic
  `UPDATE stock SET available = available - q, reserved = reserved + q WHERE sku = $1 AND available >= q`.
  Success → `active`, `expires_at = now + RESERVATION_TTL_MS`, `StockReserved`; otherwise
  `StockRejected` with `unknown_sku` / `insufficient_stock`.
- **Expiry (REQ-INV-4).** A sweeper every 200 ms runs one statement:
  `SELECT … WHERE state='active' AND expires_at <= now FOR UPDATE SKIP LOCKED` → mark `expired` →
  return quantities to available (aggregated per SKU) → outbox `ReservationExpired`. The schedule is
  in the database, so the first sweep after a restart catches up.
- **Commit (REQ-INV-5)** under the reservation row lock: `active` and not yet past `expires_at` →
  `committed` (reserved → sold), `StockCommitted`. `active` but past `expires_at` → expire it now
  (`ReservationExpired`) and `StockCommitFailed(reservation_expired)`. `expired` / `released` →
  `StockCommitFailed` with the matching reason. Commit and expiry both require `state = 'active'`
  under the same lock, so they are mutually exclusive.
- **Release (REQ-INV-6).** `OrderCancelled` inserts a `cancelled` tombstone if no row exists
  (a later `OrderPlaced` reserves nothing and publishes nothing); otherwise an `active` reservation
  becomes `released` and returns its stock; other states are unchanged.
- **`POST /admin/stock`** resets the SKU; should active reservations of that SKU still exist (outside
  the contract's "setup only" use), they are detached as `released` so they can never return stock
  into the new baseline.

## payment-service

- **Table.** `payments(order_id PK, requested, amount_minor, currency, received_at, deadline_at,
  cancel_requested, auth_state, authorization_id, capture_state, capture_started_at, capture_id,
  void_state, refund_state, refund_id, outcome, fail_reason, done, version)`.
- **State machine** (`src/machine.ts`, pure): `auth_state none → attempted → authorized | declined |
  error`; `capture_state none → started → captured | error`; `void_state`, `refund_state` `none → done |
  error`; `outcome` = the event published (`captured` | `failed`). `nextAction(row, now)` returns one
  of `authorize, start_capture, capture, void, refund, fail_deadline, done`.
- **Worker.** One driver per order (in-memory set); it re-reads the row before every step and makes
  at most one gateway call per step, recording the result with a conditional update. `attempted` is
  persisted *before* the first authorize request, so after a crash an authorization that may exist
  is resolved (same key) and voided if needed. A driver marks a row `done` only if `version` is
  unchanged since it read it, so a concurrent cancellation is never lost. Open rows are rescanned
  every second and at startup.
- **Idempotency (REQ-PAY-1/2/3).** Keys `payment-service:<order_id>:<authorize|capture|void|refund>`,
  same body on every attempt. Timeout (`GATEWAY_TIMEOUT_MS`), network error, `5xx`, `408`, `429` →
  retry with the same key (immediately after a timeout, else 50 ms doubling to 1 s), forever.
  `2xx`, `402`, `409`, other `4xx` are definitive. Capture at most once follows from the stable
  authorize key (one authorization) and stable capture key.
- **Pay (REQ-PAY-4).** authorize → `start_capture` → capture → `PaymentCaptured(payment_id =
  capture_id)`; `402` → `PaymentFailed(declined)`; other definitive failures →
  `PaymentFailed(gateway_error)` and void.
- **Deadline (REQ-PAY-5).** `deadline_at = first receipt + PAYMENT_DEADLINE_MS`, fixed on first
  receipt. `start_capture` is `UPDATE … SET capture_state='started' WHERE auth_state='authorized' AND
  capture_state='none' AND NOT cancel_requested AND outcome IS NULL AND deadline_at > now`. A separate
  sweeper (every 100 ms) runs `UPDATE … SET outcome='failed' WHERE outcome IS NULL AND
  capture_state='none' AND NOT cancel_requested AND deadline_at <= now` plus the
  `PaymentFailed(deadline_exceeded)` outbox row, so a hung gateway call cannot delay the failure. The
  two updates lock the same row and are mutually exclusive. After a deadline failure the worker still
  resolves an in-flight authorization and voids it. A started capture is always followed to a
  definitive result and, if it succeeded, published.
- **Duplicates (REQ-PAY-6).** `INSERT … ON CONFLICT DO UPDATE … WHERE payments.requested = false`:
  only the first receipt (or the upgrade of a tombstone) starts anything.
- **Cancellation (REQ-PAY-7).** `OrderCancelled` sets `cancel_requested` (or inserts a tombstone
  with `requested = false`). Compensation follows the state: nothing sent → nothing to do (never
  authorizes later); authorization in flight → resolve, then void; authorized → void; capture in
  flight → wait for the definitive result, then refund; captured → refund. Void and refund use stable
  keys and are recorded once (`void_state`, `refund_state`). No `PaymentCaptured`/`PaymentFailed` is
  published once cancellation is known (order-service is already `CANCELLED`).
- **`GET /payments/:order_id`** → `404` unless a `PaymentRequested` was received. Status:
  `refunded` if refunded; `captured` if captured; `failed` if `PaymentFailed` was decided (declined,
  deadline, gateway error, even if later voided); `voided` if cancelled and either nothing was ever
  authorized or the authorization was voided; otherwise `pending`. `payment_id` = capture id or
  `null`.

## Contract interpretations (surface any disagreement with the grader)

1. **`voided` for cancel-before-authorization.** A payment cancelled before any authorization was
   sent (including the tombstone case where `PaymentRequested` arrives after `OrderCancelled`)
   reports `voided`, with no ledger entries. `failed` would also be defensible.
2. **`failed` wins over `voided`.** A deadline-exceeded payment whose authorization was voided
   reports `failed`.
3. **Commit after `expires_at`.** A `StockCommitRequested` that arrives after `expires_at` but before
   the sweeper ran expires the reservation and answers `StockCommitFailed(reservation_expired)`
   (it does not commit). Before `expires_at` it commits.
4. **`/publish` validation is strict:** all six envelope fields required, `event_id` must be a UUID
   (any case), `occurred_at` must parse, `payload` must be an object. A non-UUID `event_id` is `400`.
5. **`StockCommitRequested` for an unknown order/reservation** is acknowledged and ignored (no
   event); it is looked up by order (`key`/`payload.order_id`), falling back to `reservation_id`.
6. **Malformed payloads** (`OrderPlaced` with invalid sku/quantity, `PaymentRequested` with invalid
   amount/currency) are acknowledged and ignored (no state, `GET /payments` stays `404`).
7. **No events after cancellation is known:** payment-service publishes neither `PaymentCaptured`
   nor `PaymentFailed` once it has received `OrderCancelled`; inventory publishes nothing for a
   tombstoned `OrderPlaced`.
8. **Deadline reference point** is payment-service's first receipt (transaction time of the first
   `PaymentRequested`), which is never later than any externally observable delivery time; the
   ledger `at` of a capture can trail its start by the gateway's injected latency.
9. **After a deadline failure while an authorization was uncertain**, the authorization is resolved
   with the same key (which can create it if the original request never arrived) and then voided:
   the ledger may show `authorize` + `void` for a failed order.

## Open risks

- The suite's timing-based scenarios (`expiry_mid_payment`, `deadline_exceeded`) rely on margins of
  about 300 ms between held gateway responses and the TTL; a heavily overloaded host could flip
  which cancellation reason wins (both remain correct per the contract).
- Delivery attempts abandoned by the 60 s client timeout could still be forwarded later by the
  transport; this only matters if a grader configures transport delays above ~55 s.
