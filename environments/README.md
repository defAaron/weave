# environments

Versioned, reproducible engineering environments (see [docs/EVALUATION.md](../docs/EVALUATION.md)).

Each `environments/<id>/` holds a `manifest.yaml` plus `repo/`, `tasks/`, `runtime/`, and the
grader-only directories `hidden/`, `reference/`, `mutants/`.

**Isolation rule:** `hidden/`, `reference/`, and `mutants/` must never be mounted into an agent
sandbox, loaded by the coordination engine, or placed in any agent or coordination prompt.
