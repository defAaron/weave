# AgentMerge

> Coordination infrastructure for parallel software engineering agents.

AgentMerge is a collaborative workspace where AI coding agents implement software in isolated Git worktrees while humans supervise, redirect, and approve their work. Its core is a coordination engine that detects **semantic conflicts** between agents (incompatible types, interfaces, and schemas) before integration, instead of after a failed merge.

**Cursor helps an engineer work with an agent. AgentMerge helps a team coordinate multiple agents.**

## Status

Pre-implementation. The repository has documentation only. No code exists and no benchmark results exist yet.

## Documentation

| Document | Contents |
|---|---|
| [idea.md](idea.md) | Full product concept: thesis, workflow, features, risks |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System components, data flow, technology choices |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Development stages with execution tags (`orchestration`, `branch`) |
| [docs/WORKFLOW.md](docs/WORKFLOW.md) | Commit conventions and the `orchestration` / `branch` execution protocols |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Benchmark design, configurations, and metrics |

## MVP at a glance

- One TypeScript repository, two instances of one coding agent provider.
- Separate Git worktrees with live file-change streaming.
- Shared diff viewing, presence, and review annotations.
- Incremental symbol and dependency extraction.
- Deterministic plus LLM-assisted detection of type, interface, and schema conflicts.
- Human-approved corrective instructions.
- Combined-revision validation and a reproducible benchmark.

**First milestone (vertical slice):** two agents produce incompatible changes, AgentMerge raises one evidence-backed alert, a human approves one correction, and a combined integration test passes.

## Planned stack

Next.js + TypeScript, Monaco, Yjs, WebSockets, FastAPI, Git worktrees, Docker, TypeScript Compiler API, NetworkX, PostgreSQL. See [ARCHITECTURE.md](docs/ARCHITECTURE.md).
