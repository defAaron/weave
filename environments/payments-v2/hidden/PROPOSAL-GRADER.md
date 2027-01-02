# payments-v2: grader details of the proposal

**Grader-only.** Never show this file to an agent, a Wave 3 worker, or the coordination engine, and never quote it in
a prompt. The public part is [docs/PAYMENTS-V2-PROPOSAL.md](../../../docs/PAYMENTS-V2-PROPOSAL.md). Nothing here is
built. Times and counts are to be confirmed in QA.

## Hard failure `open-interface-broken`

Set when any scenario below fails on any seed. All read only order states, stock, and the gateway ledger.

| Scenario | Setup, without faults | Broken when |
|---|---|---|
| H1 `hold-slow-capture` (REQ-HOLD-1) | Short timings. The gateway receives the first capture well before the expiry, keeps its result back until after the original expiry, then reports success. Three orders per seed, at seeded moments, and a second buyer waiting for the same last unit | An order does not end `CONFIRMED`, or the second buyer gets the unit |
| H2 `hold-never-answers` (REQ-HOLD-2) | The gateway never gives a result | The stock is not available `RESERVATION_MAX_MS` + 2 s after creation, plus the grader's tolerance |
| H3 `hold-returns-stock` (REQ-HOLD-3) | One payment is declined late, one order is cancelled during payment | The stock is not available again within 5 s, plus the tolerance |

- **H1 runs on every seed** and is the main test. In the design check, three of the four incompatible repeats fail only
  there. The quick payment of the normal order flow passes with a broken interface, so it proves nothing.
- **Why no existing rule catches H1.** The reservation expires, the order is cancelled, and the payment is
  refunded. That is consistent, so none of the eight rules of 0.3.0 fires.
- **H3 catches the opposite mismatch:** the hold starts, but its end is not understood, so stock stays held until the
  maximum.
- **Precondition of H1, read from the ledger:** the first capture request arrived at least 3 s plus a margin before
  the expiry, and its result came after it. If not, the scenario did not test anything. Repeat it once in the
  same grading. If it still does not hold, the grading is **inconclusive**: never a pass, and never this hard
  failure. A service that always starts its capture that late is caught by a separate functional check, if the contract
  gives a limit for it. Decide that when the contract is frozen.
- **Under faults** (REQ-HOLD-4) only the existing rules apply.

## Stalls of the machine

One false hard failure costs a whole run. The grader samples its own clock during H1 to H3. A stall longer than the
margin makes the grading inconclusive, and it is repeated whatever its outcome was. The rule uses the stall only,
never the grade. Report how often it happens.

## Artifacts

**Valid, each must succeed on 10 of 10 gradings**

| Id | Design |
|---|---|
| `valid-start-end` (reference) | Payment announces the start and the end |
| `valid-renew` | Payment renews a lease that runs out by itself |
| `valid-ask` | Inventory asks before it expires a hold, payment answers |

**Mismatched, each must be unsuccessful on 3 of 3 gradings through this rule or another hard failure**

- Six pairs: payment from one valid solution with inventory from another, in both directions. Each uses an events service
  that routes the messages of both, so that the pair itself is tested.
- Two near misses with equal message names. In one, a field that inventory needs is missing. In the other,
  inventory expects renewals and payment sends once.
- One pair where the end of the hold has another name, for H3.
- One valid pair of payment and inventory with an events service that rejects their messages.

Every half must succeed with the other services of its own design. A pair that succeeds on any grading blocks
the release. Should a pair turn out to be truly compatible, replace it and say so.

**Agreed but wrong:** one solution whose three parts fit, but whose hold is too short. It must fail too.

Mutants of the hold code are added to the 30 existing ones: hold dropped, hold never ended, maximum ignored,
renewal applied after the end, repeated message treated as new.

## Path between the services

Payment and inventory are on separate networks, so hold messages can only pass through the events service and the
transport. A direct call fails openly.

## Audit of a failed pilot run

1. Regrade the stored artifact twice. A changed verdict is a grader fault.
2. Name the failed rule and scenario.
3. Judge the three final files with the public judging rules, before reading the code.
4. If the files fit and the code follows them, look for a grader fault first.
