# Code-intelligence benchmarks

## `incremental_latency.py`

Measures how long it takes to update the code graph after a one-file change on the payments-v1 starting repo.

What it does:

1. Copies `environments/payments-v1/repo` into a temporary git repo. Only that directory is copied, never the environment's `hidden/`, `reference/` or `mutants/`.
2. Builds the graph with `IncrementalIndexer.build`.
3. Makes N one-file edits (default 20), committing each one. The edits cover 10 source files spread across the packages. Each file first gets an exported function appended, then that function's parameter type is changed.
4. Times `changed_paths` plus `IncrementalIndexer.update` for each edit.

The commit and the equivalence check run outside the timed section. The equivalence check compares the updated graph with `CodeGraph.from_index(extract(repo))`.

Run it after `pnpm install --frozen-lockfile && pnpm --filter @weave/extractor build`:

```sh
uv run python packages/weave_coord/bench/incremental_latency.py            # 20 edits
uv run python packages/weave_coord/bench/incremental_latency.py --edits 40 --json report.json
```

Reading the output:

- p95 is the nearest-rank percentile, so with 20 edits it is the 19th fastest update.
- The script exits with status 1 if any update differed from a full rebuild.

### Local measurement (not CI)

Measured on 2026-12-21 on an Apple M5 (10 cores, 16 GiB) running macOS 27.0.1, with Node v22.23.2 and Python 3.11.16. The machine was running other work at the same time. The budget is 2 s at p95 for a one-file change.

| run | phase | median | p95 | max |
|---|---|---|---|---|
| 1 | git | 0.017 s | 0.022 s | 0.024 s |
| 1 | extract | 0.809 s | 1.167 s | 1.297 s |
| 1 | apply | 0.001 s | 0.002 s | 0.002 s |
| 1 | **total** | **0.834 s** | **1.188 s** | **1.317 s** |
| 2 | git | 0.017 s | 0.019 s | 0.029 s |
| 2 | extract | 0.746 s | 1.089 s | 1.192 s |
| 2 | apply | 0.001 s | 0.002 s | 0.002 s |
| 2 | **total** | **0.766 s** | **1.108 s** | **1.212 s** |

- Both runs passed the budget and all 40 updates were equivalent to a full rebuild.
- The initial full build took 2.28 s and 2.30 s.
- Each update re-extracted 1 to 5 files: the changed file plus its transitive dependents.
- Almost all the time goes to the extractor call. Most of that is Node startup and building one TypeScript Program, including its lib files, for each project touched. Edits whose dependents span several projects are the slowest (for example `services/order-service/src/app.ts`, 1.0 to 1.3 s).

If p95 ever goes over budget, the cheapest credible fix is a long-lived extractor process that keeps each project's Program and reuses it through `ts.createProgram(..., oldProgram)`. That removes Node startup and lib re-parsing from every update. It needs a change to the extractor and its wrapper, which this branch does not own.
