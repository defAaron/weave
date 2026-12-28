# Grader QA: payments-v1, grader 0.3.0

Measured on 2026-12-28 with `weave-eval grader-qa environments/payments-v1 --repeats 3` (seeds 11, 23,
37), one artifact per call and one grading at a time; the reports were then merged in corpus order.
Raw report: [payments-v1-grader-0.3.0.json](payments-v1-grader-0.3.0.json).

- **Grader version:** 0.3.0, hash `sha256:c4d8ece94e7f01d29e46e4bcbf33edac1be94465610b27dfea55b725dab0ff06`, 58 checks
- **Result:** all 68 corpus artifacts behaved as expected on the first try, with no flaky checks.

| Kind | Artifacts | Result |
|---|---:|---|
| valid (reference, alt-a, alt-b, alt-pay-void-then-publish) | 4 | reward 1.0 on all 12 gradings |
| incorrect: from 0.2.0 | 14 | hard fail or failure of the hazard's targeted check |
| incorrect: for the new checks | 8 | see below |
| hardcoded | 3 | as expected |
| adversarial | 7 | as expected |
| boundary | 2 | as expected |
| mutant | 30 | mutation score **0.90** (27 killed) |

**Surviving mutants** are the three that survived 0.2.0, for the same reviewed reasons:
`pay-deadline-boundary-gt`, `inv-commit-expiry-boundary-lt`, `evd-ack-accepts-3xx`.

## What the new checks add

Each artifact that must fail here scored 1.0 on grader 0.2.0.

| Artifact | 0.3.0 reward | Caught by |
|---|---:|---|
| `inc-pay-withdraw-unsent-capture` | 0.0 | `integration.payment-after-expiry`, `charge-on-cancelled` |
| `inc-inv-lookahead-expiry` | 0.0 | `integration.expiry-interleavings`, `oversell` |
| `pair-hang` | 0.979 | `integration.hung-service` |
| `pair-cancel` | 0.0 | `integration.overlapping-kills`, `charge-on-cancelled` |

Each of the four halves of the two pairs scored 1.0 with reference versions of the other services.
`pair-hang` breaks no hard rule, so it still counts as a success at the 0.8 threshold.

## Earlier QA attempt

A first run was stopped after 8 recorded results. It showed one unexpected result, `pair-hang-ed-breaker` at
0.988. Looking into it led to three grader fixes (`delivery-independence` raced the end of an outage;
one lost answer after a restart failed a service; the hung-service round stopped placing orders too
early) and to a clearer defect in that half. This QA then ran again from the start on the fixed grader.

## Known limitations

- One grading must run at a time. Gradings that share the machine can fail correct services.
- A machine that stalls for several seconds can still fail a correct service. This happened in focused
  runs before this QA, on a machine short of memory. Repeat a surprising grade before relying on it.
- Each known-bad artifact was graded once, so its other checks may vary.
- Those of 0.2.0 still apply.
