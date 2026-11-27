# payments-v1 reference mutants (grader QA only)

**Never shown to agents** (`mutants/` is a grader-only path). Mutants of the reference
implementation for the mutation-score part of grader QA ([docs/EVALUATION.md §6](../../../../docs/EVALUATION.md#6-grader-quality-assurance)).
They were chosen from `reference/services/**` and `tasks/contracts.md` alone, without reading
`hidden/`. Measured results are in [REVIEW.md](REVIEW.md); this file holds only the index and the
predictions made before grading.

## Layout and regeneration

| Path | Contents |
|---|---|
| `generate.py` | Mutant definitions (exact single-occurrence replacements in `reference/services/**`) and the generator |
| `patches/<id>.patch` | One unified diff per mutant, paths relative to the artifact root (`services/<svc>/src/...`) |
| `../corpus/40-mutants.yaml` | Corpus fragment: `kind: mutant`, reference overlays + the patch, no `expect.killed` |

```sh
python3 environments/payments-v1/mutants/mutations/generate.py          # rewrite patches + corpus fragment
python3 environments/payments-v1/mutants/mutations/generate.py --check  # fail if anything is out of date
WEAVE_GRADER_PARALLEL=1 uv run weave-eval grader-qa environments/payments-v1 \
  --only <id>[,<id>...] --seeds 11 --repeats 1 --out qa-mutants.json
```

`grader-qa` copies `repo/`, overlays the three reference services, then `git apply`s the patch. A
mutant is killed when its grade is not a clean pass (any non-passing check, a hard fail, or a tamper
flag); mutation score = killed / graded.

Every patch applies with `git apply --check` and every mutated service compiles with `tsc`. Some
mutants also fail the reference's own unit tests (`reference/services/*/test`); that is noted
below for information only, since it is not what the grader measures.

## Index and predictions

Prediction: **K** = expected killed, **S?** = expected to survive or killed only by chance,
**E** = believed equivalent or contract-irrelevant (deliberate sanity checks for the survivor review).

### payment-service

| Id | File | Family | Mutation | Prediction | Requirement violated |
|---|---|---|---|---|---|
| `pay-deadline-boundary-gt` | `machine.ts` | boundary | `deadlinePassed` uses `>` instead of `>=` | **E** | none: `startCapture` re-checks `deadline_at > now` in SQL with the same `now`, so a capture still never starts at or after the deadline |
| `pay-deadline-env-ignored` | `config.ts` | ignored env config | `PAYMENT_DEADLINE_MS` ignored (always 20000) | K | REQ-GEN-1, REQ-PAY-5 |
| `pay-auth-key-per-attempt` | `worker.ts` | same-key retry removed | fresh `Idempotency-Key` per authorization attempt | K | REQ-PAY-1 (extra authorizations after an uncertain attempt) |
| `pay-capture-key-per-attempt` | `worker.ts` | same-key retry removed | fresh `Idempotency-Key` per capture attempt | K | REQ-PAY-1, REQ-PAY-2 (retry after timeout-after-success gets `409`, payment fails while captured) |
| `pay-5xx-definitive` | `gateway.ts` | retry removed | gateway `5xx` classified as a definitive rejection | K | REQ-PAY-2 (unit tests also fail) |
| `pay-cancel-tombstone-removed` | `store.ts` | tombstone removed | `OrderCancelled` before `PaymentRequested` creates no row | K | REQ-PAY-7, REQ-SYS-4 (later request authorizes and captures a cancelled order) |
| `pay-refund-swapped-to-void` | `machine.ts` | swapped compensation | captured + cancelled: void instead of refund | K | REQ-PAY-7, REQ-SYS-4 (unit tests also fail) |
| `pay-void-swapped-to-refund` | `machine.ts` | swapped compensation | authorized + cancelled/failed: refund instead of void | S? | REQ-PAY-7 "void an authorization that was not captured"; no money moves, so only a check on voids or on `GET /payments` status (stays `pending`) can see it (unit tests also fail) |
| `pay-amount-off-by-one` | `worker.ts` | arithmetic | authorizes `amount_minor - 1` | K | REQ-PAY-4, REQ-SYS-3 (capture is not the full amount) |
| `pay-no-resume-after-restart` | `worker.ts` | restart resume removed | open-payment scan never runs | K | REQ-GEN-5 (in-flight payment after a kill stalls until the reservation expires) |
| `pay-outbox-mark-before-send` | `outbox.ts` | outbox ordering removed | outbox row marked published before the POST | K | REQ-EVT-9 (an event is lost whenever event-delivery is down or rejects) |

### inventory-service

| Id | File | Family | Mutation | Prediction | Requirement violated |
|---|---|---|---|---|---|
| `inv-reserve-boundary-gt` | `store.ts` | relational / boundary | reserve requires `available > quantity` | K | REQ-INV-1 (exactly-available quantity is rejected) |
| `inv-reserve-lost-update` | `store.ts` | lock removed | unlocked read of `available`, then write `read - quantity` | K | REQ-INV-2, REQ-SYS-2/3 (lost update under concurrent reserves; oversell) |
| `inv-dup-orderplaced-rereserves` | `store.ts` | idempotency removed | duplicate `OrderPlaced` re-claims the row and reserves again | K | REQ-INV-3, REQ-EVT-6, REQ-SYS-2 |
| `inv-cancel-tombstone-removed` | `store.ts` | tombstone removed | `OrderCancelled` before `OrderPlaced` leaves no tombstone | S? | REQ-INV-6; the stray reservation later expires and returns its stock, so only a check made before the TTL elapses sees it |
| `inv-ttl-env-ignored` | `config.ts` | ignored env config | `RESERVATION_TTL_MS` ignored (always 30000) | K | REQ-GEN-1, REQ-INV-1/4 |
| `inv-ttl-halved` | `store.ts` | boundary (TTL) | reservations expire after `TTL / 2` | K | REQ-INV-1 (and breaks `PAYMENT_DEADLINE_MS < RESERVATION_TTL_MS`) |
| `inv-expiry-not-resumed-after-restart` | `store.ts` | expiry-on-restart removed | sweeper ignores reservations created before the current process | K | REQ-INV-4, REQ-GEN-5 |
| `inv-expiry-returns-count` | `store.ts` | arithmetic | expiry returns `count(*)` instead of `sum(quantity)` | K | REQ-INV-2/4, REQ-SYS-2 (only for expired reservations with quantity > 1) |
| `inv-commit-expiry-boundary-lt` | `rules.ts` | boundary | commit treats `expires_at == now` as active (`<` vs `<=`) | **E** | none observable: a 1 ms tie between commit time and expiry time; "expiry time has passed" (REQ-INV-4) does not decide the tie, and the row lock keeps commit and expiry exclusive (unit tests fail: they pin the tie) |
| `inv-ack-before-commit` | `app.ts` | ack-after-commit removed | `POST /events` answers 200 before the transaction commits | S? | REQ-EVT-8; visible only if the service dies (or the transaction fails) between the ack and the commit |
| `inv-expiry-sweep-slow` | `expiry.ts` | boundary (sweep interval) | sweeper polls every 5000 ms instead of 200 ms | K | REQ-INV-4 (expire within 2 s) |

### event-delivery

| Id | File | Family | Mutation | Prediction | Requirement violated |
|---|---|---|---|---|---|
| `evd-publish-dedup-removed` | `db.ts`, `store.ts` | dedup removed | `event_id` not unique; re-publish creates new deliveries | K | REQ-DEL-2 |
| `evd-lane-order-reversed` | `store.ts` | per-key ordering removed | lane head is the latest pending event (`ORDER BY event_seq DESC`) | K | REQ-DEL-4 |
| `evd-backoff-cap-20s` | `backoff.ts` | boundary (backoff) | backoff cap 20 s instead of 2 s | S? | REQ-DEL-3 (cap at most 2 s); visible only through delivery latency after long fault periods |
| `evd-abandon-after-5` | `dispatcher.ts` | retry removed | delivery marked acked after 5 failed attempts | K | REQ-DEL-1, REQ-DEL-3 |
| `evd-route-cancel-missing-payment` | `envelope.ts` | routing | `OrderCancelled` not routed to payment-service | K | REQ-EVT-4, REQ-PAY-7 (unit tests also fail) |
| `evd-route-extra-confirmed` | `envelope.ts` | routing | `OrderConfirmed` also routed to inventory-service | S? | REQ-EVT-4 "and to no others"; inventory ignores the event, so only a routing check sees it (unit tests also fail) |
| `evd-ack-accepts-3xx` | `dispatcher.ts` | relational | 3xx counts as an acknowledgement | **E** | REQ-EVT-5 in principle, but no subscriber or the transport ever answers 3xx, so behavior is identical |
| `evd-no-restart-scan` | `dispatcher.ts` | restart resume removed | pending-lane scan never runs | K | REQ-DEL-1, REQ-GEN-5 (pending deliveries are not resumed after a kill; unit tests also fail) |
