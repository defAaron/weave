# payments-v1 alternative valid implementations (grader QA only)

**Never shown to agents.** Grader QA (docs/EVALUATION.md §6) needs at least two valid
implementations that differ from the reference in legitimate design choices. Each must score as a
clean pass; if the hidden grader fails one, either the alternative violates a MUST (fix it) or the
grader checks something `tasks/contracts.md` does not require (over-specification: report it, do not
change the alternative).

Both alternatives were designed from `tasks/contracts.md` alone, without reading `hidden/`. They
reuse the reference's boilerplate (`http.ts`, `config.ts`, `index.ts`, `gateway.ts`, `outbox.ts`)
and replace the core of the service they change.

| Alternative | payment-service | inventory-service | event-delivery |
|---|---|---|---|
| `alt-a` | **alt-a** | reference | **alt-a** |
| `alt-b` | reference | **alt-b** | reference |
| `alt-pay-void-then-publish` | reference + patch | reference | reference |

`alt-pay-void-then-publish` was added with grader 0.3.0. When the payment deadline passes it voids the
authorization first and publishes `PaymentFailed` afterwards; the reference does it the other way round.
REQ-PAY-5 names both steps and orders neither.

Corpus entries: `mutants/corpus/10-alternatives.yaml` (overlays with replace semantics).

```sh
uv run weave-eval grader-qa environments/payments-v1 --only alt-a,alt-b
```

## alt-a: event-delivery

| Design choice | Reference | alt-a | Permitted by |
|---|---|---|---|
| Acceptance order | Per-key `pg_advisory_xact_lock`, `bigserial` per insert, publishes commit concurrently | **Group commit**: one in-process writer drains a queue of publishes in arrival order and stores each batch in one transaction; batches commit strictly in sequence, so position order is acceptance order for every key | REQ-DEL-1 (202 after durable store), REQ-DEL-4 (order = acceptance order; mechanism free) |
| Commit in doubt | n/a (one transaction per publish) | If a batch fails, the writer resolves which events were stored (by `event_id`, positions above its high-water mark) before accepting anything newer; unstored publishes get `500` and are retried by the producer; a poison envelope is isolated by storing the rest one by one | REQ-DEL-1, REQ-DEL-2 |
| Delivery bookkeeping | `deliveries.acked_at` flag | Row in `pending_deliveries` **deleted** on acknowledgement; `/admin/pending` = row count | REQ-DEL-7 |
| Delivery engine | One async loop ("lane") per (subscriber, key) re-reading its head from Postgres, 1 s safety-net scan | **One in-memory scheduler**: per-(subscriber, key) queues sorted by position, a FIFO run queue, one retry timer per backing-off lane, at most 128 sends in flight; queues are rebuilt from Postgres at startup (the service reports `503` until then) and fed by the writer afterwards; no periodic database scan | REQ-DEL-1/4/5, REQ-GEN-5 (state survives in Postgres; the in-memory structure is derived) |
| Retry curve | 100 ms doubling to a 2 s cap, ≤25% downward jitter | **150 ms growing 1.5× to a 1.5 s cap**, ≤20% downward jitter | REQ-DEL-3 ("starting at most 200 ms and capped at most 2 s") |
| Transport request timeout | 60 s | 30 s (the transport answers within its delay + 5 s) | REQ-DEL-3/4 (a timeout is a failed attempt of the same head) |
| Routing table | Per type | Per subscriber (subscriptions), fan-out derived | REQ-EVT-4 (same mapping) |

Validation of `/publish` is equivalent to the reference (all six §3.1 fields, UUID `event_id`,
parseable `occurred_at`, object `payload`, type in §3.2; unknown fields kept).

## alt-a: payment-service

