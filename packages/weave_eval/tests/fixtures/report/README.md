# Report fixtures

Synthetic inputs for `test_report.py`. **None of these numbers are results.**

- `inputs/example.json`: a copy of `packages/contracts/examples/valid/experiment-metrics.json`
  (synthetic: true).
- `inputs/unavailable.json`: `metrics_from_runs` on the runs of `../metrics/runs.json`, edited so no
  run succeeds and some cost, token and wall-clock values are missing; `synthetic` was then set to
  false to exercise the report without the banner. Hand-made, not a result.
- `inputs/coordination.json`: `metrics_from_runs` on `../metrics/coordination.json`.
- `inputs/labels.json`: hand-made failure labels for the coordination case; evidence strings carry
  markup on purpose.
- `expected/`: golden Markdown and HTML. Regenerate with
  `WEAVE_UPDATE_GOLDEN=1 uv run pytest -q packages/weave_eval/tests/test_report.py`, then review the diff.
