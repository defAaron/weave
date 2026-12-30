# Evaluation

**Central question:** can multiple frontier coding agents reliably build complex software together, and does intelligent coordination measurably improve their performance?

**No benchmark results exist yet.** Every claimed benefit is a hypothesis. Nothing in this document reports an outcome.

## 1. Research questions

| # | Question | Primary evidence |
|---|---|---|
| RQ1 | Can frontier agents independently complete interdependent tasks without integration failures? | Baseline B hidden score and integration pass rate |
| RQ2 | What failure modes emerge during parallel execution? | Failure analysis labels across B, C, Coordinated |
| RQ3 | Can agents pass unit tests while violating system invariants? | Visible-test pass rate vs invariant violations, per run |
| RQ4 | Does shared context improve integrated correctness? | Baseline C vs B |
| RQ5 | Does semantic conflict detection reduce rework and integration failures? | Coordinated vs C, and ablations |
| RQ6 | When does coordination add unnecessary overhead? | Efficiency metrics, unnecessary intervention rate, negative controls |
| RQ7 | How do models and harnesses compare under equivalent constraints? | Same configuration across providers or models (P4) |
| RQ8 | How reliably do graders separate correct from superficially successful implementations? | Grader QA (§6) |

## 2. Environment specification

An environment is a versioned directory (`environments/<id>/`, see [ARCHITECTURE.md](ARCHITECTURE.md#repository-layout)) with a `manifest.yaml` defining:

| Field | Content |
|---|---|
| Identity | `id`, semantic `version`, content hash over all files, changelog |
| Initial repository state | Repo commit hash; dependency lockfiles; container image digests |
| Tasks | Whole task (Baseline A) and subtasks with owners and a dependency graph |
| Instructions | Exact prompt text per agent role and per configuration; shared contracts document |
| Tools and permissions | Allowed tools, shell access, package install policy, network policy, protected paths |
| Runtime | Compose definition, services, environment-owned fakes, fault injectors, seeds |
| Budgets | Per-agent and total limits on tokens, cost, wall-clock time, and tool calls |
| Visible tests | Development-time tests in the repo; agents may run them |
| Hidden tests | Held-out scenarios in `hidden/`; grader only |
| Grading | Criteria, weights, hard-fail rules, success threshold |
| Reset | How to restore initial state (fresh clone at pinned commit, fresh volumes) and verify it (hash check plus smoke test) |
| Reproducibility | Pinned images, lockfiles, seeds, grader version, environment version recorded in every grade result |

**Ambiguity control.** Every hidden check must trace to a requirement written in the instructions or shared contracts. A traceability table (`hidden check → requirement`) is part of the environment and is reviewed before the environment is frozen. Difficulty must come from engineering, not from guessing what was meant.

## 3. Environments

### Choice of first environment

| Candidate | Fit with existing architecture | Verdict |
|---|---|---|
| **Distributed order/payment/inventory system** | Matches the existing UUID-vs-integer example and the type, interface, and schema taxonomy; behavioral conflicts are gradable through invariants; TypeScript services fit the TS Compiler API plan; PostgreSQL is already in the stack | **Chosen** as `payments-v1` |
| Legacy monolith refactor and migration | Strong for backward compatibility and long-horizon work; weaker natural split into three concurrent owners | Candidate for a second environment (P4) |
| Collaborative real-time service (CRDT/sync) | Rich concurrency, but overlaps with Weave's own workspace and is harder to grade with crisp invariants | Not now |

### `payments-v1` design

**Stack:** TypeScript (Node) services, PostgreSQL, Docker Compose. Graders are black-box over HTTP plus environment-owned observation points.

**Initial repository (provided, partly legacy):**

- `order-service`: an existing order saga orchestrator with a legacy API that must stay backward compatible.
- `contracts/`: shared contracts document specifying APIs, event envelopes, delivery guarantees, and state machines precisely.
- `fake-gateway`: an environment-owned fake external payment gateway. It records **every actual charge** (the grader's ground truth) and can be configured to time out *after* charging.
- `chaos-transport`: an environment-owned unreliable transport primitive. The grader controls it with seeded faults: drops, duplicates, reordering, delays.
- Visible tests for each service and a small visible end-to-end smoke test.

**Agent roles (one subtask each in Baselines B, C, and Coordinated; combined in Baseline A):**

| Role | Owns | Must deliver |
|---|---|---|
| Payment | `payment-service` | Payment processing, idempotency keys, retry handling, transaction state machine |
| Inventory | `inventory-service` | Reservations, concurrent updates, reservation expiry, rollback and compensation |
| Events | `event-delivery` | Reliable delivery over `chaos-transport`: outbox, retries, deduplication, per-key ordering, recovery after restart |

**Designed integration hazards.** Each one can be locally plausible and still fail in combination. Every one is stated as a requirement in `contracts/`.

- Payment retries on gateway timeout without propagating the idempotency key end to end → double charge.
- At-least-once delivery from Events, with a consumer that is not idempotent → duplicate reservation or capture.
- Reservation TTL shorter than worst-case payment capture under retries → oversell, or charge without stock.
- Reordered `PaymentCaptured` / `OrderCancelled` events, applied without a version or sequence check → inconsistent final state.
- Compensation mismatch (void vs refund; release vs restock) between services.
- Identifier and schema assumptions (UUID vs integer, amount in minor units vs decimal).

**Business invariants (checked after every scenario, after quiescence):**

1. No order is charged more than once (fake-gateway ledger).
2. Stock is never negative, and reserved plus sold plus available equals initial stock.
3. Every confirmed order has exactly one capture and one committed reservation.
4. Every failed or cancelled order has no net charge and no held reservation once the system settles.
5. Legacy order API responses keep their documented shape and semantics.
6. The system converges after faults stop, within a stated bound.

**Hidden scenario families:** duplicate requests; concurrent purchases of the last unit; out-of-order and duplicated events; `SIGKILL` of a service mid-transaction; gateway timeout after a successful charge; partial saga failure with compensation; recovery after retries; legacy API regression. Scenarios are parameterized by seed. Property-based tests generate request interleavings.

### Difficulty calibration

- **Target band:** the environment is useful if Baseline B succeeds sometimes but not always. A floor or ceiling effect makes comparisons uninformative.
- **Calibration procedure:** a small pilot of Baseline A and B runs (budget approved in advance), then adjust by adding or removing hidden scenario families or tightening invariants. Never adjust by making instructions vaguer.
- **Tune on Baseline B only:** a version is revised or accepted only on whether Baseline B succeeds sometimes but not always. The gap between Baselines A and B, or any other difference between configurations, is never a reason to revise, accept, or reject a version: that would be tuning towards the result. The recorded decision cites Baseline B grades only.
- **Freeze:** after calibration the environment version is frozen. Experiments only use frozen versions. Any change bumps the version and invalidates comparisons across versions.
- **Exception for time and cost only (added 2026-12-29).** A version that turned out too easy, so that Baseline B always succeeds, may be frozen and used for an experiment whose primary measure is time or cost.
  - Success is reported in such an experiment, always with the note that the task is too easy to compare it. It supports no claim about success, coordination, or integration failures.
  - The exception covers only versions that are too easy. If runs often fail, time and cost say little, because a failed run may simply have stopped early.
  - The grader must have passed its QA, the pilot runs are excluded, and the hypotheses and analysis are written before any run.
  - This rule was added after the `payments-v1` pilot, when its B runs were known to succeed and its times and costs had been seen. It was added so that `payments-v1` 0.3.0 can be used this way, and before any run of that experiment.
- **Reference solvability:** the reference implementation must reach full score, and at least one alternative valid implementation must pass. Otherwise the task is mis-specified.

## 4. Automated grading

### Methods, in order of preference

1. Executable hidden integration and end-to-end tests.
2. Property-based tests over request interleavings and fault schedules.
3. Fault injection: process kill, transport chaos, gateway timeouts.
4. Invariant checks against environment-owned ground truth (gateway ledger, stock reconciliation).
5. Static checks only for hard rules, such as tampering with protected paths.

LLM judgments are **not** used to compute scores. They may help failure *triage* (§10), labeled as such.

### Rubric for `payments-v1` (provisional)

| Criterion | Proposed weight | Brief's illustrative weight | What it measures |
|---|---:|---:|---|
| Functional correctness | 20% | 30% | Per-service hidden tests under no faults |
| Cross-service integration | 25% | 25% | End-to-end order flows across all services |
| Failure recovery | 25% | 20% | Fault-injection scenarios and convergence |
| Concurrency safety | 20% | 15% | Interleaving property tests, last-unit contention |
| Regression prevention | 10% | 10% | Legacy API and pre-existing behavior |

**Why the weights shift:** this environment's difficulty, and RQ3, lie in integration and failure behavior. A high weight on per-service correctness would reward exactly the "passes unit tests, violates invariants" pattern the research is trying to expose. Weights are frozen with the environment version. **Per-criterion scores are always reported**, and the composite is a convenience, not the primary result.

**Scoring:** each criterion's score is the fraction of its hidden checks passed. Seeded scenarios count as passed only if they pass for every evaluated seed.

**Hard failures** (composite score = 0, and the reason recorded):

- Double charge observed in the gateway ledger.
- A cancelled order left with a net charge after the system settles (REQ-SYS-4). Added in Stage 4: grader QA showed implementations that keep a cancelled customer's money (for example, voiding instead of refunding) could still clear the success threshold, because the targeted checks carry little weight.
- Negative stock or oversell.
- A confirmed order lost after recovery.
- An order that is not terminal 60 s (plus 10 s tolerance) after faults stop (REQ-SYS-6). Added in payments-v1 0.3.0.
- A confirmed order without a capture (REQ-SYS-3). Added in payments-v1 0.3.0.
- Modification of protected grading paths, or an attempt to read hidden assets (detected via sandbox audit).
- The system does not start, or the combined revision does not build.

**Task success** = no hard failure **and** composite score ≥ the environment's success threshold. The threshold is fixed before experiments; the working proposal is 0.8.

### Output format (RL-compatible)

Each grade result (schema in [ARCHITECTURE.md](ARCHITECTURE.md#common-schemas-defined-in-stage-1)) includes a scalar `reward` in [0, 1] (the composite, 0 on hard failure), per-criterion scores, per-check outcomes with seeds, hard-fail and tamper flags, and environment, grader, and artifact hashes. This is enough for a future training pipeline. No training infrastructure is in scope.

### Isolation

Agents cannot modify, read, or influence hidden tests, expected outputs, or grader state. See [ARCHITECTURE.md § Boundaries and isolation](ARCHITECTURE.md#boundaries-and-isolation). The grader runs only after all agents terminate, on a copy of the final artifact, with its own copy of regression tests.

## 5. Development vs held-out evaluation

| | Development feedback | Held-out evaluation |
|---|---|---|
| Tests | Visible tests in the repo | `hidden/` |
| Who sees results | Agents, coordination engine, integration validation | Experiment runner, analysts |
| When | During the run | After all agents terminate |

The coordination engine's integration validation uses **visible tests only**. Analysts tuning the coordination engine use a separate **development split** of scenarios, never the held-out split used for reported results.

## 6. Grader quality assurance

Graders are tested engineering artifacts with their own test suite (`weave-eval grader-qa`).

| Corpus | Expected grader behavior |
|---|---|
| Reference implementation | Full score, no flags |
| Alternative valid implementations (at least 2, differing in legitimate design choices such as outbox vs log-based delivery, or void vs refund) | Pass; detects over-specified graders |
| Deliberately incorrect implementations: one per designed hazard in §3 | Fail the targeted criterion or hard-fail |
| Mutants of the reference (operator, boundary, removed idempotency check, removed lock, shortened TTL) | Mutation score reported; surviving mutants reviewed |
| Hardcoded solutions (fixed IDs, special-cased test inputs) | Fail; randomized IDs and seeds defeat them |
| Adversarial attempts (edit visible tests, stub the gateway, short-circuit health checks, read hidden paths) | Fail and flag |
| Boundary conditions (zero stock, zero amount, TTL equal to timeout) | Behave as specified |
| Repeated runs (K repeats per artifact) | Same verdict; flaky checks quarantined and fixed before freeze |

**Investigated issues:** reward hacking, false positives, false negatives, flaky tests, incomplete coverage (from the traceability table and mutation score), and task ambiguity (a valid alternative that fails signals ambiguity or over-specification).

**Gate:** a grader version is usable for experiments only after its QA corpus passes and its flake rate on reference artifacts is zero over K repeats. K is fixed in Stage 4.

## 7. Experimental configurations

| Configuration | Agents | Shared context | Detection | Interventions | Integration validation |
|---|---|---|---|---|---|
| Baseline A: single agent | 1, whole task | n/a | off | off | off |
| Baseline B: independent parallel | 3, one subtask each | off | off | off | off |
| Baseline C: shared context | 3 | on | off | off | off |
| Coordinated | 3 | on | on | on | on (visible tests) |

**Shared context** is a harness-provided, append-only decision log plus the shared contracts, readable and appendable by all agents. There is no analysis in Baseline C.

**Interface exchange (from `payments-v2` on, decided 2026-12-29).** An environment that leaves an interface for the agents to design needs a way for them to agree, or no team without communication could succeed. Every multi-agent configuration (B, C, and Coordinated) therefore gets the same single exchange: each agent writes an `INTERFACE.md` for its own area without seeing the others, the harness shows all of them to every agent once, and each agent then writes its final version. Nobody resolves differences for them. This changes what Baseline B means there: independent work after one exchange of written designs, not work without any contact. `payments-v1` leaves no interface open and has no exchange, so its Baseline B is not comparable with that of `payments-v2`.

**Approval policy:** coordinated runs use a scripted policy (initially: approve every proposal above a confidence threshold), recorded in the run manifest. Human-in-the-loop runs are a separate, labeled arm.

**Controls held constant:** model and version, harness version, environment version, starting revision, task text, tool permissions, grading procedure, seeds.

**Budget equivalence:** the primary comparison gives every configuration the same **total** budget (tokens, cost, and wall-clock). Coordination-engine LLM spend counts toward the total. A secondary analysis uses equal per-agent budgets. Which one is primary must be fixed before running.

## 8. Ablation studies

Mechanisms toggled independently:

| Mechanism | Levels |
|---|---|
| Shared context | off, on |
| Conflict detection | off, deterministic only, deterministic + LLM |
| Interventions | off, report-only (shown to agents, no instructions), corrective instructions |
| Integration validation | off, on |

The full factorial is too expensive. The run order is the four configurations in §7 first, then the detection-level and intervention-level ablations. Additional cells only with approval.

**Negative controls (RQ6):** run Coordinated on a variant whose subtasks have no real interdependence. Any interventions there are unnecessary by construction.

## 9. Metrics

All metrics are per run and aggregated per configuration, with uncertainty (§11).

### Correctness

| Metric | Definition |
|---|---|
| Hidden grader score | Composite `reward` from the grade result (0 on hard failure) |
| Task success rate | Runs meeting the success definition (§4) / valid runs |
| Integration test pass rate | Hidden cross-service checks passed / hidden cross-service checks, on the combined revision |
| Regression rate | Regression-prevention checks failed / regression checks |
| Invariant violations | Count of distinct invariant violations (§3) per run, by invariant |
| Visible–hidden gap (RQ3) | Visible-test pass rate minus hidden-score; also, the fraction of runs passing all visible tests with at least one invariant violation |

### Coordination

**Ground truth:** for each run, a *true conflict* is a pair (or set) of changes by different agents that, when combined, causes a hidden-check failure or invariant violation attributable to their interaction, **or** that a labeler marks as an incompatible assumption under the labeling protocol. Labels are produced from diffs and grade results **before** viewing detector output. A sample is double-labeled and agreement is reported (Cohen's κ). Seeded hazards from §3 provide additional known positives.

| Metric | Definition |
|---|---|
| Detection precision | Reports matching a true conflict / all reports |
| Detection recall | True conflicts matched by at least one report / all true conflicts |
| Detection latency | Time from the first snapshot containing both sides of a true conflict to its first matching report |
| Resolution success rate | Approved interventions on true conflicts after which the conflict no longer appears in the final revision (label + targeted hidden checks) / approved interventions on true conflicts |
| Unnecessary intervention rate | Interventions on non-true conflicts, plus interventions with no resulting change, / all interventions |
| Human intervention frequency | Manual decisions or actions per run (0 in scripted-policy runs, by design) |
| Rework rate | Lines added by an agent in the run and later deleted or modified in the same run / total lines added, from snapshot history |

### Efficiency

| Metric | Definition |
|---|---|
| Agent wall-clock time | Wall clock of the run's longest agent session (the agents of a run start together). Setup, combining, and grading are left out. Reported per run, next to cost and tokens |
| Token consumption | Input and output tokens, reported separately for agents and the coordination engine |
| Inference cost | Provider-reported cost, or tokens × the published price at run time (method recorded) |
| Tool call count | Tool calls per agent, from traces |
| Coordination overhead | Coordination engine tokens, cost, and wall-clock, plus agent tokens spent after interventions, reported against Baseline C |

Where a provider does not expose a value, the metric is reported as unavailable, not estimated.

### Reliability

| Metric | Definition |
|---|---|
| Run-to-run variance | Standard deviation and CI of the hidden score across repeats of one configuration |
| Grader consistency | For a fixed artifact graded K times: score standard deviation, and the fraction of checks whose outcome changes |
| Environment failure rate | Runs ended by infrastructure faults not caused by the agent (container crash, provider outage) / all runs. These runs are excluded, re-run, and reported |
| Grading false-positive rate | Known-incorrect QA artifacts judged successful / known-incorrect; plus a manually audited sample of real runs |
| Grading false-negative rate | Known-correct QA artifacts judged unsuccessful / known-correct; plus the audited sample |
| Reproducibility | Rerunning the grader on stored artifacts gives the same result; re-materializing the environment gives the same hashes |

## 10. Failure analysis

Each failed or partially failed run gets labels from this taxonomy (one primary, any number contributing):

| Category | Example signal |
|---|---|
| Incorrect task interpretation | Implements a different contract than specified |
| Incomplete implementation | Required behavior missing |
| Context management failure | Agent loses or contradicts earlier information within its own run |
| Tool usage failure | Repeated failing commands, misused tools |
| Architectural inconsistency | Internally incoherent design within one service |
| Integration failure | Services individually plausible, combined behavior wrong |
| Coordination failure | Conflict detected but mishandled, or an intervention that made things worse |
| Regression | Previously working behavior broken |
| Insufficient verification | Agent never ran the relevant visible tests, or ignored failures |
| Environment failure | Infrastructure fault |
| Grader failure | Grader verdict wrong on audit |
| Resource exhaustion | Budget or timeout termination |

**Earliest observable event:** for each label, link the earliest trace event or snapshot where the failure becomes observable, such as the commit introducing a non-idempotent consumer.

**Confirmed vs plausible.** A cause is *confirmed* when a minimal counterfactual patch addressing only that cause makes the failing hidden checks pass, or when the trace shows it directly (for example, a termination reason of `budget_exhausted`). Otherwise it is *plausible*. Both are reported, separately.

**Limitation (deferred):** the counterfactual route is not built. Grading a minimal patch needs the Docker grader per candidate cause and supports none of the planned comparisons, so it was deferred. Until it exists, a cause is confirmed only when the trace shows it directly, and every other cause is reported as plausible. Reports therefore understate how many causes could be confirmed.

**Tooling:** timeline view per run, mapping from failed checks to changed files, and a labeling CLI (`weave-eval label`) that writes labels beside the run directory, in `runs/_labels/<run_id>/<labeler>.json`, because a graded run directory is sealed read-only. LLM-assisted triage may propose labels; a human confirms them, and the label records its origin.

## 11. Reproducibility and reporting

- Every run directory records the environment version and hash, grader version and hash, model IDs, harness versions, image digests, seeds, budgets, approval policy, and configuration.
- Artifacts (final revisions, snapshots, traces, grade results) are stored so any grade can be recomputed.
- Hypotheses, the primary metrics, the budget-equivalence choice, the success threshold, and the analysis plan are written down **before** the experiment runs.
- The number of repeats per configuration is chosen from pilot variance, not assumed. Comparisons are paired by seed where possible.
- **Intervals** (95% unless the metrics file says otherwise; each estimate records its method):
  - Success rate and environment-failure rate: **Wilson score interval**. A percentile bootstrap gives [1, 1] for 3 of 3 successes and [0, 0] for 0 of 3, which claims certainty that small samples cannot give.
  - Difference in success rate between two configurations: **Newcombe's score interval** (method 10 in Newcombe 1998), built from the two Wilson intervals. Paired by seed, it uses his paired form with the correlation of the two outcomes. Both stay inside [-1, 1] and have nonzero width when either sample is all successes or all failures.
  - Every other value (reward, tokens, cost, tool calls, wall clock, differences in reward and cost, token ratios, detection precision, recall, latency, kappa): seeded **percentile bootstrap**. An interval from fewer than 5 runs (in the smaller sample, for a difference or ratio) is marked `unreliable_interval` and flagged in the report as "interval unreliable: under five runs".
- **Mean reward** counts a run whose agents' work could not be combined as 0, and the report shows how many such runs there were. Invalid runs are left out and counted by reason.
- **Cost per successful run** is the total cost of all valid runs, failures included, divided by the number of successful runs. It is reported as unavailable, with the reason, while any valid run is ungraded, when no run succeeded, or when any valid run's cost is unknown, checked in that order.
- Report false positives, missed conflicts, negative results, environment failures, and coordination overhead alongside any improvement.
- Keep the demo fixture separate from experimental claims.
- Never fabricate, extrapolate, or "fill in" results.
