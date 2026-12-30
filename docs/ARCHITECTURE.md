# Architecture

This describes the intended architecture; treat it as a design to validate. **Implemented so far:** the repository layout below, the common schemas (`packages/contracts`), environment validation and hidden grading, the execution core (sandbox, worktrees, traces, budgets, run store, sessions), and the experiment runner for Baselines A, B, and C (`weave-eval run`). The coordination engine, metrics and reports, and the workspace are planned.

Weave has two interconnected systems on one shared execution core:

- **Coordination infrastructure:** change capture, code intelligence, conflict detection, reasoning, interventions.
- **Evaluation infrastructure:** environments, experiment orchestration, hidden grading, metrics, failure analysis.
- **Execution core (shared):** worktrees, sandboxed agent execution, provider adapters, trace capture, budgets.

The workspace UI sits on top of both. The evaluation infrastructure must run **without** the workspace, as a CLI over the execution core.

## Principles

1. **Agent worktrees are authoritative for code.** Weave never auto-merges divergent source files.
2. **CRDTs hold review state only.** Yjs synchronizes annotations, comments, approvals, and presence, not source code.
3. **Deterministic first, LLM second.** Static analysis filters candidates; the LLM reasons only over bounded, ambiguous cases (behavioral assumptions, architectural intent, implicit contracts).
4. **Reports are tied to revisions.** Every conflict report records the worktree revisions it was computed against so stale reports can be invalidated.
5. **Humans approve interventions.** No speculative fix is applied automatically. In experiments, a scripted approval policy stands in for the human and is recorded as part of the configuration.
6. **Start simple.** One backend process and an in-process event queue; add Redis Streams only when needed.
7. **One execution core.** The workspace and the evaluation runner use the same worktree, sandbox, adapter, and trace code. No second harness.
8. **Hidden evaluation data is unreachable.** Agents and the coordination engine never have hidden tests, expected outputs, reference implementations, or grader state mounted, loaded, or in a prompt.
9. **Observable telemetry only.** Record what a provider actually exposes; mark the rest `unavailable`. Never synthesize missing data or try to extract private reasoning.
10. **Files are the source of truth for results.** Each run writes an immutable run directory. Databases index it; they do not replace it.

## System overview

```mermaid
flowchart TD
    subgraph Interface
      UI[Workspace UI]
      CLI[weave-eval CLI]
    end
    UI <--> API[Orchestration server]
    API --> CORE
    CLI --> EXP[Experiment runner]
    API --> EXP
    subgraph CORE[Execution core]
      WT[Worktree manager]
      SB[Sandbox runner]
      AD[Provider adapters]
      TR[Trace normalizer]
      BU[Budget enforcer]
    end
    EXP --> ENV[Environment loader]
    EXP --> CORE
    EXP -->|config toggles| COORD
    CORE --> CAP[Change capture]
    subgraph COORD[Coordination engine]
      CAP --> CI[Code intelligence]
      CI --> DET[Deterministic detection]
      DET --> RE[LLM reasoning]
      RE --> INT[Interventions]
      INT --> VAL[Integration validation, visible tests only]
    end
    INT -->|approved instructions| AD
    EXP -->|final artifacts, after agents stop| GR[Hidden grader]
    GR --> RS[(Run store)]
    TR --> RS
    COORD --> RS
    RS --> MET[Metrics and failure analysis]
    MET --> UI
    MET --> CLI
```

## Components

