# Fixture report (hand-made inputs, not a result)

- Experiments: fixture-unavailable
- Generated at: 2026-12-21T12:00:00+00:00
- Runs read (8): exp-m-a1, exp-m-a2, exp-m-a3, exp-m-a4, exp-m-b1, exp-m-b2, exp-m-b3, exp-m-b4
- Bootstrap: 500 resamples, seed 11, confidence 0.95, percentile method

Every number comes from the metrics file and is only rounded: rates as percentages and rate differences as percentage points (pp) to one decimal, rewards, scores and kappa to three decimals, token ratios to three decimals, USD to four decimals, tokens to whole numbers with thousands separators, seconds and tool calls to one decimal. An estimate reads value [CI low, CI high] (n=runs, missing=runs without the value); no brackets means no interval. Counts of runs read and of labels are counted from the inputs.

Intervals: success and environment-failure rates use the Wilson score interval, and differences in success rate use Newcombe's score interval (paired by seed where marked), so a sample of all successes or all failures still gets an interval of nonzero width. Every other interval is a percentile bootstrap. interval unreliable: under five runs: a bootstrap interval from fewer than five runs (in the smaller sample, for a difference or ratio), too few for the bootstrap to be trusted.

## Runs

| Configuration | Total | Valid | Invalid | Ungraded | Environment failure rate | Combination failed | Out of area | Lost database |
|---|---|---|---|---|---|---|---|---|
| baseline-a | 4 | 3 | 1 | 0 | 25.0% [4.6%, 69.9%] (n=4) | 0 | 0 | 0 |
| baseline-b | 4 | 4 | 0 | 1 | 0.0% [0.0%, 49.0%] (n=4) | 1 | 1 | 1 |

Invalid reasons (runs):

- baseline-a: environment_failure: 1
- baseline-b: none

Out-of-area runs are valid runs with edits outside an agent's area. Their diagnostic grades are excluded from every number in this report.

## Task success

| Configuration | Success rate | Mean reward | Reward sd | Hard-fail runs |
|---|---|---|---|---|
| baseline-a | 0.0% [0.0%, 56.1%] (n=3) | 0.333 [0.000, 0.500] (n=3; interval unreliable: under five runs) | 0.289 | 1 |
| baseline-b | 0.0% [0.0%, 56.1%] (n=3) | 0.333 [0.000, 0.500] (n=3; interval unreliable: under five runs) | 0.289 | 0 |

Mean score per criterion over graded valid runs:

| Configuration | functional | integration |
|---|---|---|
| baseline-a | 0.800 [0.600, 1.000] (n=3; interval unreliable: under five runs) | 0.733 [0.600, 0.800] (n=3; interval unreliable: under five runs) |
| baseline-b | 0.750 [0.500, 1.000] (n=2; interval unreliable: under five runs) | 0.750 [0.500, 1.000] (n=2; interval unreliable: under five runs) |

## Comparisons

| A | B | Metric | Difference (B - A) | Paired by seed | Capped runs (A / B) |
|---|---|---|---|---|---|
| baseline-a | baseline-b | Success rate | 0.0 pp [-56.1 pp, 56.1 pp] (n=3) | yes | — |
| baseline-a | baseline-b | Mean reward | 0.000 [0.000, 0.000] (n=3; interval unreliable: under five runs) | yes | — |
| baseline-a | baseline-b | Cost per run (USD) | 1.5000 [-1.0000, 4.0000] (n=4, missing=3; interval unreliable: under five runs) | no | 1 / 0 |

n counts pairs when paired by seed, otherwise the runs of both configurations. Success-rate differences are in percentage points.

## Cost and tokens

Cost is the main comparison; tokens explain it. Cost is the CLI's reported list price, not an invoice.

