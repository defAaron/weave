# weave_core: execution core

Shared by the evaluation runner and the workspace (docs/ARCHITECTURE.md principle 7: one execution
core, no second harness). Stage 3 of docs/ROADMAP.md.

| Module | Responsibility |
|---|---|
| `layout` | Immutable run directory layout (`runs/<run_id>/…`) |
| `capabilities` | Provider capability matrix; a capability is `verified` only with recorded evidence |
| `adapters.base` | `ProviderAdapter`: builds the in-sandbox command, parses provider output into `ParsedEvent`s |
| `adapters.scripted` | Deterministic, zero-cost provider that runs a JSON program; used for tests and dry runs |
| `worktrees` | Reproducible base commit, per-agent clones, non-intrusive snapshots |
| `sandbox` | Docker runner: resource limits, egress allowlist, mount checks, audit log |
| `trace` | Normalized `TraceEvent` JSONL writer |
| `budget` | Token, cost, tool-call, and wall-clock limits; termination reasons |

## Design decisions

- **Clones, not `git worktree`.** A worktree's `.git` file references the parent repository by host
  path, which does not exist inside the sandbox. Each agent gets an independent clone of the base
  repository instead. (Recorded as a deviation in docs/ARCHITECTURE.md.)
- **Reproducible base commit.** The environment's `repo/` is committed with a fixed author,
  committer, and timestamp, so identical content yields an identical commit hash that the manifest
  can pin (`repo.commit`).
- **Non-intrusive snapshots.** Snapshots use a temporary index plus `commit-tree` and are stored
  under `refs/weave/snapshots/<n>`; the agent's own HEAD, index, and branches are untouched.
- **Isolation by construction.** A sandbox mounts only the agent's own clone (read-write), its
  inputs, and adapter support files (read-only). `check_mounts` rejects any mount overlapping a
  grader-only path or another agent's clone.
- **Egress allowlist.** `provider_only` puts the agent on an internal Docker network whose only
  reachable host is an allowlisting proxy; `none` disables networking.
- **Observable telemetry only.** Fields a provider does not expose go into `TraceEvent.unavailable`.
  Budgets on unexposed dimensions are reported as unenforceable, never estimated.

## Status

Interfaces and the scripted provider exist. Implementations are built on the Stage 3 work branches.
The real provider adapter (the adapter spike) needs an approved budget before it runs.