| Component | System | Responsibility | Technology |
|---|---|---|---|
| Workspace UI | Interface | Agents panel, diff viewer, graph, activity, coordination sidebar; later experiment and results views | Next.js, TypeScript, Monaco |
| Collaboration layer | Interface | Presence, cursors, annotations, approvals | Yjs over WebSockets |
| Orchestration server | Interface | Sessions, event fan-out, API for UI; thin layer over the execution core | FastAPI |
| `weave-eval` CLI | Interface | Run environments, experiments, grader QA, and reports headlessly | Python |
| Worktree manager | Core | Materialize environment repos at pinned commits; create, snapshot, clean up worktrees | Git |
| Sandbox runner | Core | Run each agent in a container with resource limits, restricted network, and no secrets beyond its model credential | Docker |
| Provider adapters | Core | Launch headless agents, stream events, deliver instructions, report capabilities | One provider first (see Open decisions) |
| Trace normalizer | Core | Map provider events into the common trace schema | Python |
| Budget enforcer | Core | Token, cost, wall-clock, and tool-call limits; records termination reason | Python |
| Change capture | Coordination | File watching, debounced incremental diffs and snapshots per worktree | Filesystem watchers + Git |
| Code intelligence | Coordination | Symbol extraction, dependency graph, incremental updates | TypeScript Compiler API, NetworkX |
| Detection engine | Coordination | Compiler checks, contract/schema validation, candidate filtering | Python + Node extractor |
| Reasoning engine | Coordination | Structured LLM analysis of ambiguous candidates | Claude or GPT |
| Interventions | Coordination | Corrective instructions with evidence; approval policy | Python |
| Integration validation | Coordination | Build a combined revision; run type checks and **visible** tests | Git worktrees, Docker |
| Environment loader | Evaluation | Parse and verify environment manifests; produce the public view and the hidden view separately | Python |
| Experiment runner | Evaluation | Expand a configuration matrix into runs; seed, execute, collect | Python |
| Hidden grader | Evaluation | Black-box tests, property tests, fault injection, invariant checks on final artifacts | Python (pytest, Hypothesis); environment-provided fakes |
| Grader QA | Evaluation | Score reference, alternative, mutant, and adversarial implementations; repeat runs | Python |
| Run store | Evaluation | Immutable run directories; optional Postgres index | Files (JSON/JSONL), PostgreSQL |
| Metrics and failure analysis | Evaluation | Metric computation, confidence intervals, failure labeling tools | Python |
| Observability | All | Service traces across capture → detection → intervention; optional export of run traces | OpenTelemetry |

## Repository layout

```text
apps/web/                 Workspace UI (P3)
services/api/             FastAPI orchestration server (thin)
packages/contracts/       JSON Schemas: environment manifest, trace event, conflict report,
                          grade result, run manifest (+ generated Pydantic and TS types)
packages/weave_core/      Execution core (Python)
packages/weave_eval/      Evaluation infrastructure + weave-eval CLI (Python)
packages/weave_coord/     Coordination engine (Python, with a Node extractor)
environments/<env-id>/
  manifest.yaml           Versioned environment specification
  repo/                   Initial repository state, materialized as its own Git repo
  tasks/                  Per-agent and whole-task instructions, shared contracts
  runtime/                Compose file, environment-owned fakes and fault injectors
  hidden/                 Hidden tests, scenarios, invariant checks      (grader only)
  reference/              Reference and alternative valid implementations (grader QA only)
  mutants/                Known-bad, mutated, hardcoded, adversarial patches (grader QA only)
runs/                     Run directories (git-ignored)
```

Agents work in a worktree of the **environment's** repository, never in the Weave repository, so `hidden/`, `reference/`, and `mutants/` are outside anything mounted into an agent sandbox.

## Boundaries and isolation

| Actor | Can read | Can write | Cannot reach |
|---|---|---|---|
| Agent sandbox | Its own worktree, visible tests, task instructions, shared context (Baseline C+) | Its own worktree, shared context (Baseline C+) | Other worktrees (except via shared context), `hidden/`, `reference/`, `mutants/`, grader output, host secrets, open internet |
| Coordination engine | All agent worktrees, environment public view, visible-test results, shared context | Conflict reports, intervention proposals | Hidden view, grader output during a run |
| Integration validation | Combined revision, visible tests | Its own validation worktree | Hidden tests |
| Hidden grader | Final artifact snapshot (read-only copy), hidden view | Grade result | Running agents; it starts only after all agents terminate |
| Experiment runner | Everything | Run directory | n/a (trusted) |

Enforcement:

- **Filesystem:** the environment loader returns separate `PublicView` and `HiddenView` objects. Only the grader process receives `HiddenView`. Hidden paths are never mounted into agent or validation containers.
- **Network:** agent containers get egress only to the model provider endpoint through an allowlisting proxy. No other outbound network.
- **Process:** grading runs in fresh containers built from the environment's runtime definition against a **copy** of the final artifact snapshot. Agent-modified visible tests are not trusted; the grader uses its own copy of regression tests.
- **Tamper detection:** diffs touching protected paths (visible tests, runtime fakes, CI config) are flagged in the grade result. Whether a flag is a hard failure is set per environment.
- **Secrets:** the only secret in an agent container is its model credential, scoped to that run where the provider allows it.

Git worktrees provide source isolation, not security. All execution isolation comes from the sandbox runner.

## Data flows

**Workspace session:** UI → orchestration server → execution core launches agents → change capture → coordination engine → reports to UI → human approval → adapter delivers instructions → integration validation.

