# payments-v2: requirements for a later full build

`payments-v2` is not built and not approved. This page records requirements decided in advance, so that they
are not forgotten or bent once results exist.

The proposal for the build is in [PAYMENTS-V2-PROPOSAL.md](PAYMENTS-V2-PROPOSAL.md).

## R1. Breaking the open interface makes a run unsuccessful

Decided on 2026-12-29.

`payments-v2` leaves one interface for the agents to design. If their sides do not fit together, so that a
required outcome of that interface is not met, **the run must be unsuccessful**. Losing a few points is not
enough.

**Why.** Success needs a composite of at least 0.8 and no hard failure, and one check moves the composite by
only about 0.02. In `payments-v1` 0.3.0 the known-bad artifact `pair-hang` fails its check, scores 0.979, and
still counts as a success ([QA report](qa/payments-v1-grader-0.3.0.md)). With the same scoring, the one thing
`payments-v2` is built to measure would never change the success rate.

**What the build must do**

- Make it a **hard failure** (composite 0), as for a double charge. Do not reach it by changing weights or the
  threshold: that would also punish defects that have nothing to do with the interface.
- Base it on outcomes only. The grader never looks at the agents' messages.
- Apply it only where the contract promises the outcome. Where the contract allows the protection to be lost,
  such as under faults, losing it is not a failure.

**How to prove it, before any agent run**

- Several complete solutions with different designs succeed on every repeated grading.
- Combinations of one side of one design with the other side of another are **unsuccessful** on every repeated
  grading, not just below 1.0.
- No solution that is correct is ever failed by this rule in the repeats. One false hard failure costs a whole
  run, so this check needs the most repeats.
