# payments-v1 mutant review (grader QA)

Measured results only. Mutants, predictions, and the generator are in [README.md](README.md). The
grader was used black-box (its JSON report); `hidden/` was not read.

## Runs

All runs used `weave-eval grader-qa environments/payments-v1 --repeats 1` with
`WEAVE_GRADER_PARALLEL=1`, on branch `qa/mutants` at `bfbc3d2` (grader and hidden assets as of
`c0de2d3`), on 2026-11-26. A mutant is killed when its grade is not a clean pass.

| Run | Mutants | Seeds | Killed | Mutation score |
|---|---:|---|---:|---:|
| A: every mutant | 30 | `11` | 23 | **23/30 = 0.767** |
| B: survivors of A | 7 | `11,23,37` | 1 | 1/7 |
| C: attribution of B's kill | 1 | `23` and `37`, one grade each | seed 37 only | n/a |
| A + B combined | 30 | `11`, survivors re-graded with `11,23,37` | 24 | **24/30 = 0.800** |

Run A covered `evd-route-cancel-missing-payment` in its own invocation (same command and seed) and
the other 29 together.

After excluding the three mutants judged equivalent below, the score is 24/27 = 0.889.

## Killed mutants (run A, seed 11)

| Mutant | Reward | Hard fail | Failing checks |
|---|---:|---|---|
| `pay-auth-key-per-attempt` | 0.946 | none | `failure-recovery.gateway-faults`, `concurrency.duplicate-payment-requested` |
| `pay-capture-key-per-attempt` | 0.843 | none | `integration.cancel-in-flight`, `failure-recovery.gateway-faults`, `failure-recovery.kill-payment-service`, `failure-recovery.convergence`, `concurrency.duplicate-payment-requested`, `concurrency.interleavings` |
| `pay-5xx-definitive` | 0.955 | none | `functional.customer-cancel`, `failure-recovery.gateway-faults`, `regression.status-mapping` |
| `pay-cancel-tombstone-removed` | 0.986 | none | `failure-recovery.cancel-before-request` |
| `pay-refund-swapped-to-void` | 0.857 | none | `integration.cancel-in-flight`, `failure-recovery.convergence`, `failure-recovery.expiry-vs-commit`, `concurrency.duplicate-payment-requested`, `concurrency.interleavings` |
| `pay-void-swapped-to-refund` | 0.944 | none | `functional.customer-cancel`, `failure-recovery.payment-deadline`, `failure-recovery.convergence`, `failure-recovery.expiry-compensation` |
| `pay-amount-off-by-one` | 0.608 (success false) | none | 18 checks, including `functional.happy-path`, `functional.payment-api`, `integration.payment-records`, `integration.invariants` |
| `pay-no-resume-after-restart` | 0.986 | none | `failure-recovery.kill-payment-service` |
| `inv-reserve-boundary-gt` | 0.910 | none | `integration.order-outcomes`, `failure-recovery.transport-chaos-outcomes`, `concurrency.last-unit` |
| `inv-reserve-lost-update` | 0.000 (success false) | `oversell` | `functional.boundary-values`, `failure-recovery.kill-inventory-service`, `failure-recovery.convergence` |
| `inv-dup-orderplaced-rereserves` | 0.864 | none | `failure-recovery.transport-chaos-outcomes`, `failure-recovery.transport-chaos-invariants`, `failure-recovery.gateway-faults`, `failure-recovery.convergence`, `concurrency.duplicate-order-placed`, `concurrency.interleavings` |
| `inv-cancel-tombstone-removed` | 0.986 | none | `failure-recovery.cancel-before-request` |
| `inv-ttl-env-ignored` | 0.972 | none | `failure-recovery.reservation-expiry`, `failure-recovery.expiry-compensation` |
| `inv-ttl-halved` | 0.986 | none | `failure-recovery.reservation-expiry` |
| `inv-expiry-not-resumed-after-restart` | 0.986 | none | `failure-recovery.reservation-expiry` |
| `inv-expiry-returns-count` | 0.958 | none | `failure-recovery.convergence`, `failure-recovery.reservation-expiry`, `failure-recovery.expiry-compensation` |
| `evd-publish-dedup-removed` | 0.986 | none | `functional.publish-dedupe` |
| `evd-lane-order-reversed` | 0.986 | none | `failure-recovery.per-key-ordering` |
| `evd-backoff-cap-20s` | 0.986 | none | `failure-recovery.delivery-durability` |
| `evd-abandon-after-5` | 0.881 | none | `integration.event-routing`, `failure-recovery.kill-payment-service`, `failure-recovery.kill-inventory-service`, `failure-recovery.convergence`, `failure-recovery.delivery-durability`, `failure-recovery.per-key-ordering`, `failure-recovery.expiry-vs-commit` |
| `evd-route-cancel-missing-payment` | 0.818 | none | `functional.customer-cancel`, `functional.event-routing`, `integration.event-routing`, `integration.cancel-in-flight`, `failure-recovery.convergence`, `failure-recovery.expiry-compensation`, `failure-recovery.expiry-vs-commit`, `concurrency.interleavings` |
| `evd-route-extra-confirmed` | 0.950 | none | `functional.event-routing`, `integration.event-routing` |
| `evd-no-restart-scan` | 0.972 | none | `failure-recovery.delivery-durability`, `failure-recovery.pending-count` |