**Experiment run:**

1. Environment loader verifies the manifest and content hashes.
2. Worktree manager materializes the initial repo at the pinned commit, one worktree per agent.
3. Sandbox runner starts agents with the configuration's instructions, tools, and budgets. The coordination engine is enabled or disabled per the configuration's toggles.
4. Trace normalizer streams events to the run directory. Change capture snapshots worktrees.
5. Agents terminate (done, budget, timeout, or error). The termination reason is recorded.
6. The final per-agent revisions are combined into an integration revision using a fixed, recorded procedure (`weave_core.integration`), before the run becomes read-only. A single agent's work goes through the same step. An agent that stopped at a limit is combined like any other. A failed combination is an outcome: the run is valid and unsuccessful, and there is nothing to grade.
7. The hidden grader runs on a snapshot copy and writes the grade result. If the grader or its setup fails, the run is ungraded and grading can be retried.
8. Metrics and failure analysis read the run directory.

### The experiment runner

`weave-eval run <experiment file>` does steps 1 to 7 for each run in the file, one at a time.

- **The file holds every choice:** model, options, limits, run order, ceiling, and approval. Examples are in [`experiments/`](../experiments).
- **The run directories are the only state.** Run ids are fixed by the file (`<experiment>-<nn>-<configuration>`). Starting again skips finished runs, retries missing grades, and never overwrites. A crashed run is kept as invalid; to replace it, append a run to the file.
- **Approval gate:** a paid provider is refused, before any container starts, unless the approval block is complete, the ceiling is within it, every agent has a spending cap, and no option is left undecided.
- **Ceiling:** a run starts only if the spend so far plus that run's full cap fits. An unknown cost counts as the agent's full cap here, and is shown as unavailable everywhere else.
- **Invalid runs** (environment failures, provider outages, crashes) are left out of success rates but not out of spend.
- **Scripted runs** are marked `synthetic` in `run.json` and in their summary. They are never results.
- **Configurations that need the coordination engine are refused** until Stage 8.

`weave-eval design-check <file>` is a smaller relative (`weave_eval.design_check`): agents design an open interface in two rounds and write no code. Each round is a stored run in the same sandbox, with the same approval gate and lock on the runs directory. Its ceiling also reserves what each agent can spend beyond its cap. Nothing is graded; a person judges the final files.

**A broken grading setup is never a score** (`weave_eval.grader_setup`). Graders report "does not build" whether the code or the setup is at fault, and they are frozen, so the runner settles it around them.

- Before a run starts and before grading, Docker must answer and the images the runtime starts from must be present locally. Their digests are stored per attempt in `grading-attempts.jsonl` and must not change while grading. They are recorded, not compared between runs.
- After a build failure, the untouched starting repository is built without the layer cache and started. If that fails, there is no grade. If it works, the code is graded a second time and that grade counts.
- `weave-eval grade` follows the same rules. `grader-qa` does not.

**Edits outside an agent's owned paths** fail the combination: the run is valid, unsuccessful, and has no score. If they are the only problem, a second revision without them is stored (`diagnostic_revision` in `combination.json`) and graded into `diagnostic-grade.json`. That grade is for diagnosis only. The run summary lists the edits and shows the diagnostic grade in a field of its own. Overlapping changes get none.

**Baseline C's decision log** is one file, mounted read-write into the sandboxes of that run's agents and stored as `decision-log.md`. A bind mount cannot enforce append-only. An agent cannot delete or replace the file, but it can overwrite its content. The harness checks every 2 seconds whether earlier text changed and records how often in `decision-log.json`. A change made between two checks is missed.

**Sandbox image.** The experiment file must name it; there is no default. A run is refused before anything starts if the image does not exist locally. The image id is stored with every run, and all runs of an experiment must use the same one: if the tag was rebuilt in between, the next run is refused. Do not rebuild it during an experiment: a fully cached `build.sh` keeps the id, but a build that repeats any step changes it. Stored runs stay valid and can still be graded.

**Lost database.** Nothing restarts a service that the image started, such as the agent's PostgreSQL. If an agent deletes `/tmp/*` or stops the server, that is the agent's own behavior: the run stays valid and is graded. It gets a label of its own, `service_check` per agent in `run.json` and in the summary, next to the termination reason and not part of it:

| `status` | Meaning |
|---|---|
| `lost` | The server did not accept connections in the last checks before the agent ended |
| `not_lost` | The last check succeeded, at most 15 seconds before the agent ended |
| `unavailable` | Neither was seen, for example because no check could run |

