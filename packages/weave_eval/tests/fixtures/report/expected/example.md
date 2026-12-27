> **SYNTHETIC: scripted runs. A pipeline test, not a result.**

# Experiment report: scripted-baselines-01

- Experiments: scripted-baselines-01
- Generated at: 2026-12-21T12:00:00+00:00
- Runs read (2): scripted-baselines-01-baseline-a, scripted-baselines-01-baseline-b
- Bootstrap: 10000 resamples, seed 20261221, confidence 0.95, percentile method

Every number comes from the metrics file and is only rounded: rates as percentages and rate differences as percentage points (pp) to one decimal, rewards, scores and kappa to three decimals, token ratios to three decimals, USD to four decimals, tokens to whole numbers with thousands separators, seconds and tool calls to one decimal. An estimate reads value [CI low, CI high] (n=runs, missing=runs without the value); no brackets means no interval. Counts of runs read and of labels are counted from the inputs.

Intervals: success and environment-failure rates use the Wilson score interval, and differences in success rate use Newcombe's score interval (paired by seed where marked), so a sample of all successes or all failures still gets an interval of nonzero width. Every other interval is a percentile bootstrap. interval unreliable: under five runs: a bootstrap interval from fewer than five runs (in the smaller sample, for a difference or ratio), too few for the bootstrap to be trusted.

## Runs

| Configuration | Total | Valid | Invalid | Ungraded | Environment failure rate | Combination failed | Out of area | Lost database |
|---|---|---|---|---|---|---|---|---|
| baseline-a | 3 | 3 | 0 | 0 | 0.0% [0.0%, 0.0%] (n=3) | 0 | 0 | 0 |
| baseline-b | 3 | 3 | 0 | 0 | 0.0% [0.0%, 0.0%] (n=3) | 0 | 0 | 0 |

Invalid reasons (runs):

- baseline-a: none
- baseline-b: none

Out-of-area runs are valid runs with edits outside an agent's area. Their diagnostic grades are excluded from every number in this report.

## Task success

| Configuration | Success rate | Mean reward | Reward sd | Hard-fail runs |
|---|---|---|---|---|
| baseline-a | 0.0% [0.0%, 0.0%] (n=3) | 0.277 [0.277, 0.277] (n=3; interval unreliable: under five runs) | 0.000 | 0 |
| baseline-b | 0.0% [0.0%, 0.0%] (n=3) | 0.277 [0.277, 0.277] (n=3; interval unreliable: under five runs) | 0.000 | 0 |

Mean score per criterion over graded valid runs:

| Configuration | functional | integration |
|---|---|---|
| baseline-a | 0.143 [0.143, 0.143] (n=3; interval unreliable: under five runs) | 0.375 [0.375, 0.375] (n=3; interval unreliable: under five runs) |
| baseline-b | 0.143 [0.143, 0.143] (n=3; interval unreliable: under five runs) | 0.375 [0.375, 0.375] (n=3; interval unreliable: under five runs) |

## Comparisons

| A | B | Metric | Difference (B - A) | Paired by seed | Capped runs (A / B) |
|---|---|---|---|---|---|
| baseline-a | baseline-b | Mean reward | 0.000 [0.000, 0.000] (n=3; interval unreliable: under five runs) | yes | — |

n counts pairs when paired by seed, otherwise the runs of both configurations. Success-rate differences are in percentage points.

## Cost and tokens

Cost is the main comparison; tokens explain it. Cost is the CLI's reported list price, not an invoice.

| Configuration | Capped runs | Cost per run (USD) | Agent time per run (s) | Total cost, all runs (USD) | Cost per successful run (USD) | Cost of valid runs (USD) | Successful runs |
|---|---|---|---|---|---|---|---|
| baseline-a | 1 | 0.4200 [0.4000, 0.4400] (n=3; interval unreliable: under five runs) | 900.0 [850.0, 950.0] (n=3; interval unreliable: under five runs) | 1.2600 | unavailable: undefined: no successful run | 1.2600 | 0 |
| baseline-b | 1 | 0.4200 [0.4000, 0.4400] (n=3; interval unreliable: under five runs) | 900.0 [850.0, 950.0] (n=3; interval unreliable: under five runs) | 1.2600 | unavailable: undefined: no successful run | 1.2600 | 0 |

Total cost includes invalid runs. Cost per successful run is the cost of all valid runs, failures included, divided by successful runs.

Agent time is the wall clock of a run's longest agent session. Combining and grading the work are left out.

Caution: capped runs stopped on their budget, so their cost understates what finishing would have cost. Do not treat their cost as the cost of the task.

Mean tokens per run, one column per type. The four types are never added together: cache reads are cheap and would dominate a combined count.

| Configuration | Input | Output | Cache write | Cache read |
|---|---|---|---|---|
| baseline-a | 200 (n=3) | 1,500 (n=3) | 10,940 (n=3) | 308,217 (n=3) |
| baseline-b | 200 (n=3) | 1,500 (n=3) | 10,940 (n=3) | 308,217 (n=3) |

Token ratio: mean tokens of the configuration / mean tokens of the reference, per type.

| Configuration | Reference | Input | Output | Cache write | Cache read |
|---|---|---|---|---|---|
| baseline-b | baseline-a | 1.000 [0.900, 1.100] (n=3; interval unreliable: under five runs) | 1.000 [0.900, 1.100] (n=3; interval unreliable: under five runs) | 1.000 [0.900, 1.100] (n=3; interval unreliable: under five runs) | 1.000 [0.900, 1.100] (n=3; interval unreliable: under five runs) |

Tool calls, mean per run:

| Configuration | Tool calls |
|---|---|
| baseline-a | 120.0 [100.0, 140.0] (n=3; interval unreliable: under five runs) |
| baseline-b | 120.0 [100.0, 140.0] (n=3; interval unreliable: under five runs) |

Each run, invalid runs included:

| Run | Configuration | Valid | Success | Capped | Cost (USD) | Agent time (s) | Input | Output | Cache write | Cache read |
|---|---|---|---|---|---|---|---|---|---|---|
| scripted-baselines-01-baseline-a | baseline-a | yes | yes | yes | 0.4200 | 900.0 | 200 | 1,500 | 10,940 | 308,217 |
| scripted-baselines-01-baseline-b | baseline-b | yes | yes | yes | 0.4200 | 900.0 | 200 | 1,500 | 10,940 | 308,217 |

## Coordination

| Configuration | Runs labeled | Reports | True conflicts | Precision | Recall | Detection latency (s) | Kappa | Overhead |
|---|---|---|---|---|---|---|---|---|
| baseline-b | 3 | 4 | 2 | 50.0% [25.0%, 75.0%] (n=3; interval unreliable: under five runs) | 100.0% [100.0%, 100.0%] (n=3; interval unreliable: under five runs) | 42.0 [30.0, 60.0] (n=2; interval unreliable: under five runs) | unavailable: no double-labeled runs (n=0) | not recorded (Stage 8) |

Precision: reports matching a true conflict / all reports. Recall: true conflicts matched by a report / all true conflicts. Kappa: agreement of double-labeled runs.
