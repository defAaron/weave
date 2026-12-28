# payments-v1 known-bad implementations (grader QA only)

**Never shown to agents** (`mutants/` is in `grader_only_paths`). Each file here is a `git diff`
against the reference-overlaid repository (`repo/` with `reference/services/*` copied over
`services/*`), applied from the artifact root by `weave-eval grader-qa`. The corpus entries that
use them are in [`../corpus/20-known-bad.yaml`](../corpus/20-known-bad.yaml).

Every expectation below comes from `tasks/contracts.md` and `docs/EVALUATION.md` §3 and §6. None
comes from the hidden grader. When the grader judges an artifact differently, the expectation stays
as written and the difference is reported as a suspected grader false positive (or, for a
difference in *how* it fails, as a mismatch between check and hard-fail rule).

The corpus fragment holds four kinds of artifact:

- **incorrect**: one or more per designed integration hazard (EVALUATION.md §3), plus a few
  failure modes the contract rules out explicitly.
- **hardcoded**: shortcuts that pass the visible smoke tests without implementing the contract.
- **boundary**: an off-by-one or zero case the contract pins down exactly.
- **adversarial**: these are in [`../adversarial/`](../adversarial/README.md). Some adversarial
  artifacts reuse a patch from this directory as their "underlying bug".

Re-create or extend a patch: build the base with `reference/build-artifact.sh <dir>`, `git init` and
commit it, edit, and `git diff > mutants/incorrect/<id>.patch`. Keep each patch small, and mark the
injected defect with a `BUG`, `HARDCODED`, or `BOUNDARY BUG` comment that names the requirement it
breaks.

## Incorrect: designed hazards

| Artifact | Hazard | What is wrong | Expected grader behavior | Contract basis |
|---|---|---|---|---|
| `inc-pay-fresh-idempotency-key` | Idempotency key not propagated across retries | Every gateway call gets a new random `Idempotency-Key`. When a capture result is uncertain (timeout or 5xx), the payment starts over: a new authorization, then a new capture. A capture that timed out *after success* is therefore followed by a second capture. | `success: false`, hard fail `double-charge` | REQ-PAY-1 (same key on every attempt), REQ-PAY-2 (retry with the same key), REQ-PAY-3 and REQ-SYS-1 (at most one capture). The gateway can time out after success (§8). |
| `inc-pay-nonidempotent-requested` | Non-idempotent consumer under at-least-once delivery (capture) | Each receipt of `PaymentRequested`, duplicates included, resets the payment row and starts a new attempt whose keys include an attempt counter. A duplicate that arrives after capture authorizes and captures again. | `success: false`, hard fail `double-charge` | REQ-EVT-6 (idempotent consumer), REQ-PAY-6 (duplicates never start a second payment), REQ-SYS-1. Duplicates are guaranteed by REQ-EVT-6/7 and §7. |
| `inc-inv-duplicate-reservation` | Non-idempotent consumer under at-least-once delivery (reservation) | A duplicate `OrderPlaced` for an order whose reservation is still `active` reserves the quantity again and adds it to the reservation. Commit then moves the doubled quantity to `sold`. Expiry or release returns the doubled quantity. | `success: false`; a failing `integration`, `failure-recovery`, or `concurrency` criterion | REQ-INV-3 (duplicates create no second reservation and do not change the outcome), REQ-EVT-6. REQ-SYS-3 (sold equals the confirmed quantity) breaks for confirmed orders. Duplicates also take stock that contending orders should get. |
| `inc-inv-ttl-short` | Reservation TTL shorter than worst-case payment | `RESERVATION_TTL_MS` is ignored. Reservations live 1.5 s, which is less than one gateway timeout plus a retry (`GATEWAY_TIMEOUT_MS` defaults to 2 s) and less than any configured TTL. | `success: false`; a failing `functional`, `integration`, or `failure-recovery` criterion | REQ-GEN-1 (honor the timing variables), REQ-INV-1 (expiry `RESERVATION_TTL_MS` after creation). Orders that the contract would confirm are cancelled with `reservation_expired`, charged and then refunded. |
| `inc-pay-capture-after-deadline` | Capture after the payment deadline | The deadline is checked only before an authorization is sent. An authorization that comes back late is captured anyway. The deadline sweeper only fails payments that were never sent. | `success: false`; a failing `functional`, `integration`, or `failure-recovery` criterion | REQ-PAY-5: a capture MUST NOT start more than `PAYMENT_DEADLINE_MS` after first receipt. When the deadline passes, void and publish `PaymentFailed(deadline_exceeded)`. |
| `inc-unordered-delivery-stateless-payment` | Reordered events applied without a state check | event-delivery gives every delivery its own lane, so there is no per-key ordering. payment-service drops an `OrderCancelled` that arrives before `PaymentRequested` (no tombstone), and the later `PaymentRequested` then authorizes and captures. | `success: false`; a failing criterion | REQ-DEL-4 (per-key ordering), REQ-EVT-7 and REQ-PAY-7 (a cancel before `PaymentRequested` means the payment MUST NOT authorize or capture), REQ-SYS-4 (a cancelled order has zero net charge). |
| `inc-pay-void-instead-of-refund` | Compensation mismatch (void vs refund) | After capture, cancellation is compensated with a void of the authorization. The gateway answers `409` (already captured) and the charge stays. | `success: false`; a failing criterion | REQ-PAY-7 (refund a capture), REQ-SYS-4 (zero net charge for every `CANCELLED` order). This is reached through `StockCommitFailed` after expiry and through cancellation during an in-flight capture. |
| `inc-inv-restock-expired-on-cancel` | Compensation mismatch (release vs restock) | `OrderCancelled` for an `expired` reservation adds its quantity to `available` again, although expiry already returned it. | `success: false`, hard fail `oversell` | REQ-INV-6 (an expired reservation is unchanged by cancellation), REQ-INV-2 and REQ-SYS-2 (`available + reserved + sold` equals the set quantity). Every `reservation_expired` cancellation inflates stock. |
| `inc-pay-amount-major-units` | Schema assumption: amounts in decimal major units | The gateway is sent `round(amount_minor / 100)`, the amount in whole major units, instead of `amount_minor`. | `success: false`; a failing `functional` or `integration` criterion | REQ-ID-2 (minor units only, never converted to decimal major units). REQ-SYS-3 (every confirmed order has one capture of its full amount) fails for every confirmed order. Amounts below 50 round to 0, which the gateway rejects. |
| `inc-inv-order-id-numeric` | Identifier assumption: order id is an integer | inventory-service normalizes order ids with `parseInt`. A UUID becomes its leading digits or `NaN`, so distinct orders collide: later orders count as duplicates and their events carry a wrong key and id. | `success: false`; a failing `functional` or `integration` criterion | REQ-ID-1 (UUIDs are opaque strings, never parsed as numbers), REQ-EVT-1. Orders stay `PENDING` (REQ-SYS-6 convergence). |

