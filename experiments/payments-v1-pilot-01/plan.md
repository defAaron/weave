# payments-v1 pilot 01: calibration of Baselines A and B

**Status:** finished on 2026-12-27. All six runs are recorded [below](#pilot-record). Decision: too easy, so the
version is not frozen. All three B runs also pass the harder grader 0.3.0. Everything here is calibration, not a result.

Stage 5, step 2 of [ROADMAP.md](../../docs/ROADMAP.md). Follows the lifecycle in
[WORKFLOW.md §3](../../docs/WORKFLOW.md#3-evaluation-experiment-lifecycle).

## Purpose

The pilot answers four questions. It does **not** test whether one configuration beats another.

1. Does the whole path work: launch, build, test, combine, grade, store?
2. Is `payments-v1` in a useful difficulty band, or do agents always fail or always succeed?
3. How much do score and cost vary between runs, so the real experiment can be sized?
4. What does each configuration spend, by token type, and is that data complete enough to compare?

With three runs per configuration, any A-versus-B difference is noise for reporting purposes. No
pilot number is published as a result.

## Blockers to clear first (no API spend)

| # | Gap | Evidence | Fix | Done when |
|---|---|---|---|---|
| 1 | Agents cannot install dependencies | `npm ci` fails in `weave/agent-sandbox:0.1.0` with no network. Agents get `provider_only` egress, whose allowlist is `api.anthropic.com`, so the npm registry is blocked too. Every prompt tells them to run `npm ci` | Put an offline npm cache for the lockfile in an environment-specific image. Do not allowlist the registry: that opens a path out | Blocker 3's check passes |
| 2 | No PostgreSQL is running in the sandbox | `pg_isready` reports no response. The image has the binaries, and the prompts only say a server must be reachable | Start a server before the agent, or say in the prompt how to start one | Blocker 3's check passes |
| 3 | Nothing proves an agent can finish the task's own checklist | Gaps 1 and 2 were not caught by a test | Add a scripted-agent test running `npm ci`, `npm run build`, `npm test`, `scripts/dev-up.sh`, and `npm run test:e2e` under the real sandbox settings | The steps that should pass on the starting repository pass in CI. For blockers 1 to 3 they do, on Linux CI too (PR #5, merged on 2026-12-16). The base images come from Amazon's public mirror |
| 4 | No experiment runner. **Cleared** | `weave-eval run` did not exist | Stage 5, step 1 | A scripted run goes from launch to stored grade: `experiments/scripted-pipeline/` |
| 5 | No step combines three agents' revisions | Specified in ARCHITECTURE.md; no code in `packages/` | Apply each agent's owned paths to the base commit in a fixed order. Record edits outside owned paths as a combination failure | Unit tests cover clean, overlapping, and out-of-bounds changes |
| 6 | Reasoning effort is not pinned | `ClaudeCodeAdapter` has no effort option, so runs use the CLI's default | Pass `--effort` (listed in CLI 2.1.332's help), verify it takes effect, record it in the run manifest. Set to `medium` | The manifest shows the effort used |
| 7 | Prompts can cross Haiku's 100K-token price step | Above 100K tokens every rate is five times higher. `ClaudeCodeAdapter` does not set a compaction window | Pass `--autocompact 100000` to every agent. That is the lowest value CLI 2.1.332 accepts, so check that it compacts before the step and not after it | A test covers the flag, and the canary shows no request above 100K tokens, or records that this cannot be observed. With the flag, the CLI normally compacts at about 67K tokens, seen only against a fake server. One very large turn, a compaction request that includes one, or repeated compaction failures can still cross 100K |

The Linux CI failure that was also a blocker is fixed and merged.

Fixing 1 and 2 changes the environment, so its version and content hash change. That is allowed:
the environment is not frozen until this pilot is done. Baseline C is left out because the pilot
does not need it. The runner supports it, including its shared log (`WEAVE_DECISION_LOG`).

## Design

The runs are defined in [canary.yaml](canary.yaml) and [pilot.yaml](pilot.yaml). The runner refuses
to start either one without a filled-in approval block; both are now approved. Their two spends share
one ceiling.

| Setting | Value |
|---|---|
| Configurations | Baseline A (one agent, whole task); Baseline B (three agents, one service each) |
| Runs | 3 per configuration, 6 in total, in the order A B B A A B |
| Model | `claude-haiku-5-5` for every agent |
| Context | Same auto-compaction window for every agent, set to keep prompts under 100K tokens |
| Effort | `medium` for every agent in every run, canary included |
| CLI and image | Claude Code 2.1.332 in `weave/payments-v1-agent:0.2.0-claude`, named in the experiment file; image id recorded per run and the same for all of them |
| Grader | 0.2.0, seeds 11, 23, 37 |
| Success | No hard failure and composite of at least 0.8 |
| Budget rule | Equal **total** spend per run: A gets USD 0.75; B gets USD 0.25 per agent |
| Wall clock | 5400 s per run, from the manifest |
| Tool calls | Manifest sets 800 per agent. B therefore gets 2400 in total and A gets 800. Raise A to 2400 so this does not bias the comparison |

**Why Haiku 5.5:** the whole pilot has to fit in USD 5, and Haiku is the cheapest current Claude
model. It may be too weak for this task. The canary is the first sign of that, and it comes before
most of the spend.

**Known limits of the design**

- B's split is fixed. If one agent finishes cheaply, the others cannot use what it left.
- Both configurations get the same wall clock, but B works in parallel. A may hit the time limit
  first. Report termination reasons next to scores.
- A hard failure sets the composite to 0, so scores may cluster at two values. Always report the
  per-criterion scores as well.
- Compaction discards detail, and A holds all three services in one context, so it will probably
  compact more often than B's agents. Report compactions per agent if the CLI exposes them.

## Cost estimate

**No run of this size has been made.** The only measured agent runs were two-line tasks costing
about USD 0.0005 each, which say nothing about this one. The figures below are assumptions
multiplied by list prices. The caps are what limit the spend.

| Haiku 5.5, USD per million tokens | Input | Output | Cache read | Cache write |
|---|---:|---:|---:|---:|
| Prompt up to 100K tokens | 0.10 | 0.50 | 0.01 | 0.125 |
| Prompt above 100K tokens | 0.50 | 2.50 | 0.05 | 0.625 |

Cost = calls × average context × cache read, plus new context × cache write, plus output × output
price. "Compacted" limits the average context to 70k and uses the lower prices. "Not compacted"
uses the higher prices for the whole agent when its average context is above 100k.

| Scenario | Agent | Model calls | Average context | New context | Output | Compacted | Not compacted |
|---|---|---:|---:|---:|---:|---:|---:|
| Low | A | 90 | 80k | 140k | 70k | 0.12 | 0.12 |
| Low | B, each | 40 | 50k | 70k | 30k | 0.04 | 0.04 |
| Middle | A | 200 | 130k | 300k | 170k | 0.26 | 1.91 |
| Middle | B, each | 90 | 90k | 140k | 70k | 0.12 | 0.13 |
| High | A | 400 | 200k | 700k | 350k | 0.54 | 5.31 |
| High | B, each | 180 | 150k | 280k | 150k | 0.24 | 1.90 |

| Six runs, USD | Low | Middle | High | With caps |
|---|---:|---:|---:|---:|
| Compacted | 0.74 | 1.83 | 3.75 | about 4.50 |
| Not compacted | 0.77 | 6.94 | 33.04 | about 4.50, with A stopped early |

The compacted figures leave out the cost of writing the summaries. Without compaction, A would
probably hit its cap while B would not, and the pilot would measure the price step instead of the
agents. That is why blocker 7 comes first.

**Time:** agents take at most 9 hours for six runs (6 × 5400 s). Grading took about 4.3 minutes
per pass in grader QA (768 s for three repeats of the reference). That was for a working
solution. Weak ones take longer, because the grader waits out its time limits: a scripted run that
implements almost nothing took about 22 minutes (1295 s). Allow about 2 hours for six.

## Spending controls

1. **Per agent:** pass `--max-budget-usd` (0.75 for A, 0.25 for each B agent). The CLI checks it
   after each call, so each agent can overshoot by less than the price of its last call. Harness
   token and cost budgets cannot stop a run part-way, because usage arrives only at the end.
   - Against the fake API, seven agents went over by USD 0.004 to 0.006, with a last call of 0.015.
   - Worst case at list prices, for a prompt of up to 100K tokens: about USD 0.08 per agent (the CLI
     allows 128,000 output tokens per call), so 0.23 for a B run. Above 100K tokens prices are five
     times higher, for example 0.45 for one call with a 200K prompt.
2. **Whole pilot:** the runner adds up reported cost, canary and invalid runs included, and refuses to
   start a run if spend so far plus that run's cap would pass USD 5. An agent whose cost is unknown
   counts at its full cap for this check only. So one or more such agents can end the pilot early.
   The sum comes from the stored runs, so a restart does not reset it, as long as the canary and the
   pilot use the same `--runs-dir`. Only the overshoot of the last run can pass USD 5.
3. **Account:** set a USD 5 spend limit on the API workspace, or load only USD 5 of prepaid credit
   with auto-reload off. This is the backstop, because it does not depend on this code and covers
   the overshoot in 1.
4. `--max-turns` is set as a second limit against loops, to the same number as the tool-call limit.

## Grading rules

**A setup failure is never a score of 0.** The frozen grader reports "does not build" whether the
code or the setup is at fault. The runner therefore settles it around the grader:

1. Before any run and before any grading, Docker must answer and the grader's base images
   (`node:22-slim`, `postgres:16`) must be present locally. If not, nothing starts.
2. Their digests are stored with every grading attempt, in `grading-attempts.jsonl`. They must be the
   same after grading.
3. If the grader reports a build failure, the untouched starting repository is built, without
   Docker's layer cache, and started the same way. If that fails too, the run stays ungraded, the
   experiment stops, and running the same command again retries the grading.
4. If the starting repository works, the code is graded once more, and that grade counts. A build
   failure is the agent's only if it happens both times.

**Edits outside an agent's area.** The run stays valid and unsuccessful, with no score. If such edits
are the only reason the combination failed, the work is also graded with just those edits dropped.

- This diagnostic grade is stored apart (`diagnostic-grade.json`). It is never a success and is left
  out of every score, success rate, and comparison.
- There is none if agents also changed the same file differently: somebody would have to choose.
- Report, per configuration, how many valid runs had such edits, and which files. `weave-eval run`
  prints this after the run list.
- It costs no API spend, but up to about 22 minutes of grading per affected run.

## Sequence

1. Clear all blockers. Run A and B end to end with the scripted agent. No spend. Fetch the grader's
   base images: `docker pull node:22-slim` and `docker pull postgres:16`. Do not fetch them again
   until the pilot is over.
2. **Canary:** one Baseline B run, capped at USD 0.10 per agent (0.30 total). It checks the pipeline,
   the context limit, and token reporting. It is excluded from every calculation, and agents may
   stop at the cap.
3. One A run and one B run at the full caps (`--max-runs 2`). Stop and review cost, traces, and grades by hand.
4. The other four runs, only if step 3 passes the stop rules.

**Stop the pilot if:** an agent cannot build or test; isolation or egress checks fail; a stored
artifact gets a different grade when graded again; more than one run ends in
`environment_failure`; or the ceiling would be passed.

## What is recorded

Per run: composite and per-criterion scores, hard failures, visible-test result, cost, tokens, tool
calls, wall clock, termination reason per agent, combination outcome, edits outside an agent's area
with their diagnostic grade, digests of the grader's base images, and per agent
whether its database was lost. An agent that deletes `/tmp/*` or stops PostgreSQL has lost its database
for good: nothing restarts it. The run stays valid and is reported with that label. See
[ARCHITECTURE.md](../../docs/ARCHITECTURE.md#the-experiment-runner). Invalid runs are kept and
reported, not deleted.

### Token and cost comparison

| Measure | Definition |
|---|---|
| Tokens per run | Sum over the run's agents, kept as four separate counts: input, output, cache write, cache read |
| Cost per run | Sum of the CLI's reported `total_cost_usd` (list price, not an invoice) |
| Cost per successful run | Total cost of all valid runs, failures included, divided by successful runs. "Undefined" if none succeed |
| Token ratio | Mean B tokens divided by mean A tokens, for each of the four types |
| Capped runs | Runs where any agent stopped on its budget, shown next to every cost figure |

- **Do not lead with one combined token total.** Cache reads cost a tenth of normal input and will
  probably dominate the count.
- Cost is the main comparison. Tokens explain it and stay comparable if prices change.
- Capped runs understate what finishing would have cost. Report their number, and do not treat their
  cost as the cost of the task.
- Totals include auxiliary calls the CLI makes. Missing usage is recorded as unavailable, never
  estimated.
- The full experiment uses the same measures for Baseline C and the coordinated configuration, and
  adds coordination-engine tokens as their own line.

## Canary record

**A pipeline check, not a result.** It is one run at a lower cap than the pilot's. It is excluded from
every score, success rate, cost average, and comparison, and it does not count as one of the pilot's
B runs. Its cost does count toward the shared ceiling.

| Field | Value |
|---|---|
| Run | `payments-v1-pilot-01-canary-01-baseline-b`, 2026-12-27 |
| Outcome | Completed; the three agents' work combined; graded once by grader 0.2.0 with seeds 11, 23, 37 |
| Grade | Success, composite 1.0, 54 of 54 checks, no hard failure, no tamper flag |
| Cost | USD 0.1744 of 0.30: payment 0.0997, inventory 0.0428, events 0.0319 |
| Capped agents | None. All three ended as `completed`. Payment came within USD 0.0003 of its 0.10 cap |
| Tokens | Input 16,643; output 222,104; cache write 315,230; cache read 2,226,510 |
| Compactions | Payment 2, inventory 1, events 0. They started at 93,390, 68,125, and 67,592 tokens |
| Time | Agents about 11 minutes, grading about 5 minutes |

What it was for:

| Question | Answer |
|---|---|
| Does the pipeline work with the real CLI? | Yes, from launch to stored grade, for Baseline B. Baseline A has not run with the real CLI |
| Did any request pass 100K tokens? | No sign of it. Each agent's reported cost equals the low rates times its tokens, the check described in [claude-code.md](../../docs/providers/claude-code.md) |
| Are tokens and cost reported? | Yes, all four token types and the cost, for every agent |

A perfect grade may mean the task is too easy. One run cannot show that, and the canary is not used
to decide it. The pilot's B runs are, under the rules below.

## Pilot record

**Calibration, not a result.** These six runs show whether the task is in a useful difficulty band. They
are not evidence about A versus B, and no number here may be quoted as a finding.

All six ran on 2026-12-27 with environment and grader 0.2.0, seeds 11, 23, 37. All were valid, combined
without edits outside an agent's area, and were graded once. No agent was capped or lost its database.

| Run | Success | Composite | Failed check | Cost, USD | Agent time, s |
|---|---|---:|---|---:|---:|
| 01, Baseline A | yes | 0.988 | `failure-recovery.payment-deadline-held` | 0.1029 | 673 |
| 02, Baseline B | yes | 1.000 | none | 0.1391 | 373 |
| 03, Baseline B | yes | 0.988 | `failure-recovery.payment-deadline-held` | 0.1727 | 568 |
| 04, Baseline A | yes | 0.988 | `failure-recovery.kill-event-delivery` | 0.1564 | 975 |
| 05, Baseline A | yes | 0.988 | `failure-recovery.payment-deadline-held` | 0.1157 | 740 |
| 06, Baseline B | yes | 0.988 | `failure-recovery.payment-deadline-held` | 0.1328 | 380 |

No run had a hard failure or a tamper flag. Agent time is the longest agent's wall clock, as the harness
measured it. It leaves out grading.

| Run | Input | Output | Cache write | Cache read | Compactions |
|---|---:|---:|---:|---:|---:|
| 01, Baseline A | 10,430 | 135,826 | 161,697 | 1,369,340 | 2 |
| 02, Baseline B | 9,488 | 153,588 | 294,753 | 2,446,608 | 2 |
| 03, Baseline B | 13,479 | 211,564 | 376,166 | 1,856,766 | 4 |
| 04, Baseline A | 21,399 | 193,291 | 329,990 | 1,634,731 | 4 |
| 05, Baseline A | 31,010 | 156,173 | 216,669 | 746,228 | 3 |
| 06, Baseline B | 4,178 | 154,653 | 281,291 | 1,987,754 | 2 |

Every agent's reported cost equals the low rates times its tokens, so there is no sign of a request above
100K tokens. The six runs cost USD 0.8195. With the canary, USD 0.9939 of the USD 5 ceiling is spent.

**Decision: too easy.** All three Baseline B runs succeeded (1.000, 0.988, 0.988), which is the first row
of [the table below](#decisions-after-the-pilot): add hidden scenario families or tighten invariants. The
decision rests on the B grades alone. The A grades are recorded and played no part in it. Three successes
in three runs are weak evidence, so the next version is tried on the stored B runs before anyone pays for
new ones.

### Audit of the two failed checks

**Both failures are grader faults, not agent defects.** On 2026-12-27, copies of three stored runs were
graded three more times each with the same grader 0.2.0 and the same seeds. Nothing under `runs/` changed.

| Run | Stored grade | Repeats | Check whose result changed |
|---|---|---|---|
| 01, Baseline A | 0.988, seed 23 failed | 0.988 (seeds 11, 23), 0.988 (all three), 0.988 (all three) | `payment-deadline-held` |
| 02, Baseline B | 1.000 | 0.988 (seed 11), 1.000, 1.000 | `payment-deadline-held` |
| 04, Baseline A | 0.988, seeds 23 and 37 failed | 1.000, 1.000, 1.000 | `kill-event-delivery` |

- **Stop rule.** Results changed between repeats of the same code, which the stop rules above list as a
  reason to stop. No more paid runs may use grader 0.2.0.
- **`failure-recovery.payment-deadline-held`:** the check assumed an order of two steps that
  `CONTRACTS.md` leaves open. A service that takes the other order is right, but passed or failed by a
  narrow margin of time.
- **`failure-recovery.kill-event-delivery`:** the check assumed that the grader's own steps are quick. Run
  04 was graded while the machine was slow (461 s; the other five took 292 to 322 s). What slowed it is
  not known. Slowing those steps on purpose brought the failure back in three of five tries. In the one
  traced in full, the late event was waiting in the environment's own order-service, and the order then
  expired as `CONTRACTS.md` requires. The reference passed under the same delay, because it finishes
  orders sooner and none was caught halfway. Run 04 is slower but within the contract.
- **Effect on the pilot:** none on success or on the decision. Each check moved a composite by 0.012, and
  every run is far above 0.8.

Grader 0.3.0 fixes both.

### B runs graded again on grader 0.3.0

After its full QA ([record](../../docs/qa/payments-v1-grader-0.3.0.md), in the pull request that adds
0.3.0), grader 0.3.0 graded copies of the three stored B runs on 2026-12-28, three times each. The
artifact hashes match the stored grades, and `runs/` was not changed. No API spend.

| Run | Composite, three gradings | Success | Failed checks | Hard fails |
|---|---|---|---|---|
| 02 | 1.000, 1.000, 1.000 | yes | none | none |
| 03 | 1.000, 1.000, 1.000 | yes | none | none |
| 06 | 1.000, 1.000, 1.000 | yes | none | none |

**Decision: 0.3.0 is still too easy.** Three of three B runs succeed, so by the approved proposal's
table: stop, and consider the fallback. This was written before any A run was graded on 0.3.0.

- No new pilot is drafted, because B is not in the band.
- The fallback and Wave 3 are not started. Both need their own decision.
- The four new scenario families do catch real defects: grader QA has artifacts that score 1.0 on 0.2.0
  and fail them. The new checks found no such defect in these three B runs.
- Three runs are a small sample, and they were already known to pass 0.2.0. Like the pilot, this is
  calibration, not a result.

**A runs, for the record only.** Graded once each after the decision above was committed, and no part of
it. The hashes match here too.

| Run | Composite | Success | Failed checks | Hard fails |
|---|---|---|---|---|
| 01 | 1.000 | yes | none | none |
| 04 | 1.000 | yes | none | none |
| 05 | 0.979 | yes | `integration.hung-service` | none |

Run 05's failure is an agent defect, not a grader fault. It failed on all three seeds, and the code
shows the cause: event-delivery waits for a whole batch of deliveries before it starts the next, so one
subscriber that does not answer holds up the others (REQ-DEL-5). Grader 0.2.0 did not see it.

## Decisions after the pilot

| Observation | Action |
|---|---|
| All B runs succeed | Too easy: add hidden scenario families or tighten invariants |
| All B runs fail at a low score, with budget left | Read the traces first. If the failures are real, make the task smaller. Never make instructions vaguer |
| All runs fail and Haiku looks too weak | Propose one run on a stronger model, with its own estimate and approval |
| Most runs hit a cap | Raise caps (new approval) and repeat |
| Mixed outcomes | Freeze the environment version, then write the Stage 5 hypotheses and analysis plan |

**Repeats for the real experiment:** for a difference Δ in composite score with standard deviation
*s*, about 16 × (s / Δ)² runs per configuration give 80% power at the 5% level. For example, s = 0.25 and
Δ = 0.2 needs about 25 per configuration. An *s* from three runs is very uncertain, so plan with a
value above the observed one.

## Approval

| Field | Value |
|---|---|
| Requested ceiling | USD 5 (4.50 for six runs, 0.30 canary, 0.20 for overshoot) |
| Approved ceiling | USD 5, shared by the canary and the pilot |
| Approved by | Aaron Dutta |
| Date | Canary: 2026-12-21. Pilot: 2026-12-27 |
| Spent before the pilot | USD 0.1744 (canary) |
| Spent in the pilot | USD 0.8195 (six runs) |
