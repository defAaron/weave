# Roadmap

Stages are grouped by priority (P0–P4) and carry execution tags. Tag meanings are defined in [WORKFLOW.md](WORKFLOW.md#2-execution-tags):

- **`orchestration`**: heavy execution; split into delegated subagent tasks.
- **`branch`**: parallelizable or experimental; run on isolated branches with gated merges.

**Ordering rationale.** Coordination claims cannot be tested without a reproducible environment, an execution harness, and a validated hidden grader, so those come first. The collaborative UI comes last, because it must consume real backend data. This reverses the earlier UI-first order (collaboration was Stage 2); the old stages are retained as P2 and P3 stages below.

**Spending gate.** Any stage step that runs agents against paid APIs or provisions paid infrastructure needs explicit human approval of a budget before it runs. Steps that need approval are marked 💳.

## Overview

| # | Priority | Stage | Tags | Depends on | Status |
|---|---|---|---|---|---|
| 0 | P0 | Docs & foundation | none | none | done |
| 1 | P0 | Scaffolding & shared schemas | none | 0 | done |
| 2 | P0 | Environment `payments-v1` + hidden grader | `orchestration` `branch` | 1 | done |
| 3 | P0 | Execution harness | `orchestration` `branch` | 1 | done |
| 4 | P1 | Grader validation | `orchestration` `branch` | 2 | done |
| 5 | P1 | Experiment runner & baselines A/B/C | `orchestration` | 3, 4 | not started |
| 6 | P1 | Metrics & failure analysis | `orchestration` `branch` | 5 (schemas from 1) | not started |
| 7 | P2 | Code intelligence | `orchestration` `branch` | 1 (can start during P1) | not started |
| 8 | P2 | Coordination engine (headless) | `orchestration` `branch` | 3, 7 | not started |
| 9 | P2 | Coordinated experiments & ablations | `orchestration` | 5, 6, 8 | not started |
| 10 | P3 | Workspace: collaboration & live agents | `orchestration` `branch` | 3, 8 | not started |
| 11 | P3 | Workspace: evaluation interface | `orchestration` | 6, 10 | not started |
| 12 | P3 | Vertical slice demo | `orchestration` | 9, 11 | not started |
| 13 | P4 | More environments, providers, scale | `orchestration` `branch` | 9 | not started |

```mermaid
flowchart LR
    S0[0 Docs] --> S1[1 Scaffolding]
    S1 --> S2[2 Environment + grader]
    S1 --> S3[3 Harness]
    S1 --> S7[7 Code intelligence]
    S2 --> S4[4 Grader QA]
    S3 --> S5[5 Baselines]
    S4 --> S5
    S5 --> S6[6 Metrics + failure analysis]
    S3 --> S8[8 Coordination engine]
    S7 --> S8
    S5 --> S9[9 Coordinated experiments]
    S6 --> S9
    S8 --> S9
    S3 --> S10[10 Workspace collab]
    S8 --> S10
    S6 --> S11[11 Eval interface]
    S10 --> S11
    S9 --> S12[12 Demo]
    S11 --> S12
    S9 --> S13[13 Expansion]
```

**Dependency adjustments to the requested P0–P4 order:**

- Stage 7 (code intelligence) is P2 but depends only on Stage 1, so it may start in parallel with P1 if capacity allows. It must not delay P0/P1.
- Grader validation (Stage 4, P1) is a **hard gate** before Baseline runs in Stage 5. Running baselines on an unvalidated grader would produce results that cannot be trusted.
- The provider adapter spike (inside Stage 3) runs early in P0. Its findings decide whether mid-run interventions are possible, which shapes Stage 8.

---

## P0: Reproducible environment, harness, hidden grader, reference implementation

### Stage 0: Docs & foundation

Tags: none

- README, idea, architecture, roadmap, workflow, evaluation docs.
- Commit and tagging conventions; experiment lifecycle.

**Exit:** revised docs reviewed and committed on `main`.

### Stage 1: Scaffolding & shared schemas

Tags: none

- Monorepo layout per [ARCHITECTURE.md](ARCHITECTURE.md#repository-layout): `apps/web`, `services/api`, `packages/contracts`, `packages/weave_core`, `packages/weave_eval`, `packages/weave_coord`, `environments/`.
- Linting, formatting, type checking, test runners (pytest, vitest), CI skeleton.
- JSON Schemas with generated Pydantic and TS types: environment manifest, trace event, conflict report, grade result, run manifest.
- `weave-eval` CLI skeleton (`validate-env`, `run`, `grade`, `grader-qa`, `report`, all stubs).

**Exit:** CI green on lint, type check, and schema round-trip tests; `weave-eval validate-env` validates an example manifest.

**Status:** done. All checks pass locally via `make check`; the GitHub Actions workflow is committed but has not run until the branch is pushed.

### Stage 2: Environment `payments-v1` + hidden grader

Tags: `orchestration` `branch`. Integration branch `stage/2-payments-env`. The shared contracts document (`environments/payments-v1/tasks/contracts.md`) is written and reviewed on the integration branch **before** work branches start.

| Branch | Type | Scope |
|---|---|---|
| `env/runtime-fakes` | parallel_task | `runtime/`: compose, `fake-gateway` (charge ledger, timeout-after-charge), `chaos-transport` (seeded drop, dup, reorder, delay), process-kill hook |
| `env/initial-repo` | parallel_task | `repo/`: legacy `order-service`, service skeletons, visible tests, agent instructions per role and per configuration |
| `env/reference-impl` | parallel_task | `reference/`: full reference implementation of all three services |
| `env/hidden-grader` | parallel_task | `hidden/`: scenario families, property tests, invariant checks, rubric and hard-fail scoring, grade-result output |
| `env/traceability` | isolated_test | Table mapping each hidden check to a requirement; script failing on untraced checks |

Owned paths do not overlap. The grader depends only on the contracts and the runtime fakes' observation APIs.

**Exit:** environment materializes and resets from its manifest with matching hashes; the reference implementation scores 1.0 with no flags; every hidden check is traced to a requirement; grading runs end to end via `weave-eval grade` without any agent.

**Status:** done. Materialization yields an identical base commit across directories and the content hash is location-independent; the reference scored 1.0 (50/50 checks, no flags) on two consecutive gradings; `check-traceability` passes in CI (REQ-EVT-3 and REQ-EVT-5 are not covered by any hidden check). The first cross-check scored 0.946 and exposed two timing assumptions in the grader, which were fixed. The environment is not frozen: grader QA (Stage 4) and pilot calibration (Stage 5) come first.

### Stage 3: Execution harness

Tags: `orchestration` `branch`. Integration branch `stage/3-harness`.

| Branch | Type | Scope |
|---|---|---|
| `harness/adapter-spike-<provider>` | spike | Verify headless run, structured event stream, tool-call visibility, usage reporting, resume and mid-run injection, budget controls. Output: a verified capability matrix. Small 💳 |
| `harness/worktrees` | parallel_task | Materialize environment repo at pinned commit; per-agent worktrees; snapshots; cleanup |
| `harness/sandbox` | parallel_task | Docker runner: resource limits, egress allowlist proxy, mounts that exclude hidden paths, audit log |
| `harness/trace` | parallel_task | Trace schema writer and provider-event normalizer; `unavailable` marking |
| `harness/budget-runstore` | parallel_task | Budget enforcement and termination reasons; immutable run directory layout |
| `harness/isolation-tests` | isolated_test | Tests that an agent container cannot read hidden paths, reach the internet, or see other worktrees |

**Exit:** two instances of one provider run in separate sandboxed worktrees on `payments-v1`; traces are normalized into the run directory; isolation tests pass; capability matrix documented from verified behavior.

**Status:** done. Isolation tests pass against real Docker (they found and fixed two sandbox holes). The Claude Code adapter spike verified all eight capabilities from real runs, including mid-run injection via stream-json input, for USD 0.0024 of an approved USD 5 budget; see [providers/claude-code.md](providers/claude-code.md). Two sandboxed Claude Code agents ran concurrently with normalized traces, snapshots, and a finalized run directory. Follow-up: attach stdin in the sandbox runner for mid-run delivery (needed by Stage 8). Provider-side limit exits are mapped to `budget_exhausted` since Stage 5.

## P1: Grader validation, baselines, traces, failure analysis

### Stage 4: Grader validation

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `qa/alternatives` | parallel_task | At least 2 alternative valid implementations |
| `qa/incorrect` | parallel_task | One deliberately incorrect implementation per designed hazard |
| `qa/mutants` | parallel_task | Mutation operators over the reference; mutation score |
| `qa/adversarial` | parallel_task | Hardcoded solutions, test tampering, gateway stubbing, hidden-path reads |
| `qa/flakiness` | isolated_test | K repeated gradings per artifact; flake detection |

**Exit:** the QA corpus in [EVALUATION.md §6](EVALUATION.md#6-grader-quality-assurance) behaves as expected; zero flakes on reference artifacts over K repeats; surviving mutants reviewed and either killed or justified; grader version frozen.

**Status:** done. Grader 0.3.0 replaces 0.2.0 after the pilot: all 68 QA artifacts as expected, zero flakes over K=3, mutation score 0.90 with all survivors justified. See [qa/payments-v1-grader-0.3.0.md](qa/payments-v1-grader-0.3.0.md). For 0.2.0, see [qa/payments-v1-grader-0.2.0.md](qa/payments-v1-grader-0.2.0.md).

### Stage 5: Experiment runner & baselines A/B/C

Tags: `orchestration` (sequential: runner, then pilot, then runs)

1. Experiment runner: configuration matrix → runs; seeds; approval policy; shared-context decision log for Baseline C.
2. Pilot runs for calibration and variance estimation. 💳
3. Freeze the environment version; write the hypotheses and analysis plan.
4. Baseline A, B, and C runs at the agreed repeat count. 💳

**Exit:** reproducible baseline runs with all artifacts stored; re-grading stored artifacts reproduces the grade results.

**Status:** step 1 is implemented: `weave-eval run` takes an experiment file to stored, graded runs of Baselines A, B, and C, proven with scripted agents only (`experiments/scripted-pipeline/`). No paid run has been made. Step 2 waits for approval of the [pilot](../experiments/payments-v1-pilot-01/plan.md); its reasoning effort is set to medium.

### Stage 6: Metrics & failure analysis

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `analysis/metrics` | parallel_task | Metric computation and bootstrap CIs per [EVALUATION.md §9](EVALUATION.md#9-metrics) |
| `analysis/labeling` | parallel_task | Failure labeling CLI, earliest-event linking, confirmed vs plausible |
| `analysis/counterfactual` | parallel_task | Apply a minimal patch to a stored artifact and re-grade |
| `analysis/report` | parallel_task | `weave-eval report`: tables and plain HTML or Markdown output |

**Exit:** baseline report generated from stored runs only, including failure labels and reliability metrics.

**Status:** metrics, labeling and report are implemented (`weave-eval metrics`, `label`, `report`) and tested on synthetic run directories only. No real baseline run exists yet, so the exit is not met. `analysis/counterfactual` is deferred and documented as a limitation in EVALUATION.md §10: it supports none of the planned comparisons and needs Docker grading. The report covers run-to-run variance and environment failure rate. Grader consistency and false positive and negative rates stay in the grader QA report ([qa/payments-v1-grader-0.2.0.md](qa/payments-v1-grader-0.2.0.md)).

## P2: Intelligent coordination and controlled coordination experiments

### Stage 7: Code intelligence

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `intel/ts-extraction` | parallel_task | TypeScript Compiler API symbol/type/signature extraction |
| `intel/dep-graph` | parallel_task | NetworkX graph of symbols, files, tasks |
| `intel/incremental` | parallel_task | Incremental update on diff; depends on extraction + graph interfaces |
| `intel/extraction-tests` | isolated_test | Fixture-based extraction correctness tests |

**Exit:** a diff in one worktree updates the graph within a latency budget; extraction tests pass.

**Status:** both parts of the exit pass locally. The extractor matches hand-written expectations on 4 fixture projects. One-file edits to payments-v1 update the graph in 1.0 to 1.2 s at p95 (20 edits, several runs on one laptop, 2026-12-21), within a 2 s budget, and every update equals a full rebuild. Not yet used by any coordination code (Stage 8). On payments-v1 the graph has no code edges between the three service owners: they talk over HTTP and events, so Stage 8 needs contract and payload checks for cross-service conflicts.

### Stage 8: Coordination engine (headless)

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `coord/change-capture` | parallel_task | Debounced diffs from harness snapshots |
| `coord/deterministic-checks` | parallel_task | Compiler checks, contract and schema validation, candidate filtering |
| `coord/llm-reasoning` | parallel_task | Bounded context selection, structured report output |
| `coord/prompt-spike` | spike | Compare prompt and context strategies on the **development split** only |
| `coord/revision-invalidation` | parallel_task | Tie reports to revisions; drop stale reports |
| `coord/interventions` | parallel_task | Scripted approval policy; delivery via verified adapter capabilities, with stop-and-resume fallback |
| `coord/integration-validation` | parallel_task | Combined revision + visible tests only |
| `coord/hidden-isolation-test` | isolated_test | Proves the engine cannot load the hidden view |

**Exit:** on `payments-v1`, seeded hazards yield evidence-backed reports; the negative-control variant yields none or few (rate reported); the isolation test passes.

### Stage 9: Coordinated experiments & ablations

Tags: `orchestration`

1. Coordinated configuration runs. 💳
2. Ablations per [EVALUATION.md §8](EVALUATION.md#8-ablation-studies), in the stated priority order. 💳
3. Negative-control runs. 💳
4. Comparative report, including overhead and negative results.

**Exit:** comparison of A, B, C, Coordinated, and ablations with CIs and failure analysis, generated from stored runs.

## P3: Workspace and evaluation interface

### Stage 10: Workspace: collaboration & live agents

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `collab/monaco-diff` | parallel_task | `apps/web` code and diff viewer |
| `collab/ws-transport` | parallel_task | `services/api` WebSocket sessions, reconnection, harness event fan-out |
| `collab/yjs-presence` | parallel_task | Yjs docs for presence, cursors, annotations |
| `collab/approval-ui` | parallel_task | Human approval of interventions (approve, dismiss, discuss) and decision history |

**Exit:** two browsers see shared presence and annotations on live agent diffs; a human-approved intervention reaches an agent.

### Stage 11: Workspace: evaluation interface

Tags: `orchestration`

Environment library, experiment configuration, live run view, comparative results, failure exploration, grader inspection, all reading the run store and API. No mock data.

**Exit:** every view renders from real run directories produced in P1 and P2.

### Stage 12: Vertical slice demo

Tags: `orchestration`

- Run the same tasks with independent and coordinated agents.
- Show the incompatibility, the live alert, evidence, approved intervention, and final hidden-grader result.
- Keep the demo fixture separate from experimental claims.

**Exit:** the demo runs end to end from a clean checkout.

## P4: Expansion

### Stage 13: More environments, providers, scale

Tags: `orchestration` `branch`

- Second environment (candidate: legacy refactor and migration).
- Additional provider adapters, each with a verified capability matrix (RQ7).
- Parallel run scheduling, run-store indexing in PostgreSQL, cost controls.

**Exit:** defined per sub-item when scheduled.