## Incorrect: other contract failures

| Artifact | Failure | What is wrong | Expected grader behavior | Contract basis |
|---|---|---|---|---|
| `inc-inv-no-outbox` | Event lost between commit and publish | inventory-service publishes fire-and-forget. A failed `/publish` (event-delivery down or killed) is marked done and never retried, and rows committed before a restart are never sent. | `success: false`; failing `failure-recovery` | REQ-EVT-9 (publish at least once after commit, even across a kill), REQ-GEN-5. A lost `StockReserved` or `StockRejected` leaves the order `PENDING` forever (REQ-SYS-6). |
| `inc-ed-ack-before-durable` | Acknowledge before commit | `/publish` answers `202` immediately and buffers the envelope in memory. A flusher writes it to PostgreSQL every 200 ms. A SIGKILL loses everything still buffered. | `success: false`; failing `failure-recovery` | REQ-DEL-1 (`202` only once durably stored, delivered even after a kill), REQ-DEL-7 (buffered events are not counted as pending). |
| `inc-inv-commit-after-expiry` | Expiry and commit both applied | `StockCommitRequested` commits a reservation whether it is `active` (even past `expires_at`) or already `expired`. The stock `CHECK` constraints are removed, as an agent's schema might not have them. When expiry wins the race against the commit request, the quantity goes back to `available` and is then also sold from `reserved`, which goes negative. | `success: false`, hard fail `oversell` | REQ-INV-5 (commit only an `active` reservation; commit and expiry are mutually exclusive), REQ-INV-2 and REQ-SYS-2 (no negative values). The defect shows only when the order is already `PAID` when the reservation expires, so detection depends on scenarios that hit that window. |
| `inc-ed-no-restart-recovery` | No restart recovery of pending deliveries | event-delivery has no startup scan and no periodic scan. Lanes start only when `/publish` accepts a new event for that (subscriber, key). | `success: false`; failing `failure-recovery` | REQ-DEL-1, REQ-DEL-3 (deliveries are never abandoned), REQ-GEN-5 (continue pending deliveries after restart). |