- The harness runs a probe in the sandbox with `docker exec` every 5 seconds, during the run, because the container is gone once the agent ends. The command comes from the experiment file. Two failures in a row, one second apart, count as an outage.
- `outages` counts them. More than zero with `not_lost` means that the server was down for a while and came back.
- An outage that begins after the last check is missed. `last_check_age_s` says how old that check was.
- If the server's files are deleted, PostgreSQL accepts connections for up to about a minute longer, until it notices and shuts down.
- The label does not say who or what stopped the server. `evidence` holds the last lines of the server log and the sandbox's count of processes killed for lack of memory, read when the first outage was confirmed. The agent can change that log.

### Analysis (Stage 6)

Numbers come only from run directories. Three steps, each a `weave-eval` command:

1. **`label`**: a person labels a finished run. `label show` prints the timeline and, for each failed hidden check, the files each agent changed. It never shows conflict reports or the payload of interventions, so true conflicts can be labeled before detector output is seen. `label draft` prefills only what the trace shows directly (budget stops, environment failures). `label write` validates and stores the file in `runs/_labels/<run_id>/<labeler>.json`, beside the sealed run, and never overwrites one. A correction is a new labeler id.
2. **`metrics`**: per configuration, success rate, mean reward (a failed combination counts as 0), the four token types, cost per run and per successful run, capped runs, and coordination precision, recall and latency. It also gives paired-by-seed comparisons, token ratios, and Cohen's kappa between two labelers. Rates use Wilson intervals and success-rate differences Newcombe's score intervals; every other value has a seeded percentile-bootstrap interval, flagged as unreliable when it comes from fewer than 5 runs ([EVALUATION.md §11](EVALUATION.md#11-reproducibility-and-reporting)). Cost per successful run is unavailable while any valid run is ungraded. Unknown values are counted as missing, never estimated. Diagnostic grades never enter any number.
3. **`report`**: renders the metrics file, and one labeler's failure labels per run, as Markdown or self-contained HTML. Its only input is that file and those labels, and a test checks that every number in the output comes from them. A run set with any scripted run gets a "SYNTHETIC" banner first.

Coordination overhead stays empty until Stage 8 records the engine's usage. Applying a counterfactual patch and grading it again (`analysis/counterfactual`) is deferred, a documented limitation ([EVALUATION.md §10](EVALUATION.md#10-failure-analysis)): it supports none of the planned comparisons and needs Docker grading. Until it exists, a failure cause is confirmed only when the trace shows it.

## Common schemas (defined in Stage 1)

Implemented as JSON Schemas in [`packages/contracts/schemas`](../packages/contracts/schemas) with generated Pydantic and TypeScript types. Additions made while implementing: a `frozen` flag and `grader_only_paths` on the environment manifest, an `unavailable` field list on trace events, a `status` on conflict reports, and an `integration` record, a `synthetic` marker, the experiment's fixed settings, and a `termination_detail` and `service_check` per agent on run manifests.

| Schema | Key fields |
|---|---|
| Environment manifest | id, version, content hash, repo commit, tasks and dependencies, per-agent instructions, tools and permissions, runtime, budgets, visible tests, grading criteria and weights, hard-fail rules, reset procedure |
| Trace event | run id, agent id, monotonic seq, timestamp, kind (`instruction`, `message`, `tool_call`, `tool_result`, `command`, `file_change`, `snapshot`, `error`, `retry`, `usage`, `intervention`, `termination`), payload, `source` (provider-native or derived), availability flags |
| Conflict report | revisions, conflict type, evidence (files, symbols, excerpts), confidence, deterministic or LLM origin, proposed instructions |
| Grade result | environment version, grader version and hash, artifact hash, per-test outcomes, per-criterion scores, composite score, hard-fail flags and reasons, tamper flags, timing; RL-ready `reward` field |
| Run manifest | configuration, seeds, model and harness versions, container image digests, budgets, approval policy, start and end times, outcome |
| Experiment | environment and grader version, provider, model, sandbox image, watched service, options, limits per configuration, run order, seeds, success threshold, ceiling, approval |
| Experiment metrics | per run: cost, the four token counts, and agent wall clock; per configuration: run counts, estimates with bootstrap intervals for success, reward, each token type, cost, tool calls, wall clock; cost per successful run; capped runs; coordination precision, recall, latency, kappa; pairwise comparisons and token ratios. What `weave-eval report` reads |
| Run labels | one labeler, one run: failure labels (category, primary or contributing, confirmed or plausible, earliest event, origin) and true conflicts (changes by two or more agents, basis, failed checks), and whether detector output existed or was seen |
| Run summary | derived from one run directory, not stored: validity, outcome, success, scores, hard fails, combination, and per agent and per run the four token counts, cost, tool calls, compactions, wall clock, termination, watched service, and unavailable fields |

## Detection pipeline

1. **Capture** worktree diffs and supported agent events.
2. **Parse** changed functions, types, imports, interfaces, signatures.
3. **Map** symbols, files, and tasks into the dependency graph.
4. **Detect** candidate conflicts with compiler checks and contract/schema validation.
5. **Reason** over ambiguous candidates with bounded LLM context.
6. **Intervene** with a structured report: evidence, affected files, proposed instructions.
7. **Validate** a combined candidate revision with type checks and **visible** integration tests.

**Code intelligence (Stage 7)** covers steps 2 and 3, in `weave_coord.intel`:

- A TypeScript extractor (`packages/weave_coord/extractor`, Node, the TypeScript compiler API) writes a `symbol-index`: files with hashes, symbols with printed signatures, and edges (imports, calls, references, extends, implements, type references). It reads only inside the given root and records imports it cannot resolve instead of guessing.
- `CodeGraph` (networkx) holds symbols and files with their owners, from the environment's ownership globs, and answers dependents, dependencies, cross-owner edges and impacted owners.
- `IncrementalIndexer` takes changed paths from git and re-extracts the changed files plus everything that depends on them, transitively: an inferred type can change in a file that only reaches the edit through another file. Config files, `.d.ts`, `node_modules` and files that declare globals force a full rebuild. The returned delta lists added, removed and changed symbols and edges.
- Every root and file passes `intel.paths`, which refuses any path inside an environment's `hidden`, `reference` or `mutants`, through symlinks too.

Limits: gitignored `.ts` files are indexed by a full build but not seen by git change capture; JSON and JS that TypeScript resolves are ignored; detecting files that declare globals is a heuristic.

Initial taxonomy coverage: **type incompatibility, interface mismatch, schema mismatch.** Architectural divergence, duplicate implementation, constraint violation, and behavioral conflicts are later research targets. The first environment's hardest failures are behavioral (retry and delivery semantics), so early coordination may not help with them. That is a result to measure, not to hide.

## Deployment

MVP: browser frontend + locally running backend that manages agent subprocesses and worktrees. The `weave-eval` CLI runs on the same machine with no frontend or database required. Cross-machine collaboration requires an authenticated shared server or controlled network; localhost alone is not remote collaboration.

Long term: a local daemon executes agents while a hosted workspace syncs authorized collaboration state. What code and logs leave the machine must be an explicit decision.

## Security notes

- Worktrees are not sandboxes. Run agent execution in Docker with resource limits, restricted secrets, and egress allowlisting.
- Require approval for consequential actions in the workspace (installing dependencies, network calls, pushing).
- Experiments that spend API credits or provision paid infrastructure require explicit human approval of the budget.

## Open decisions

- **First provider.** Candidate: Claude Code in headless mode, if its structured event stream exposes tool calls and usage. Verify in the adapter spike before building on it; record verified capabilities per provider. *Spike result (Claude Code 2.1.332):* tool calls, per-result usage, and cost are exposed; all eight capabilities verified. See [providers/claude-code.md](providers/claude-code.md).
- **Mid-run intervention delivery.** Whether the provider supports injecting instructions into a running session, or only stop-and-resume. This affects intervention latency and the coordinated configuration's design. *Spike result:* Claude Code accepts messages mid-run over `--input-format stream-json` (consumed at the next turn boundary) and an interrupt control request (cancels the running tool); stop-and-resume also works with a persisted session store. The sandbox runner needs an attached stdin before the harness can use it. See [providers/claude-code.md](providers/claude-code.md).
- **Hidden-asset privacy.** Keeping `hidden/` and `reference/` in a public repository risks contaminating future model training data. Consider moving them to a private submodule before any published results.
- **Grader language.** Python (pytest + Hypothesis) black-box over HTTP is the working assumption, because it keeps the grader out of the agents' TypeScript code. Revisit if contract types need sharing.
- Local-first vs hosted vs hybrid, and the auth model that follows.
- ~~Monorepo layout~~: confirmed in Stage 1. Python packages form a uv workspace; `packages/contracts` is both a Python package (`weave_contracts`) and a pnpm package (`@weave/contracts`).