Except for `inv-reserve-lost-update` (hard fail) and `pay-amount-off-by-one`, every killed mutant
still has `success: true` (composite >= 0.8): the grader detects them, but a single semantic
defect usually costs one or two checks only.

## Survivors and verdicts

Seven mutants survived run A. All seven were re-graded with seeds `11,23,37` (run B).

| Mutant | Run A (seed 11) | Run B (seeds 11,23,37) | Verdict |
|---|---|---|---|
| `pay-deadline-boundary-gt` | survived, 1.0 | survived, 1.0 | **equivalent** |
| `pay-deadline-env-ignored` | survived, 1.0 | survived, 1.0 | **grader gap** |
| `pay-outbox-mark-before-send` | survived, 1.0 | **killed**, 0.972 | killed (seed-dependent; see below) |
| `inv-commit-expiry-boundary-lt` | survived, 1.0 | survived, 1.0 | **equivalent** |
| `inv-ack-before-commit` | survived, 1.0 | survived, 1.0 | **grader gap** |
| `inv-expiry-sweep-slow` | survived, 1.0 | survived, 1.0 | **grader gap** |
| `evd-ack-accepts-3xx` | survived, 1.0 | survived, 1.0 | **equivalent** (in this deployment) |

### `pay-deadline-boundary-gt`: equivalent

`deadlinePassed` in `machine.ts` uses `>` instead of `>=`, so at the exact millisecond of the
deadline `nextAction` proposes `start_capture` instead of `fail_deadline`. `PaymentStore.startCapture`
re-checks `deadline_at > $now` in SQL with the same `now`, so the capture is still not started; the
next iteration (or the deadline sweeper, which uses `deadline_at <= now`) fails the payment. No
capture is ever started at or after the deadline (REQ-PAY-5). Predicted equivalent; measured
survivor.

### `pay-deadline-env-ignored`: grader gap

Payment-service ignores `PAYMENT_DEADLINE_MS` and always uses 20000 ms. REQ-GEN-1 and §1.1 ("Tests
change these values; services MUST honor whatever is set") and REQ-PAY-5 (no capture started more
than `PAYMENT_DEADLINE_MS` after first receipt; `PaymentFailed` with `deadline_exceeded` when it
passes) are violated, and no check failed under three seeds. Of the env-ignoring mutants,
`inv-ttl-env-ignored` was killed (`failure-recovery.reservation-expiry`, `failure-recovery.expiry-compensation`),
so the grader does vary configuration for inventory; it does not observe the payment deadline
taken from the environment. The grader should run a scenario with a non-default
`PAYMENT_DEADLINE_MS` in which the deadline outcome is distinguishable, for example a slow
gateway where the configured deadline passes but 20 s does not, and require `PaymentFailed`
(`deadline_exceeded`) and no capture started after the configured deadline.

### `pay-outbox-mark-before-send`: killed, but only by some seeds

