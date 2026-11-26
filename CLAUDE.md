# Weave

Read before working:

- [idea.md](idea.md): product concept and scope.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components and principles.
- [docs/ROADMAP.md](docs/ROADMAP.md): stages and their execution tags.
- [docs/WORKFLOW.md](docs/WORKFLOW.md): commit conventions, tag protocols, experiment lifecycle.
- [docs/EVALUATION.md](docs/EVALUATION.md): environments, grading, metrics.

Rules:

- Commit using **stagger commits** (one commit per key change; `fix:` `feat:` `docs:` `build:` `test:`). See WORKFLOW.md §1.
- Before starting a stage, check its tags in ROADMAP.md and follow the matching protocol in WORKFLOW.md §2:
  - `orchestration`: delegate heavy work to subagents with full context; verify every result.
  - `branch`: output the branch-plan JSON first; merge only when all gates pass.
- Agent worktrees own generated code; never auto-merge divergent source files.
- Do not invent progress percentages or benchmark results.
- Hidden evaluation assets (`environments/*/hidden`, `reference`, `mutants`) must never be mounted into agent sandboxes, loaded by the coordination engine, or put in any agent or coordination prompt.
- Do not run agents against paid APIs, launch benchmark runs, or provision paid infrastructure without explicit approval of a budget.
- Record only telemetry a provider actually exposes; mark the rest unavailable.
- Evaluation code must run without the workspace UI or database.
