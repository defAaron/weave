# Weave

> Coordination and evaluation infrastructure for parallel software engineering agents.

Weave is a collaborative workspace where AI coding agents implement software in isolated Git worktrees while humans supervise, redirect, and approve their work. It is built on two interconnected systems:

- **Coordination infrastructure** detects **semantic conflicts** between agents (incompatible types, interfaces, schemas, and later behavioral assumptions) before integration, and proposes evidence-backed corrective interventions.
- **Evaluation infrastructure** runs agents in realistic, reproducible engineering environments, grades the combined result with hidden executable tests and fault injection, and measures whether coordination actually helps. It runs on its own as a CLI, without the workspace.

The question it is built to answer: **can multiple frontier coding agents reliably build complex software together, and does intelligent coordination measurably improve their performance?**

**Cursor helps an engineer work with an agent. Weave helps a team coordinate multiple agents, and measures whether that coordination works.**

## Status

| Area | State |
|---|---|
| Documentation and design | Written; under review |
| Stage 1: scaffolding and shared schemas | Implemented: monorepo, contract schemas with generated Pydantic and TS types, `weave-eval validate-env`, CI workflow |
| Stage 2: `payments-v1` environment | Implemented: shared contracts (45 requirements), legacy order-service, fakes, grading runtime, reference implementation, hidden grader (58 checks since 0.3.0), `weave-eval grade`. 0.3.0 is frozen for time and cost only: too easy to compare success |
| Stage 3: execution harness | Implemented: Docker sandbox with egress allowlist, worktrees, traces, budgets, run store, session, Claude Code adapter with a verified capability matrix |
| Stage 4: grader validation | Done: grader 0.3.0 passed a 68-artifact QA corpus (zero flakes, mutation score 0.90) |
| Coordination engine, UI | Not implemented |
| Benchmark results | **None exist** |

Everything below the Development section describes **planned** functionality.

## Development

Requires Python 3.11+ with [uv](https://docs.astral.sh/uv/), Node 22+ with pnpm, and Docker (from Stage 2).

```bash
make install        # uv sync + pnpm install
make check          # lint, type check, tests (Python and TypeScript)
make generate       # regenerate contract types after editing packages/contracts/schemas
uv run weave-eval validate-env packages/weave_eval/tests/fixtures/envs/example-env
```

## Technical differentiators (planned)

- **Realistic environments:** a distributed order, payment, and inventory system in which three agents each own one service, with designed integration hazards (idempotency, at-least-once delivery, reservation expiry, event reordering).
- **Hidden, executable grading:** black-box integration tests, property-based tests, fault injection, and business-invariant checks against environment-owned ground truth. RL-compatible reward output.
- **Grader quality assurance:** graders validated against reference, alternative, incorrect, mutated, hardcoded, and adversarial implementations, plus repeat runs for flakiness.
- **Controlled experiments:** single agent, independent parallel agents, shared context, and fully coordinated agents, with ablations under equal budgets.
- **Normalized execution traces** and a failure taxonomy that separates confirmed causes from plausible ones.
- **Hybrid coordination engine:** deterministic static analysis first, LLM reasoning for ambiguous behavioral cases, with no access to hidden evaluation data.

## Roadmap at a glance

| Priority | Focus |
|---|---|
| P0 | Reproducible environment, execution harness, hidden grader, reference implementation |
| P1 | Grader validation, baseline experiments, traces, failure analysis |
| P2 | Coordination engine and controlled coordination experiments |
| P3 | Collaborative workspace and evaluation interface |
| P4 | More environments, providers, and scale |

**Next milestone:** the experiment runner and baselines (Stage 5; its pilot and baseline runs need an approved budget). See [ROADMAP.md](docs/ROADMAP.md).

## Documentation

| Document | Contents |
|---|---|
| [idea.md](idea.md) | Full product concept: thesis, workflow, features, risks, evaluation direction |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Systems, components, isolation boundaries, data flows, schemas |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Environments, grading, grader QA, configurations, metrics, failure analysis |
| [docs/ROADMAP.md](docs/ROADMAP.md) | P0–P4 stages with dependencies and execution tags |
| [docs/WORKFLOW.md](docs/WORKFLOW.md) | Commit conventions, execution tags, experiment lifecycle |

## Planned stack

Next.js + TypeScript, Monaco, Yjs, WebSockets, FastAPI, Git worktrees, Docker, TypeScript Compiler API, NetworkX, PostgreSQL; Python (pytest, Hypothesis) for the evaluation infrastructure and graders. See [ARCHITECTURE.md](docs/ARCHITECTURE.md).
