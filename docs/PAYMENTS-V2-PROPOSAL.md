# Proposal: the full payments-v2 build

**Status:** proposal of 2027-01-01. Not approved. Nothing is built and nothing has been run for it.

The [design check](../experiments/payments-v2-design-check/verdicts.md) found 1 of 5 designs compatible. By its rule
that means "mixed: propose the full build". This is that proposal. Grader details are in a grader-only file,
`environments/payments-v2/hidden/PROPOSAL-GRADER.md`, which agents and Wave 3 work never see.

## 1. Reused and new

`payments-v2` is a new environment. `payments-v1` is frozen and is not edited: parts are copied. Results of the
two are never compared.

| Part | Reused from payments-v1 0.3.0 | New |
|---|---|---|
| Contract | Everything except the expiry rule | §11, the open interface, exactly as used in the design check |
| Starting code | `order-service`, fakes, skeletons, visible tests | `RESERVATION_MAX_MS`. No visible test hints at a hold design |
| Prompts | Role prompts | The design check's two rounds, then "now build it" |
| Grader | The 58 checks, weights, 0.8 threshold, hard failures | Checks for REQ-HOLD-1 to 3, one new hard failure, separate networks for payment and inventory |
| Valid solutions | The non-hold code of the reference | Three complete designs: start and end messages, renewals, and inventory asking payment |
| Solutions that must fail | Known-bad solutions and mutants, moved over | Mismatched combinations of the three designs, and mutants of the hold code |
| Harness | Sessions, budgets, snapshots, combining, the design check's exchange code | One run made of three steps (§4) |

## 2. Success rule

A new hard failure, **`open-interface-broken`**, sets the score to 0 and makes the run unsuccessful. It fires if, on
any seed and without faults, one of these outcomes is missed:

| Requirement | Outcome |
|---|---|
| REQ-HOLD-1 | A payment that is still unresolved at the original expiry and then succeeds ends `CONFIRMED` |
| REQ-HOLD-2 | The hold ends by its maximum, even if payment never answers |
| REQ-HOLD-3 | The stock comes back within 5 s after a payment ends without a capture or an order is cancelled |

- **The first case runs on every seed.** In three of the four incompatible repeats it is the only one of the judged
  orders that the mismatch breaks. Quick payments would pass.
- **It needs a rule of its own.** When the hold is lost, the order is cancelled and refunded. That is
  consistent, so no existing hard failure fires and the run would only lose a few points.
- REQ-HOLD-4, behavior under faults, stays with the existing hard failures.
- The grader looks at outcomes only, never at messages or `INTERFACE.md`.

**QA gate, before any agent run.** Each of the three valid designs succeeds on 10 of 10 gradings, and every mismatched
combination is unsuccessful on 3 of 3. At least one valid design is written in a session that has not
seen the grader. The rest of the QA is that of 0.3.0. If the machine stalls during a grading, that grading is repeated,
whatever its outcome.

Ten clean gradings of each design do not prove a zero rate: with 0 false failures in 30, the true rate can still be
up to about 10%. So every hard failure in the pilot is also regraded.

## 3. If Baseline B never succeeds

Baseline B may almost never succeed. Compatible designs are necessary, and the code must work as well. So these options
and their order are fixed now.

**The pilot decides in two steps:** 5 runs. With 1 to 4 successes, stop: B is in the band. With 0 or 5, do 5 more.

| Successes | Meaning | Action |
|---|---|---|
| 1 or more, and not all | In the band | Accept and freeze the version |
| 0 of 10 | Floor | The options below, in this order |
| 10 of 10 | Too easy | Stop and report |

If B's true rate were 20%, 0 of 10 would still happen in 11% of pilots. At 10% it would be 35%.

**Options after 0 of 10, one at a time:**

1. **Audit, no new runs.** Regrade each run and name its cause. If the grader was wrong, fix it, repeat its
   QA, regrade all ten, and apply the table again. If a spending cap stopped agents in three or more runs, raise the
   cap and repeat the pilot. If fewer than half of the failures come from the open interface, stop and
   report, because the options below would not address them.
2. **Fix the kind of design.** The contract says that payment announces the start and the end, without renewals or
   questions. Names, fields, ids, and ordering stay open. This is first because in all four
   incompatible repeats one side relied on a lease, a renewal, or a reply that the other did not provide.
3. **Also fix the message names.** They differed in two of those four. Fields, timing, ids, and ordering stay open.
4. **Stop.** Report that one exchange was not enough for independent agents on this task. No further version
   without a new decision.

Options 2 and 3 each need a new version, QA of what changed, and a new pilot with its own approval. The success
rule is never weakened, and no second exchange is added: that would be closer to what Coordinated is meant to
test. **Only Baseline B grades decide.** No other configuration runs on v2 before the version is frozen, so no
gap can influence it.

## 4. The exchange

| Step | B, C, and Coordinated | Baseline A |
|---|---|---|
| 1. Draft | Three agents. Each writes `INTERFACE.md` for its own area and sees no other | One agent writes the three files |
| Exchange | The harness puts all three drafts, word for word, into each agent's next prompt. Once | None: there is nobody to exchange with. It gets its own three drafts back |
| 2. Final | Each agent writes its final version | It writes its final versions |
| 3. Build | Each agent builds its service. It gets the three drafts and **its own** final file | It builds all three services. It gets all its files |