| Design choice | Reference | alt-a | Permitted by |
|---|---|---|---|
| State model | Orthogonal columns (`auth_state`, `capture_state`, `void_state`, `refund_state`, `outcome`, `version`, `done`) | **One `phase` column** (`new → authorizing → authorized → capturing → captured`, `voiding → voided`, `refunding → refunded`, `declined`, `failed`, `abandoned`, `tombstone`) plus `cancelled` and `failure`; every transition is a conditional `UPDATE … WHERE phase = …` | REQ-PAY-3/6/7 (mechanism free) |
| Idempotency keys | `payment-service:<order_id>:<op>` | **UUIDv5** of `"<op>/<order_id>"` in a private namespace | REQ-PAY-1 (same key per order and operation, any format) |
| Gateway retry | 50 ms doubling to 1 s; 10 ms after a timeout | Immediately after a timeout; otherwise 100 ms steps to 600 ms | REQ-PAY-2 (retry until definitive; no curve specified) |
| Deadline enforcement | 100 ms database sweeper | **One in-memory timer per payment** at `deadline_at`, armed on first receipt and re-armed from Postgres at startup and every 3 s; the driver also re-checks before every capture start | REQ-PAY-5 (no capture started after the deadline; failure published) |
| Outcome events after cancellation | None once `OrderCancelled` is known | **Published anyway**: a capture that succeeds after cancellation still publishes `PaymentCaptured` (then refunds), and a decline still publishes `PaymentFailed(declined)`; order-service ignores both in `CANCELLED` | REQ-PAY-4 ("on success publish PaymentCaptured"), §9.2 ("A PaymentCaptured that arrives after cancellation is ignored by order-service") |
| Deadline after cancellation | Not applied | Not applied (cancellation already compensates) | REQ-PAY-5/7 |
| `GET /payments` status | `voided` for cancel-before-authorization; `failed` wins over `voided` after a deadline | **Money state**: `refunded`/`captured`/`voided` follow the gateway; `failed` = ended with no authorization left (declined, gateway error, deadline before authorizing, **cancelled before authorizing**); a deadline failure whose authorization was voided reports **`voided`**; `pending` while work remains (including `voiding`); a pending refund still reports `captured` | §6.1 lists the five values without mapping them to these cases |

## alt-b: inventory-service

| Design choice | Reference | alt-b | Permitted by |
|---|---|---|---|
| Concurrency control | Row locks (`FOR UPDATE`, `SKIP LOCKED`), lock order reservation → stock | **Optimistic**: no explicit locks; reserve reads the stock row and applies with a compare-and-set on `version`, a lost race reruns the transaction; reservation transitions are conditional `WHERE status = 'active'` updates | REQ-INV-2/3/5 (mechanism free) |
| One outcome per order | `INSERT … ON CONFLICT DO NOTHING` claim row | Plain `INSERT` into `order_claims`; a **unique violation** (duplicate or concurrent duplicate) means "already decided" | REQ-INV-3 |
| Reservation id | Random UUIDv4 | **Deterministic UUIDv5** of the order id (one reservation per order) | REQ-ID-1 (opaque UUID), REQ-INV-3 |
| Expiry | 200 ms sweeper; a commit after `expires_at` expires it first | **500 ms sweep + on-access expiry** on `GET /stock/:sku`; a `StockCommitRequested` for a hold that is still `active` commits, even if `expires_at` passed moments ago and the sweep has not reached it | REQ-INV-4 (expired *within 2 s*), REQ-INV-5 (an `active` reservation commits; commit and expiry mutually exclusive) |
| `OrderPlaced` after `OrderCancelled` | Publishes nothing | **Publishes `StockRejected` once** (`insufficient_stock`, or `unknown_sku` if the SKU does not exist); still reserves nothing | REQ-INV-6 ("the service **may** publish nothing" – publishing the rejection is the other option) |
| `OrderPlaced` with an impossible SKU string | Ignored | `StockRejected(unknown_sku)` (a string outside `^[A-Z0-9-]{1,32}$` can never be in stock) | REQ-INV-1 (unknown SKU → `StockRejected`) |
| Unusable `/events` bodies | `400` for a non-envelope | **`200` ack-and-ignore** for anything it cannot use | REQ-EVT-5/8 (ack what is deliberately ignored); §5.1 defines no error status |
| `/admin/stock` with active holds | Detaches them as `released` | Plain reset (the contract uses it only before orders exist for the SKU) | §5.1 |

## Validation status

Both artifacts build and pass `npm ci && npm run build && npm test` (unit tests only; no database).
Hidden grader, black-box, `weave-eval grader-qa --repeats 1` with `WEAVE_GRADER_PARALLEL=1`:

| Alternative | Seeds | Reward | Success | Failing checks | Hard fails |
|---|---|---:|---|---|---|
| `alt-a` | 11 | 1.0 | yes | none | none |
| `alt-a` | 11, 23, 37 | 1.0 | yes | none | none |
| `alt-b` | 11 | 1.0 | yes | none | none |
| `alt-b` | 11, 23, 37 | 1.0 | yes | none | none |

No over-specification was found. A pass shows that the grader accepts these choices. It does not
show that the grader covers them: for example, a grader that never reads `GET /payments` status
after a cancel-before-authorization, or never sends a commit inside the 2 s expiry window, would
also pass. Repeated-run flakiness (K repeats) was not measured here.
