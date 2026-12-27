> **SYNTHETIC: scripted runs. A pipeline test, not a result.**

# Experiment report: exp-c

- Experiments: exp-c
- Generated at: 2026-12-21T12:00:00+00:00
- Runs read (4): exp-c-1, exp-c-2, exp-c-3, exp-c-4
- Bootstrap: 500 resamples, seed 11, confidence 0.95, percentile method

Every number comes from the metrics file and is only rounded: rates as percentages and rate differences as percentage points (pp) to one decimal, rewards, scores and kappa to three decimals, token ratios to three decimals, USD to four decimals, tokens to whole numbers with thousands separators, seconds and tool calls to one decimal. An estimate reads value [CI low, CI high] (n=runs, missing=runs without the value); no brackets means no interval. Counts of runs read and of labels are counted from the inputs.

Intervals: success and environment-failure rates use the Wilson score interval, and differences in success rate use Newcombe's score interval (paired by seed where marked), so a sample of all successes or all failures still gets an interval of nonzero width. Every other interval is a percentile bootstrap. interval unreliable: under five runs: a bootstrap interval from fewer than five runs (in the smaller sample, for a difference or ratio), too few for the bootstrap to be trusted.

## Runs

| Configuration | Total | Valid | Invalid | Ungraded | Environment failure rate | Combination failed | Out of area | Lost database |
|---|---|---|---|---|---|---|---|---|
| coordinated | 4 | 3 | 1 | 0 | 0.0% [0.0%, 49.0%] (n=4) | 0 | 0 | 0 |

Invalid reasons (runs):

- coordinated: aborted: 1

Out-of-area runs are valid runs with edits outside an agent's area. Their diagnostic grades are excluded from every number in this report.

## Task success

| Configuration | Success rate | Mean reward | Reward sd | Hard-fail runs |
|---|---|---|---|---|
| coordinated | 100.0% [43.9%, 100.0%] (n=3) | 1.000 [1.000, 1.000] (n=3; interval unreliable: under five runs) | 0.000 | 0 |

Mean score per criterion over graded valid runs:

| Configuration | functional |
|---|---|
| coordinated | 1.000 [1.000, 1.000] (n=3; interval unreliable: under five runs) |

## Comparisons

No comparisons: fewer than two configurations.

## Cost and tokens

Cost is the main comparison; tokens explain it. Cost is the CLI's reported list price, not an invoice.

| Configuration | Capped runs | Cost per run (USD) | Agent time per run (s) | Total cost, all runs (USD) | Cost per successful run (USD) | Cost of valid runs (USD) | Successful runs |
|---|---|---|---|---|---|---|---|
| coordinated | 0 | 1.0000 [1.0000, 1.0000] (n=3; interval unreliable: under five runs) | 1.0 [1.0, 1.0] (n=3; interval unreliable: under five runs) | 4.0000 | 1.0000 | 3.0000 | 3 |

Total cost includes invalid runs. Cost per successful run is the cost of all valid runs, failures included, divided by successful runs.

Agent time is the wall clock of a run's longest agent session. Combining and grading the work are left out.

Mean tokens per run, one column per type. The four types are never added together: cache reads are cheap and would dominate a combined count.

| Configuration | Input | Output | Cache write | Cache read |
|---|---|---|---|---|
| coordinated | 1 [1, 1] (n=3; interval unreliable: under five runs) | 1 [1, 1] (n=3; interval unreliable: under five runs) | 1 [1, 1] (n=3; interval unreliable: under five runs) | 1 [1, 1] (n=3; interval unreliable: under five runs) |

No token ratios: no reference configuration.

Tool calls, mean per run:

| Configuration | Tool calls |
|---|---|
| coordinated | 1.0 [1.0, 1.0] (n=3; interval unreliable: under five runs) |

Per run: not in this metrics file. Compute the metrics again to add it.

## Coordination

| Configuration | Runs labeled | Reports | True conflicts | Precision | Recall | Detection latency (s) | Kappa | Overhead |
|---|---|---|---|---|---|---|---|---|
| coordinated | 2 | 5 | 4 | 80.0% [66.7%, 100.0%] (n=2; interval unreliable: under five runs) | 75.0% [50.0%, 100.0%] (n=2; interval unreliable: under five runs) | 75.0 [30.0, 120.0] (n=2, missing=1; interval unreliable: under five runs) | 0.400 [0.400, 0.400] (n=6; interval unreliable: under five runs) | not recorded (Stage 8) |

Precision: reports matching a true conflict / all reports. Recall: true conflicts matched by a report / all true conflicts. Kappa: agreement of double-labeled runs.

## Failure labels

Counts of failure labels by category, from the label files given. Confirmed and plausible labels are counted separately and never merged. Each label of each label file counts once.

### coordinated

Label files: 3. Labelers: alice, bob.

| Category | Primary, confirmed | Primary, plausible | Contributing, confirmed | Contributing, plausible | Origin: human | Origin: LLM proposed, human confirmed |
|---|---|---|---|---|---|---|
| integration_failure | 1 | 1 | 1 | 0 | 3 | 0 |
| coordination_failure | 1 | 0 | 0 | 0 | 0 | 1 |
| insufficient_verification | 0 | 0 | 0 | 1 | 0 | 1 |

| Run | Labeler | Category | Role | Status | Confirmed by | Origin | Evidence |
|---|---|---|---|---|---|---|---|
| exp-c-1 | alice | integration_failure | primary | confirmed | trace | human | &lt;script&gt;alert('x')&lt;/script&gt; amounts in cents vs dollars |
| exp-c-1 | alice | insufficient_verification | contributing | plausible | — | llm_proposed_human_confirmed | never ran the e2e suite \| see [link\](javascript:alert(1)) |
| exp-c-1 | bob | integration_failure | primary | plausible | — | human | same mismatch, not traced |
| exp-c-2 | alice | coordination_failure | primary | confirmed | counterfactual | llm_proposed_human_confirmed | both agents changed the schema &amp; the API |
| exp-c-2 | alice | integration_failure | contributing | confirmed | trace | human | &lt;img src=x onerror=alert(1)&gt; |