| Configuration | Capped runs | Cost per run (USD) | Agent time per run (s) | Total cost, all runs (USD) | Cost per successful run (USD) | Cost of valid runs (USD) | Successful runs |
|---|---|---|---|---|---|---|---|
| baseline-a | 1 | 1.5000 [1.0000, 2.0000] (n=2, missing=1; interval unreliable: under five runs) | 200.0 [100.0, 300.0] (n=3; interval unreliable: under five runs) | unavailable: a run's cost is missing | unavailable: undefined: no successful run | unavailable | 0 |
| baseline-b | 0 | 3.0000 [1.0000, 5.0000] (n=2, missing=2; interval unreliable: under five runs) | unavailable: unavailable for all 4 runs (n=0, missing=4) | unavailable: a run's cost is missing | unavailable: undefined: no successful run | unavailable | 0 |

Total cost includes invalid runs. Cost per successful run is the cost of all valid runs, failures included, divided by successful runs.

Agent time is the wall clock of a run's longest agent session. Combining and grading the work are left out.

Caution: capped runs stopped on their budget, so their cost understates what finishing would have cost. Do not treat their cost as the cost of the task.

Mean tokens per run, one column per type. The four types are never added together: cache reads are cheap and would dominate a combined count.

| Configuration | Input | Output | Cache write | Cache read |
|---|---|---|---|---|
| baseline-a | 150 [100, 200] (n=2, missing=1; interval unreliable: under five runs) | 15 [10, 20] (n=2, missing=1; interval unreliable: under five runs) | 30 [20, 40] (n=2, missing=1; interval unreliable: under five runs) | 300 [200, 400] (n=2, missing=1; interval unreliable: under five runs) |
| baseline-b | 333 [100, 500] (n=3, missing=1; interval unreliable: under five runs) | 33 [10, 50] (n=3, missing=1; interval unreliable: under five runs) | 67 [20, 100] (n=3, missing=1; interval unreliable: under five runs) | unavailable: unavailable for all 4 runs (n=0, missing=4) |

Token ratio: mean tokens of the configuration / mean tokens of the reference, per type.

| Configuration | Reference | Input | Output | Cache write | Cache read |
|---|---|---|---|---|---|
| baseline-b | baseline-a | 2.222 [0.667, 4.667] (n=3, missing=1; interval unreliable: under five runs) | 2.222 [0.667, 4.667] (n=3, missing=1; interval unreliable: under five runs) | 2.222 [0.667, 4.667] (n=3, missing=1; interval unreliable: under five runs) | unavailable: numerator tokens unavailable (n=0, missing=4) |

Tool calls, mean per run:

| Configuration | Tool calls |
|---|---|
| baseline-a | 20.0 [10.0, 30.0] (n=3; interval unreliable: under five runs) |
| baseline-b | 5.0 [5.0, 5.0] (n=4; interval unreliable: under five runs) |

Each run, invalid runs included:

| Run | Configuration | Valid | Success | Capped | Cost (USD) | Agent time (s) | Input | Output | Cache write | Cache read |
|---|---|---|---|---|---|---|---|---|---|---|
| exp-m-a1 | baseline-a | yes | yes | no | 1.0000 | 100.0 | 100 | 10 | 20 | 200 |
| exp-m-a2 | baseline-a | yes | no | yes | 2.0000 | 200.0 | 200 | 20 | 40 | 400 |
| exp-m-a3 | baseline-a | yes | yes | no | 3.0000 | 300.0 | unavailable | 30 | 60 | 600 |
| exp-m-a4 | baseline-a | no | — | no | 0.5000 | 10.0 | 50 | 5 | 10 | 100 |
| exp-m-b1 | baseline-b | yes | yes | no | 4.0000 | unavailable | 300 | 30 | 60 | unavailable |
| exp-m-b2 | baseline-b | yes | no | no | 5.0000 | unavailable | 400 | 40 | 80 | unavailable |
| exp-m-b3 | baseline-b | yes | no | no | unavailable | unavailable | 500 | 50 | 100 | unavailable |
| exp-m-b4 | baseline-b | yes | — | no | 1.0000 | unavailable | 100 | 10 | 20 | unavailable |

## Coordination

No configuration has a coordination engine; nothing to report.
