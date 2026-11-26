# Evaluation

**Research question:** does coordination improve the correctness and efficiency of parallel coding agents compared with independent execution?

No benchmark results exist yet. Claimed benefits are hypotheses.

## Configurations

| Config | Description |
|---|---|
| Baseline A | One coding agent completes all tasks |
| Baseline B | Independent parallel agents in separate worktrees |
| AgentMerge | Coordinated parallel agents with detection and interventions |
| Ablation (optional) | Deterministic analysis only vs deterministic + LLM reasoning |

## Task environments

- Repositories with interdependent engineering tasks.
- Known conflict cases **and** clean negative examples.
- Hidden integration tests.
- Realistic multi-file changes, not only trivial type mismatches.

## Controls

- Hold model, task, starting revision, and budget constant where possible.
- Repeat runs and report variation.
- Track human interventions separately under a consistent approval policy.

## Metrics

| Metric | Definition |
|---|---|
| Integration test pass rate | Fraction of hidden tests passing on the combined revision |
| Conflict precision | True alerts / all alerts |
| Conflict recall | Detected true conflicts / all labeled true conflicts |
| Detection latency | Time from observable conflict introduction to alert |
| Task completion time | Wall-clock time to a validated result |
| Token consumption | Implementation and coordination tokens, reported separately |
| Rework | Changes required after initial implementation, measured consistently |
| Human interventions | Number of manual decisions or corrective actions |

## Reporting

Report false positives, missed conflicts, and coordination overhead alongside successes. Keep the demo fixture separate from broader experimental claims.
