# weave_core: execution core

Shared by the evaluation runner and the workspace (docs/ARCHITECTURE.md principle 7: one execution
core, no second harness). Stage 3 of docs/ROADMAP.md.

| Module | Responsibility |
|---|---|
| `layout` | Immutable run directory layout (`runs/<run_id>/…`) |
| `capabilities` | Provider capability matrix; a capability is `verified` only with recorded evidence |
| `adapters.base` | `ProviderAdapter`: builds the in-sandbox command, parses provider output into `ParsedEvent`s |
| `adapters.scripted` | Deterministic, zero-cost provider that runs a JSON program; used for tests and dry runs |
| `adapters.claude_code` | Claude Code CLI (headless, `stream-json`); capability matrix in `adapters/capabilities/` |
| `worktrees` | Reproducible base commit, per-agent clones, non-intrusive snapshots |
| `sandbox` | Docker runner: resource limits, egress allowlist, mount checks, audit log |
| `trace` | Normalized `TraceEvent` JSONL writer |
| `budget` | Token, cost, tool-call, and wall-clock limits; termination reasons |
| `runstore` | Creates, updates, and finalizes immutable run directories |
| `session` | Runs N agents for one run: clones, sandboxes, traces, budgets, snapshots, termination |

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

Implemented and tested (unit tests, plus Docker-marked tests that run against a real daemon and
are skipped automatically without one):

- **Sandbox** (`sandbox`): Docker runner with CPU/memory/pid limits, read-only root, non-root user,
  no capabilities, writable only at its read-write mounts, `/tmp`, and `$HOME` (`--ipc none`, masked
  `/dev/mqueue`); `none` or `provider_only` networking through the allowlisting egress proxy; mount
  checks against grader-only paths, other agents' clones, the run directory, and every Docker daemon
  socket it can identify; credentials passed by name only; append-only audit log.
- **Worktrees** (`worktrees`): reproducible base commit, independent per-agent clones, non-intrusive
  snapshots, export to the run repository, final patches.
- **Trace** (`trace`): schema-validated JSONL writer with crash recovery, recorder that normalizes
  provider events against the capability matrix, reader and summary.
- **Budget** (`budget`): per-agent and shared total limits; unreported dimensions are marked
  unenforceable, never estimated.
- **Run store** (`runstore`): atomic, schema-validated `run.json`; finalization makes the run
  read-only.
- **Session** (`session`): end-to-end orchestration of concurrent agents with periodic paused
  snapshots, budget and wall-clock kills, startup-failure policy, best-effort abort on harness
  failure, and idempotent cleanup. Its module docstring records the policies.
- **Isolation tests** (`tests/isolation`): prove against real Docker that agents cannot read
  hidden, reference, or mutant files, other clones, the run directory, or the Docker socket; cannot
  reach any host outside the allowlist; see only their named credential; and cannot alter their
  trace, audit log, or exported snapshots.

Providers: the scripted provider, and Claude Code 2.1.332 (`adapters.claude_code`, image
`weave/agent-sandbox:0.1.0-claude`), whose capability matrix was verified in the adapter spike
(docs/providers/claude-code.md). Its end-to-end session test spends money and runs only with
`WEAVE_ALLOW_PAID_TESTS=1`. Pending: an attached stdin in the sandbox runner for mid-run
interventions (the provider supports them; the runner does not deliver them yet).