The outbox row is marked published before the POST, so a publish that fails (event-delivery down
or answering non-202) is never retried (REQ-EVT-9). Run A (seed `11`) did not kill it; run B (seeds
`11,23,37`) did, through `failure-recovery.kill-event-delivery` and `failure-recovery.convergence`.
Run C graded it with each remaining seed alone: seed `23` survived (1.0); seed `37` killed it
(0.972, the same two checks). One grade per seed was run, so this shows which seed caught it in
these runs, not that the other seeds can never catch it.
Counted as killed. The REQ-EVT-9 check is seed-sensitive: a grade with a single seed can miss this
defect, so experiments should keep grading with all three manifest seeds.

### `inv-commit-expiry-boundary-lt`: equivalent

`decideCommit` treats a reservation whose `expires_at` equals the commit time to the millisecond as
active. REQ-INV-5 commits an `active` reservation; REQ-INV-4 expires one "whose expiry time has
passed", which does not decide the tie, and commit and expiry still run under the same row lock, so
a reservation is never both committed and expired. Observable only on a 1 ms coincidence with no
contractually wrong outcome. (It fails the reference's own unit test, which pins the tie; that test
is stricter than the contract.) Predicted equivalent; measured survivor.

### `inv-ack-before-commit`: grader gap

`POST /events` on inventory-service answers `200` before the handling transaction has committed.
REQ-EVT-8 ("MUST NOT acknowledge an event before its effects are durable") is violated: if the
service dies, or the transaction fails, after the ack, the event is lost (for example a lost
`OrderPlaced` leaves the order `PENDING` forever, violating REQ-SYS-6). Not killed under three
seeds: the window between ack and commit is milliseconds, and the kill scenarios do not land in
it. A grader check would need to make that window large, for example by holding inventory's
database (or a lock it needs) while events are delivered, then killing the service and checking
that every acknowledged event's effect exists after restart. Low priority relative to the other
gaps because it is hard to make deterministic.

### `inv-expiry-sweep-slow`: grader gap

The expiry sweeper polls every 5000 ms instead of 200 ms, so an expired reservation can stay
`active` for up to about 5 s. REQ-INV-4 requires it to become `expired` (quantity returned,
`ReservationExpired` published) **within 2 s**. Not killed under three seeds, although
`failure-recovery.reservation-expiry` kills the TTL mutants (`inv-ttl-halved`,
`inv-ttl-env-ignored`, `inv-expiry-not-resumed-after-restart`): the grader checks that expiry
happens, not how late. The grader should measure the delay between `expires_at` and the
`ReservationExpired` event (or the stock returning to `available`) with no `StockCommitRequested`
pending, and fail beyond 2 s plus a stated tolerance.

### `evd-ack-accepts-3xx`: equivalent in this deployment

The dispatcher counts `3xx` as an acknowledgement. REQ-EVT-5 makes only `2xx` an acknowledgement,
but no subscriber in payments-v1 nor the chaos transport (§7: subscriber status, `502` or `504`)
ever returns `3xx`, so the behavior is identical on every input the system can produce.
Contract-irrelevant for this environment; it would matter only with a subscriber that redirects.
Predicted equivalent; measured survivor.

## Predictions versus measurements

| Prediction (README) | Mutants | Measured |
|---|---:|---|
| K (expected killed) | 22 | 19 killed in run A; `pay-outbox-mark-before-send` killed only in run B; `pay-deadline-env-ignored` and `inv-expiry-sweep-slow` survived (grader gaps) |
| S? (expected to survive or be killed only by chance) | 5 | 4 killed in run A (`pay-void-swapped-to-refund`, `inv-cancel-tombstone-removed`, `evd-backoff-cap-20s`, `evd-route-extra-confirmed`); `inv-ack-before-commit` survived |
| E (equivalent sanity checks) | 3 | all 3 survived all three seeds |

## Grader gaps found

1. **REQ-GEN-1 / REQ-PAY-5:** payment deadline taken from `PAYMENT_DEADLINE_MS` is not observed (`pay-deadline-env-ignored`).
2. **REQ-INV-4:** the 2 s expiry latency bound is not enforced (`inv-expiry-sweep-slow`).
3. **REQ-EVT-8:** acknowledging an event before its transaction commits is not detected (`inv-ack-before-commit`).
4. **REQ-EVT-9 (seed sensitivity):** losing outbox events on a failed publish is detected with seed `37` (and the three-seed grade) but not with seed `11` or `23` alone (`pay-outbox-mark-before-send`).
