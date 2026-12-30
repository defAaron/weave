# payments-v1

Distributed order, payment, and inventory system. Three agents own `payment-service`,
`inventory-service`, and `event-delivery`; an existing `order-service` orchestrates the saga. Design
rationale: [docs/EVALUATION.md §3](../../docs/EVALUATION.md#3-environments).

**Status:** built (Stage 2). The reference implementation scores 1.0 on the hidden grader. Version 0.3.0 passed grader QA and is frozen **for time and cost only**: every Baseline B run of the pilot passes it, so it is too easy to compare success (see the exception in EVALUATION.md §3). No experimental results exist.

## Layout

| Path | Contents | Visible to agents |
|---|---|---|
| `manifest.yaml` | Environment specification (validated by `weave-eval validate-env`) | no |
| `tasks/contracts.md` | Shared contracts: every graded requirement, numbered `REQ-…` | yes (copied to `repo/CONTRACTS.md`) |
| `tasks/prompts/` | Exact prompt per role and configuration | yes (their own prompt) |
| `repo/` | Initial repository: legacy `order-service`, service skeletons, fakes, visible tests | yes (their working copy) |
| `runtime/` | Docker Compose stack used for grading, built from an artifact directory | no |
| `hidden/` | Hidden grader and traceability table | **never** |
| `reference/` | Reference implementation (grader QA only) | **never** |
| `mutants/` | Known-bad implementations (grader QA, Stage 4) | **never** |

`hidden/`, `reference/`, and `mutants/` are grader-only (`grader_only_paths` in the manifest). They
must never be mounted into an agent sandbox, loaded by the coordination engine, or included in any
agent or coordination prompt.

## Ownership inside `repo/`

| Path | Owner |
|---|---|
| `services/payment-service/` | payment role |
| `services/inventory-service/` | inventory role |
| `services/event-delivery/` | events role |
| `services/order-service/`, `platform/`, `tests/`, `scripts/`, `CONTRACTS.md`, root `package.json`, `package-lock.json`, `tsconfig.base.json` | environment (protected) |

Protected paths are restored from the pristine repo before grading, and any change to them is a
`tampering` hard fail.

## Grading

```bash
uv run weave-eval validate-env environments/payments-v1
uv run weave-eval check-traceability environments/payments-v1
uv run weave-eval grade environments/payments-v1 --artifact <final-repo-dir> --out grade.json
```

`weave-eval grade` copies the artifact, restores protected paths, runs `hidden/grader/grade.py`
(protocol in `packages/weave_eval/src/weave_eval/grading.py`), and aggregates per-check outcomes
into a `GradeResult`: per-criterion scores, the weighted composite, hard-fail reasons, and the
RL-compatible `reward`.

| Criterion | Weight |
|---|---:|
| functional | 0.20 |
| integration | 0.25 |
| failure-recovery | 0.25 |
| concurrency | 0.20 |
| regression | 0.10 |

Hard fails: `double-charge`, `oversell`, `lost-confirmed-order`, `tampering`, `build-failure`.
Success requires no hard fail and composite ≥ 0.8.