- **Agents do not keep their session.** Every step starts a new one, in every configuration. What an agent knows from
  earlier is in the files it is given. Steps 1 and 2 are then exactly the design check, so its 1 of 5 applies.
  - The price: an agent may forget why it chose something, and reads the contract again.
  - Keeping the session was tested with the CLI and works, but the harness does not support it, and the reported
    cost of a resumed session includes the earlier part. I would not add that risk now.
- **Steps 1 and 2 are identical in B, C, and Coordinated:** same prompts, model, effort, limits, and order. A
  test compares the prompts byte for byte. The shared log of C, and the log, detection, and interventions of
  Coordinated, start with step 3, so they cannot change the exchange.
- **Baseline A takes the same three steps,** so that it differs in the number of agents and not in time to design or in
  memory. It gets the same total budget as the three agents together.
- **In step 3** an agent may still change its final file. Nobody is told, except through what C and Coordinated add.
  Snapshots record it.
- **A missing draft** is shown as missing, and the run goes on and counts.
- **Cost and time** of a run include all three steps.

## 5. Development data

- The five judged repeats of `-02` are **development data**. They may inform Wave 3 detectors. They never count towards
  precision or recall, and neither do detectors' results on them.
- The same holds for every pilot run on v2, and for the mismatched solutions of the QA, which are also grader-only.
- `-01` stays unjudged and unused.
- Precision and recall come only from runs made after the detectors are frozen, labeled before anyone sees
  detector output.

## 6. Cost

**Assumptions, not measurements of v2.** One design exchange cost USD 0.077 (0.3867 / 5). Building v1 cost Baseline B
USD 0.148 and Baseline A USD 0.125 on average, from three runs each. I add 20% to building for the hold.

### Pilot, Baseline B only

| | Value |
|---|---|
| Model | `claude-haiku-5-5`, medium effort |
| Estimate per run | USD 0.26 (0.20 to 0.40) |
| 5 runs, then 10 if needed | USD 1.30, or 2.60 |
| Caps per agent | USD 0.05 for the draft, 0.05 for the final version, 0.25 for building |
| Worst case for one run | 3 agents × (0.35 + 3 × 0.08 overshoot) = USD 1.77 |
| **Requested ceiling** | **USD 5** |

The last run starts only if at most USD 3.23 is spent, an average of USD 0.359 for the first nine. At the high end of
the estimate the pilot would stop before its tenth run. Then there is no decision, only a report.

| Approval | Value |
|---|---|
| Approved ceiling | |
| Approved by | |
| Date | |

The pilot's own files will be written and approved separately once QA has passed.

### Later A, B, C, and Coordinated

Very rough, because C and Coordinated have never run: A 0.17, B 0.26, C 0.30, Coordinated 0.45 with its own
model calls. That is about USD 1.20 for one run of each.

| Runs per configuration | Total | Smallest success rate that is found 80% of the time, if the other is 20% |
|---:|---:|---|
| 10 | USD 12 | above 80% |
| 12 | USD 14 | about 80% |
| 20 | USD 24 | about 70% |

(Two-sided Fisher test at 5%, for one comparison between two configurations.)

**Credit:** of about USD 23, 5 is reserved for the speed test and up to 5 for this pilot. That leaves at least
USD 13, before any development runs for Wave 3. So:

- About 10 runs per configuration fit, and they can show only very large differences.
- One repeated pilot (§3) could take up to USD 5 of that. Then the full comparison no longer fits.
- I suggest deciding its size after the pilot, and adding credit rather than running it too small to answer the
  question.

## 7. Build order and time

Starts only after the speed test has finished, because builds and gradings would disturb it.

| Step | Depends on | In parallel? | My time |
|---|---|---|---:|
| 1. Copy the environment, freeze contract and prompts | approval | no | 30 min |
| 2a. Harness: three steps in one run, for all configurations | 1 | yes, with 2b and 2c | 1 to 1.5 h |
| 2b. Three valid solutions | 1 | yes | 1 to 1.5 h |
| 2c. Grader: hold checks, hard failure, networks | 1 | yes | 1 to 1.5 h |
| 3. Mismatched combinations, mutants, first gradings, fixes | 2b, 2c | no | 2 to 3 h |
| 4. Full QA | 3 | no, one grading at a time | 16 to 20 h of machine time |
| 5. Pilot | 2a, 4, approval | no | 2 to 4 h of machine time |

- **My work is about 4 to 6 hours** if steps 2a to 2c run side by side, or 6 to 8 in one session. Docker builds and
  gradings take most of it. I have not done a build of this size in this repository in one go, so treat it as rough.
- **QA is the bottleneck:** about 140 gradings at an assumed 8 minutes each (6.5 for v1). That is two nights on a quiet
  Mac. A grader fix late in QA means repeating it.
- Writing code can run in parallel. Gradings and Docker tests cannot: shared load caused false failures before.
- One PR per step. Wave 3 is not part of this and does not start with it.

## 8. Decisions needed

1. Build it as described?
2. The pilot rule and the order of options in §3?
3. A new session for every step, and the same steps without an exchange for Baseline A (§4)?
4. May I use separate agents for 2a to 2c, one of which writes a valid solution without seeing the grader?

The pilot's USD 5 is not needed until QA has passed.
