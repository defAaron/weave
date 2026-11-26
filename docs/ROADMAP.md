# Roadmap

Stages with execution tags. Tag meanings are defined in [WORKFLOW.md](WORKFLOW.md#2-execution-tags):

- **`orchestration`**: heavy execution; split into delegated subagent tasks.
- **`branch`**: parallelizable or experimental; run on isolated branches with gated merges.

| # | Stage | Tags | Why tagged |
|---|---|---|---|
| 0 | Docs & foundation | none | Small, sequential, sets conventions |
| 1 | Scaffolding | none | One coherent setup; parallel work would conflict on root config |
| 2 | Collaboration | `orchestration` `branch` | Frontend and realtime backend are separable and large |
| 3 | Agent integration | `orchestration` `branch` | Heavy systems work; per-provider adapter capability spikes |
| 4 | Code intelligence | `orchestration` `branch` | Extraction, graph, incremental updates are separable with isolated tests |
| 5 | AI coordination | `orchestration` `branch` | Deterministic checks vs LLM reasoning are parallel; prompt design needs spikes |
| 6 | Intervention | `orchestration` | Cross-cutting; touches UI, server, and adapters sequentially, so parallel branches would collide |
| 7 | Benchmarking | `orchestration` `branch` | Fixture repos and baseline runners are independent and heavy |
| 8 | Vertical slice demo | `orchestration` | Integration and hardening across all components |

---

## Stage 0: Docs & foundation

Tags: none

- README, architecture, roadmap, workflow, evaluation docs.
- Commit and tagging conventions.

**Exit:** docs committed on `main`.

## Stage 1: Scaffolding

Tags: none

- Monorepo layout: `apps/web` (Next.js), `services/api` (FastAPI), `packages/` for shared types.
- Linting, formatting, type checking, test runners, CI skeleton.
- Shared event and conflict-report schemas (the contract later stages build against).

**Exit:** `web` and `api` start locally; CI runs lint, type check, and an empty test suite green.

## Stage 2: Collaboration

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `collab/monaco-diff` | parallel_task | `apps/web` code and diff viewer |
| `collab/ws-transport` | parallel_task | `services/api` WebSocket sessions, reconnection |
| `collab/yjs-presence` | parallel_task | Yjs docs for presence, cursors, annotations |

**Exit:** two browsers see shared presence and annotations on the same diff; reconnect restores state.

## Stage 3: Agent integration

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `agents/worktree-lifecycle` | parallel_task | Create, list, clean up worktrees |
| `agents/subprocess-runner` | parallel_task | Launch and supervise agent processes in Docker |
| `agents/file-watch-stream` | parallel_task | Debounced diffs streamed as events |
| `agents/adapter-spike-<provider>` | spike | Verify what each CLI exposes: streaming, tool events, resume, redirection |

**Exit:** two agent sessions run in separate worktrees and their file changes stream live to the UI. Adapter capabilities are documented from verified behavior.

## Stage 4: Code intelligence

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `intel/ts-extraction` | parallel_task | TypeScript Compiler API symbol/type/signature extraction |
| `intel/dep-graph` | parallel_task | NetworkX graph of symbols, files, tasks |
| `intel/incremental` | parallel_task | Incremental update on diff; depends on extraction + graph interfaces |
| `intel/extraction-tests` | isolated_test | Fixture-based extraction correctness tests |

**Exit:** a diff in one worktree updates the graph within a latency budget; extraction tests pass.

## Stage 5: AI coordination

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `coord/deterministic-checks` | parallel_task | Type, interface, schema candidate detection |
| `coord/llm-reasoning` | parallel_task | Bounded context selection, structured report output |
| `coord/prompt-spike` | spike | Compare prompt/context strategies on labeled fixtures |
| `coord/revision-invalidation` | parallel_task | Tie reports to revisions; drop stale reports |

**Exit:** the UUID-vs-integer fixture yields one evidence-backed report; clean negatives yield none.

## Stage 6: Intervention

Tags: `orchestration`

Sequential subtasks delegated to subagents:

1. Approval UI (approve / dismiss / discuss) and decision history.
2. Instruction delivery through verified adapters, with a manual-resume fallback.
3. Integration worktree construction and combined validation (type check + tests).

**Exit:** an approved correction reaches the agent, the updated change is re-analyzed, and combined validation runs.

## Stage 7: Benchmarking

Tags: `orchestration` `branch`

| Branch | Type | Scope |
|---|---|---|
| `bench/fixture-repos` | parallel_task | Task repos with known conflicts, clean negatives, hidden tests |
| `bench/runner` | parallel_task | Baseline A, Baseline B, AgentMerge configurations |
| `bench/metrics` | parallel_task | Metric collection and reporting |
| `bench/ablation` | spike | Deterministic-only vs deterministic + LLM |

**Exit:** reproducible runs across configurations with variance reported. See [EVALUATION.md](EVALUATION.md).

## Stage 8: Vertical slice demo

Tags: `orchestration`

- Run the same tasks with independent and coordinated agents.
- Show the incompatibility, the live alert, evidence, approved intervention, and final validation.
- Keep the demo fixture separate from experimental claims.

**Exit:** the demo runs end to end from a clean checkout.
