# Architecture

This describes the intended MVP architecture. Nothing here is implemented yet; treat it as a design to validate.

## Principles

1. **Agent worktrees are authoritative for code.** AgentMerge never auto-merges divergent source files.
2. **CRDTs hold review state only.** Yjs synchronizes annotations, comments, approvals, and presence, not source code.
3. **Deterministic first, LLM second.** Static analysis filters candidates; the LLM reasons only over bounded, ambiguous cases.
4. **Reports are tied to revisions.** Every conflict report records the worktree revisions it was computed against so stale reports can be invalidated.
5. **Humans approve interventions.** No speculative fix is applied automatically.
6. **Start simple.** One backend process and an in-process event queue; add Redis Streams only when needed.

## Data flow

```mermaid
flowchart TD
    H1[Engineer 1] --> UI[Collaborative workspace]
    H2[Engineer 2] --> UI
    UI <--> O[Orchestration server]
    O --> A[Agent A / worktree A]
    O --> B[Agent B / worktree B]
    A --> E[File changes and agent events]
    B --> E
    E --> G[Incremental AST and dependency graph]
    G --> R[Semantic reasoning engine]
    R --> P[Conflict reports and proposed interventions]
    P --> UI
    UI -->|Approved intervention| O
    P --> V[Combined candidate validation]
    V --> UI
```

## Components

| Component | Responsibility | Technology |
|---|---|---|
| Workspace UI | Agents panel, diff viewer, graph, activity, coordination sidebar | Next.js, TypeScript, Monaco |
| Collaboration layer | Presence, cursors, annotations, approvals | Yjs over WebSockets |
| Orchestration server | Sessions, worktree lifecycle, agent subprocesses, event fan-out | FastAPI |
| Agent adapters | Launch, stream output, deliver instructions per provider | Claude Code, Codex CLI, Cursor CLI (capabilities must be verified) |
| Change capture | File watching, debounced incremental diffs per worktree | Filesystem watchers + Git |
| Code intelligence | Symbol extraction, dependency graph, incremental updates | TypeScript Compiler API, NetworkX |
| Detection engine | Deterministic checks, candidate filtering | Python |
| Reasoning engine | Structured LLM analysis of ambiguous candidates | Claude or GPT |
| Validation | Build an integration worktree, run type checks and tests | Git worktrees, Docker |
| Persistence | Sessions, tasks, reports, decisions | PostgreSQL (pgvector optional) |
| Observability | Traces across capture → detection → intervention | OpenTelemetry |

## Detection pipeline

1. **Capture** worktree diffs and supported agent events.
2. **Parse** changed functions, types, imports, interfaces, signatures.
3. **Map** symbols, files, and tasks into the dependency graph.
4. **Detect** candidate conflicts with deterministic checks.
5. **Reason** over ambiguous candidates with bounded LLM context.
6. **Intervene** with a structured report: evidence, affected files, proposed instructions.
7. **Validate** a combined candidate revision with type checks and integration tests.

Initial taxonomy coverage: **type incompatibility, interface mismatch, schema mismatch.** Architectural divergence, duplicate implementation, constraint violation, and behavioral conflicts are later research targets.

## Deployment (MVP)

Browser frontend + locally running backend that manages agent subprocesses and worktrees. Cross-machine collaboration requires an authenticated shared server or controlled network; localhost alone is not remote collaboration.

Long term: a local daemon executes agents while a hosted workspace syncs authorized collaboration state. What code and logs leave the machine must be an explicit decision.

## Security notes

- Worktrees are not sandboxes. Run agent execution in Docker with restricted secrets and network access.
- Require approval for consequential actions (installing dependencies, network calls, pushing).

## Open decisions

- Local-first vs hosted vs hybrid, and the auth model that follows.
- Which agent CLIs support streaming tool events and live redirection (verify before building on it).
- Repository layout (monorepo with `apps/web` and `services/api` is the working assumption).
