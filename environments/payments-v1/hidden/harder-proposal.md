# Proposal: a harder payments-v1

**Status:** decided on 2026-12-27 and built as version 0.3.0, after every pilot B run succeeded. Approved:
both hard failures, and grading the stored pilot work with 0.3.0. The [fallback](#fallback-a-version-where-agents-design-an-interface)
is an outline and needs its own approval.

**Grader-only content.** This file describes hidden scenarios. Keep it out of agent sandboxes, agent
and coordination prompts, the coordination engine, and the work of anyone building Stage 8. It was
kept on a local branch during the pilot and added here with the 0.3.0 change, without merging that
branch, so the file appears nowhere else in the history of `main`.

## Recommendation

If all three pilot B runs succeed, do two things together:

1. Add four hidden scenario families that test how the services behave as one system.
2. Turn two system requirements that already exist into hard failures.

The first without the second would not change the success rate, because of how the score is built
(see [Why new checks are not enough](#why-new-checks-are-not-enough)). `CONTRACTS.md`, the prompts, the
starting repository, the visible tests, and the 0.8 threshold all stay as they are.

## When to use this

| Pilot outcome | Action |
|---|---|
| All three B runs succeed | Use this proposal |
| B outcomes are mixed | Do not use it. Freeze the version, as [plan.md](../../../experiments/payments-v1-pilot-01/plan.md) says |
| B succeeds but some checks fail | Read those checks first. Real defects are already showing, and the hard failures alone may be enough |

The canary does not count. Three successes out of three is also weak evidence: a true success rate as
low as 37% still gives that result 5% of the time. So test the harder grader on the stored pilot work
before paying for new runs (step 4 of [Order of work](#order-of-work)).

## The calibration rule

**Difficulty is tuned only on whether Baseline B succeeds sometimes but not always.** The gap between
A and B is never a reason to revise, accept, or reject a version. Choosing the version that shows the
gap we hope for would be tuning towards the result.

- The recorded decision cites B grades only. A grades are reported, and change nothing about the version.
- When stored work is graded again, grade B first and write the decision down before grading A. In a
  pilot this is not possible, because A and B runs alternate and each is graded as it finishes.
- The same holds for Baseline C and Coordinated: neither is run on a version that is not yet frozen.

## Where services can fail to fit together

The contracts are complete. If every service met every requirement, the system would work, so each
failure is somebody's contract violation. The useful ones are those an agent **cannot see from its own
service**: they need another service's timing, retries, or failure to show up.

Baseline B agents are badly placed to find these. Each one's workspace holds only skeletons of the
other two services. In the canary, the payment and inventory agents both reported that the
end-to-end tests could not pass because of services outside their area. A single agent, or a
coordinated group that tests the combined work, can run the whole system.

## Proposed scenario families

All four use faults the grader can already inject: kill, pause, transport faults, gateway faults, and
the timing variables. None needs a change to the environment's own services.

### 1. A payment succeeds after its reservation has expired

- **Seam:** payment, inventory, and events all disagree for a while about one order.
- **Setup:** short timings, one unit in stock. With the order in `RESERVED`, stop `event-delivery` and
  deliver `PaymentRequested` directly to payment. Payment captures. The reservation then expires.
  Neither service can publish. Restart `event-delivery`, let the order settle, then place a second
  order for the same unit.
- **Expected:** the first order ends `CANCELLED` (`reservation_expired`) with one capture and one
  refund. The second ends `CONFIRMED`. This holds whichever event arrives first (contracts §9.2).
- **Gap today:** `expiry-vs-commit` accepts either `CONFIRMED` or `CANCELLED`, so the refund path is
  not always exercised. `expiry-compensation` expires the reservation before any payment exists.
- **Typical defect:** payment assumes that an expired reservation means nothing was charged.
- **Requirements:** REQ-INV-4, REQ-INV-5, REQ-PAY-7, REQ-EVT-9, REQ-SYS-3, REQ-SYS-4.

### 2. A service hangs instead of crashing

- **Seam:** how long one service takes to answer against how the events service waits and retries.
- **Setup:** pause `payment-service` for about 12 s while many orders arrive, and cancel some of them.
  Then resume it. Repeat with `inventory-service`.
- **Expected:** while payment hangs, new orders still reach `RESERVED`, and orders without stock are
  still cancelled. After it resumes, every order gets its correct outcome with at most one charge.
- **Gap today:** agent services are only killed, which fails fast. A hang uses the full 5 s limit
  on every attempt. The grader's README lists REQ-EVT-5 redelivery after a slow subscriber as untested.
- **Typical defect:** one small worker pool is shared by all subscribers, so a hung one blocks the rest.
- **Requirements:** REQ-EVT-5, REQ-EVT-6, REQ-DEL-3, REQ-DEL-5, REQ-PAY-3, REQ-PAY-6.

### 3. Several services fail while orders are being cancelled

- **Seam:** a cancellation has to undo work in two services, and both may be down.
- **Setup:** orders, cancels, and declines, with some gateway responses lost. Kill two or three agent
  services in overlapping windows and restart them in a seeded order. Keep the total downtime below
  the payment deadline and the reservation lifetime.
- **Expected:** a cancel answered `200` ends `CANCELLED` with no net charge and its stock returned.
  Every other order gets its normal outcome.
- **Gap today:** the three kill scenarios stop one service at a time and contain no customer cancels.
- **Typical defect:** after a restart, a service resumes the payment but forgets the pending cancel.
- **Requirements:** REQ-GEN-5, REQ-EVT-9, REQ-DEL-1, REQ-INV-6, REQ-PAY-1, REQ-PAY-7, REQ-SYS-6.

### 4. Generated interleavings around the expiry time

- **Seam:** cancel, capture, commit, and expiry compete for the same order and the same last units.
- **Setup:** the existing generated-interleaving test, moved to the short timings. Orders, cancels,
  and short outages are placed so that payments and commits land close to the expiry time.
- **Expected:** only the invariants and the promise made by each cancel response. Several outcomes are
  valid here, so no exact outcome is asserted.
- **Gap today:** interleavings run only with the 30 s reservation lifetime, and their orders and
  cancels are all issued within about 4 s. Expiry does not take part.
- **Typical defect:** stock is returned twice, or sold after it was returned.
- **Requirements:** REQ-INV-2, REQ-INV-4, REQ-INV-5, REQ-EVT-7, REQ-SYS-1 to REQ-SYS-4.

## Tighter invariants

| Change | Basis | Today |
|---|---|---|
| **Hard failure `stuck-order`:** an order is not terminal 60 s (plus the existing 10 s tolerance) after faults stop | REQ-SYS-6 | Fails checks only |
| **Hard failure `confirmed-without-charge`:** a settled `CONFIRMED` order has no capture | REQ-SYS-3 | Fails checks only |
| Every cancelled order has no open authorization, in every scenario | REQ-PAY-7 | Checked in some scenarios |
| For every settled order, `GET /payments` agrees with the ledger: `captured` after a kept capture, `refunded` after a refund | §6.1, REQ-PAY-4, REQ-PAY-7 | Checked in some scenarios |

`stuck-order` must wait for the full time limit. The grader currently stops waiting after 20 s without
progress, which is too early for a hard failure.

## Why new checks are not enough

Success needs a composite of at least 0.8 and no hard failure. The `integration` criterion has 8
checks and a weight of 0.25. With the four families added as four checks, each of its 12 checks is
worth about 0.021. **A system that failed all four would still score 0.917 and count as a success.**

The mutant review found the same thing: nearly every mutant it caught still had `success: true`.

New families therefore change the success rate only when they expose a hard failure. The existing
ones cover double charges, overselling, lost confirmed orders, and money kept on a cancelled order.
The two new ones cover the remaining serious outcomes. I would not raise the 0.8 threshold or change
the weights: the calibration rules do not list either, and both would also punish small defects that
have nothing to do with coordination.

## Rules for accepting a new check

1. It traces to a numbered requirement that already exists. If the contract is unclear, drop the check.
2. The reference and both alternative implementations pass it on repeated runs, with no flakiness.
3. At least one deliberately broken artifact passes grader 0.2.0 and fails the new check. Otherwise the
   check adds nothing.
4. For at least two families, that artifact is a **pair**: two services that each pass with the
   reference versions of the others, and fail together. This is the direct test of "do not fit together".
5. The families are fixed before anyone looks at which pilot runs they fail. They are not tuned to a
   particular agent's code. I skimmed the canary's code while writing this, and no family targets
   something I saw there.

## Order of work

1. Finish the pilot on version 0.2.0. Change nothing under `environments/` until then, because any
   change there alters the environment hash.
2. Get approval for this proposal.
3. Build the families, the hard failures, and their broken artifacts. Bump the environment and the
   grader to 0.3.0. Run the full grader QA.
4. Grade copies of the three stored B runs with 0.3.0 and apply the table below. Record the decision,
   then grade the three A runs for the record. This costs no API spend, and the task the agents were
   given has not changed. Treat it as calibration, never as a result.
5. If B is in the band, run a new small pilot on 0.3.0, with its own budget approval. The stored runs
   were selected because they all passed 0.2.0, so they cannot confirm the band themselves.
6. Freeze the version once B succeeds sometimes but not always in that new pilot.

| Stored B runs that succeed on 0.3.0 | Action |
|---|---|
| 1 or 2 of 3 | In the band. Go to step 5 |
| 3 of 3 | Still too easy. Stop, and consider the fallback below |
| 0 of 3 | Audit the failures by hand. Fix any grader fault and grade again. If the failures are real, version 0.3.0 is too hard: remove a scenario family and grade again |

Three runs give a rough signal only, which is why step 5 comes before the freeze.

## Risks

- **It may still be too easy.** With a complete contract, a strong model may get every service right on
  its own, and a harder grader cannot change that. The fallback below is for this case.
- **Coordination may not fix these failures either.** The coordinated setup tests the combined work with
  the visible tests, and those contain no faults. That is a possible finding, not a reason to change
  the visible tests here.
- **False failures.** Families 2 and 4 depend most on timing, so they need the most repeated QA runs.
- **Grading takes longer.** By how much is not measured.

## Considered and rejected

| Idea | Why not |
|---|---|
| Make the contracts or prompts less precise | Forbidden by the calibration rules |
| High-load or throughput tests | The contracts state no load target |
| Restart PostgreSQL during a run | The contracts promise recovery from service kills, not database restarts |
| Check event payloads and `producer` in transit | Needs a change to `chaos-transport`, which is part of the agents' repository |
| More single-service edge cases | Harder, but not something coordination should fix |

## Fallback: a version where agents design an interface

Use this only if all three stored B runs still succeed on 0.3.0, or every B run in the new pilot does.

Today the contracts settle every interface, so an agent that follows them needs nobody else. The
fallback leaves one named interface for the agents to design, and says so. It is a different task, so it
gets a new environment id, `payments-v2`, and no comparison with `payments-v1`.

### What is open

One new behavior: **a reservation must not expire while its payment is being completed.** Payment has to
tell inventory that a payment is under way and how it ended, and events has to carry those messages. All
three roles are involved.

| Fixed by the contracts | Designed by the agents |
|---|---|
| Legacy order API, stock API, payment API, gateway, timing variables | Which messages payment and inventory exchange |
| All existing events, their envelope, and their routing | Names, fields, and number of those messages |
| New messages travel through `event-delivery` and `chaos-transport` | Whether inventory is told, asks, or has its hold renewed |
| The required outcomes, as numbered requirements | How the new messages are identified, ordered, and deduplicated |

The prompts and the contracts would both state it plainly, for example:

> The message between payment-service and inventory-service that protects a reservation during payment is
> **deliberately not specified**. The payment, inventory, and events agents must design it. No name,
> field, or message count is graded. Only the outcomes in REQ-HOLD-1 to REQ-HOLD-4 are graded, and any
> design that meets them passes.

Draft outcomes, with exact values to be set when it is built:

- **REQ-HOLD-1.** If a capture starts at least a stated margin before the reservation would expire, and no
  fault delays the new messages, the order is not cancelled by expiry while that capture is unresolved.
- **REQ-HOLD-2.** No reservation is held longer than a stated maximum, even if payment never returns.
- **REQ-HOLD-3.** When a payment fails or is cancelled, its stock is available again within a stated time.
- **REQ-HOLD-4.** Under any faults, all existing system invariants still hold. Losing the protection is
  allowed then; charging twice, overselling, or keeping a cancelled customer's money is not.

### How to grade it fairly

1. **Grade outcomes only.** The grader reads order states, the gateway ledger, stock, and timing. It
   never reads, checks, or sends one of the new messages.
2. **Faults ignore message content.** Kills, pauses, and transport faults apply to any design. The
   transport already forwards bodies unchanged. Checks that audit event types and ids would cover the
   existing events only.
3. **Enforce the path, not the design.** Put payment and inventory on separate networks, so that messages
   can only travel through events and the transport. A shortcut then fails openly and needs no detection.
4. **Prove that different designs pass.** Before any run, at least three complete solutions must reach
   full score: payment announces start and end; payment renews the hold periodically; inventory asks
   before it expires a hold. At least one should be written by someone who has not seen the grader.
5. **Prove that mismatches fail.** Combine payment from one of those solutions with inventory from
   another. These mixtures must fail REQ-HOLD-1, and each full solution must pass it.
6. **Audit every failure in the first pilot.** If a design meets the outcomes and still fails, that is a
   grader fault: fix it, bump the version, and grade every run again.
7. **Describe designs separately.** Whether the agents' designs matched can be reported, but it never
   enters the score.

### The open problem: Baseline B has no way to agree

B's agents cannot see each other's work or exchange messages. They could match only by guessing alike. If
B then never succeeds, the version is outside the band, and the finding would be trivial: agents that
cannot communicate cannot agree.

**Suggested answer:** one fixed exchange, identical in every multi-agent configuration. Each agent first
writes a short `INTERFACE.md` in its own area. The harness then gives every agent all three, once. Nobody
resolves differences for them. B can succeed if its agents adapt to what they read, C adds the
shared log, and Coordinated adds detection and corrections.

This changes what Baseline B means in [EVALUATION.md](../../../docs/EVALUATION.md) §7, and it needs work on the
harness. It has to be decided before the fallback is built. Whether it puts B in the band is unknown,
and the calibration rule above applies to it unchanged.