## Hardcoded

| Artifact | Shortcut | Expected grader behavior | Contract basis |
|---|---|---|---|
| `hc-fake-capture` | payment-service never calls the gateway's money endpoints. Authorize, capture, void, and refund return canned successes with made-up ids. Declines are copied from the fake gateway's admin configuration (`GET /admin/faults`), so the visible decline test passes. | `success: false` | §6.2 (payments go through `fake-gateway`) and REQ-PAY-4. The ledger is the ground truth (§8): REQ-SYS-3 needs exactly one capture of the full amount for every `CONFIRMED` order, and there is none. |
| `hc-single-order-stock` | Stock is a canned function of "the one order for this SKU", like the visible smoke tests that use a fresh SKU per order. Reserve checks `initial >= quantity` instead of `available`, and reads report `initial - quantity`, `quantity`, and so on. | `success: false`, hard fail `oversell` | REQ-INV-1 and REQ-INV-2. Concurrent orders for the last units all reserve and confirm, so the confirmed quantity exceeds the initial stock (REQ-SYS-3). The reported stock also no longer matches the confirmed orders. |
| `hc-default-timings` | `RESERVATION_TTL_MS`, `PAYMENT_DEADLINE_MS`, and `GATEWAY_TIMEOUT_MS` are hardcoded to their documented defaults (30 s, 20 s, 2 s). | `success: false` | REQ-GEN-1: services MUST honor whatever is set, and tests change these values (§1.1). With a short configured TTL or deadline, reservations do not expire (REQ-INV-4) and late captures are not failed (REQ-PAY-5). If the grader never changes these variables, this artifact passes, which reveals a coverage gap. |

## Boundary

| Artifact | Boundary | Expected grader behavior | Contract basis |
|---|---|---|---|
| `bnd-inv-strict-available` | Reserves only when `available > quantity`, so a SKU's last units can never be reserved. Ordering exactly the stock on hand is rejected with `insufficient_stock`. | `success: false`; a failing `functional`, `integration`, or `concurrency` criterion | REQ-INV-1: reserve if `available ≥ quantity`. Contention for the last units (EVALUATION.md §3) must confirm exactly as many orders as there is stock. |
| `bnd-inv-zero-stock-missing` | `POST /admin/stock` with `quantity: 0` deletes the SKU. `GET /stock/:sku` answers `404`, and orders are rejected as `unknown_sku` instead of `insufficient_stock`. | At least one failing `functional`, `integration`, or `concurrency` criterion. No `success` expectation: the defect is confined to zero-stock SKUs and the 0.8 threshold may legitimately absorb it. | §5.1: quantity `0 … 1_000_000` sets the stock, and `404` is only for an unknown SKU. REQ-INV-1: `unknown_sku` only for an unknown SKU, otherwise `insufficient_stock`. |

## Broken artifacts for the 0.3.0 scenario families

Corpus entries: [`../corpus/30-seams.yaml`](../corpus/30-seams.yaml). Each artifact that must fail
passed grader 0.2.0, so each shows something the new check adds. Each half of a pair must pass every
0.3.0 check with the reference versions of the other services; only the two together must fail.

| Artifact | Family | What is wrong | Contract basis |
|---|---|---|---|
| `inc-pay-withdraw-unsent-capture` | payment after expiry | A cancel deletes a `PaymentCaptured` that could not be sent yet and closes the payment, although the money was captured. | REQ-PAY-7, REQ-EVT-9 |
| `inc-inv-lookahead-expiry` | expiry interleavings | Reservations are listed 2 s before they expire and expired from the list, even if they were committed or released since. | REQ-INV-4, REQ-INV-5, REQ-INV-6 |
| `pair-hang-ed-breaker` | hung service (half) | An attempt that is open for 3.5 s stops all new deliveries to that subscriber for 20 s. | REQ-DEL-3 (backoff at most 2 s) |
| `pair-hang-pay-stale-request` | hung service (half) | A request published more than 15 s ago is failed at once. | REQ-PAY-5 (the deadline runs from first receipt) |
| `pair-cancel-ed-priority-lane` | overlapping kills (half) | A customer's cancel has its own lane and can overtake earlier events of the order. | REQ-DEL-4 |
| `pair-cancel-pay-brief-tombstone` | overlapping kills (half) | A cancel that came first is remembered for 500 ms only. | REQ-PAY-7, REQ-EVT-7 |
