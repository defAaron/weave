# packages/contracts

Shared contracts between the execution core, evaluation infrastructure, coordination engine, and UI.

| Schema | Written by | Stored as |
|---|---|---|
| `environment-manifest` | Environment authors | `environments/<id>/manifest.yaml` |
| `trace-event` | Trace normalizer | `traces.jsonl` in the run directory |
| `conflict-report` | Coordination engine | Run directory |
| `grade-result` | Hidden grader | Run directory |
| `run-manifest` | Experiment runner | `run.json` in the run directory |
| `experiment` | Experiment authors | `experiments/<id>/*.yaml` |
| `run-summary` | `weave-eval run` | Not stored: derived from the run directory |
| `common` | n/a | Shared definitions referenced by the others |

## Source of truth

`schemas/*.schema.json` (JSON Schema draft-07) are authoritative. These are generated from them and
must never be edited by hand:

- Python: `src/weave_contracts/generated/` (Pydantic v2), re-exported from `weave_contracts.models`.
- TypeScript: `ts/src/generated/`, re-exported from `ts/src/index.ts`.

After editing a schema, run `make generate` and commit the schema and generated code together. CI
fails if generated code drifts from the schemas.

## Conventions

- Constrained strings (identifiers, hashes, versions, relative paths) are inlined rather than
  `$ref`'d so codegen emits plain `str`/`string` fields.
- Optional fields accept `null` as well as omission, because Pydantic serializes unset optionals as
  `null`.
- Every schema has a valid example in `examples/valid/` and targeted negative cases in
  `examples/invalid/` (named `<schema>--<case>.json`). Round-trip tests run both languages over them.

## Validation

```python
from weave_contracts.schemas import validate  # raises ContractValidationError
from weave_contracts.models import GradeResult  # Pydantic model
```

```ts
import { validationErrors, type GradeResult } from "@weave/contracts";
```
