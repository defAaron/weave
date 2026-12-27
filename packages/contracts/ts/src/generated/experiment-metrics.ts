/* Generated from schemas/experiment-metrics.schema.json by ts/scripts/generate.mjs. Do not edit. */

/**
 * Per-configuration metrics computed only from stored run directories. weave-eval report reads only this file.
 */
export interface ExperimentMetrics {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  /**
   * @minItems 1
   */
  experiment_ids: [string, ...string[]];
  generated_at: string;
  /**
   * True if any run is scripted. Such a file is a pipeline test and never a result.
   */
  synthetic: boolean;
  /**
   * Run ids read, in order.
   */
  runs: string[];
  /**
   * One row per run in runs, in the same order, invalid runs included. Absent in files written before this field existed.
   */
  per_run?: RunRow[];
  bootstrap: BootstrapSettings;
  configurations: {
    [k: string]: ConfigurationMetrics;
  };
  token_ratios: TokenRatio[];
  comparisons: Comparison[];
}
/**
 * What one run used, copied from its run summary. A null is a value the run did not record; nothing is estimated.
 */
export interface RunRow {
  run_id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  configuration: string;
  valid: boolean;
  /**
   * Null for an invalid or ungraded run.
   */
  success: boolean | null;
  /**
   * Show next to the cost.
   */
  capped: boolean;
  /**
   * Sum over the run's agents. Null if any agent's cost is unavailable.
   */
  cost_usd: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cache_write_tokens: number | null;
  cache_read_tokens: number | null;
  /**
   * Wall clock of the run's longest agent session. The agents of a run start together, so this is how long the agents took. Combining and grading are left out. Null if any agent's time is unavailable.
   */
  agent_wall_clock_s: number | null;
}
/**
 * Settings of every bootstrap_percentile interval. Rates and differences of rates do not use the bootstrap.
 */
export interface BootstrapSettings {
  resamples: number;
  seed: number;
  confidence: number;
  method: "percentile";
}
export interface ConfigurationMetrics {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  configuration: string;
  runs_total: number;
  runs_valid: number;
  runs_invalid: number;
  /**
   * Valid but not yet graded. Left out of success and score until graded.
   */
  runs_ungraded: number;
  invalid_reasons: {
    [k: string]: number;
  };
  environment_failure_rate: Estimate;
  success_rate: Estimate1;
  reward: Estimate2;
  reward_sd: number | null;
  /**
   * Mean per-criterion score over graded valid runs.
   */
  criteria: {
    [k: string]: Estimate3;
  };
  hard_fail_runs: number;
  combination_failed_runs: number;
  /**
   * Valid runs with edits outside an agent's area. Their diagnostic grades are not in any field of this file.
   */
  out_of_area_runs: number;
  lost_database_runs: number;
  tokens: TokenEstimates;
  cost_per_run_usd: Estimate3;
  /**
   * All runs, invalid included. Null if any run's cost is unavailable.
   */
  cost_total_usd: number | null;
  cost_per_successful_run_usd: CostPerSuccess;
  /**
   * Show next to every cost figure.
   */
  capped_runs: number;
  tool_calls: Estimate3;
  wall_clock_s: Estimate4;
  coordination: CoordinationMetrics | null;
}
/**
 * Runs ended by infrastructure faults / all runs.
 */
export interface Estimate {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
/**
 * Successful runs / valid graded-or-combination-failed runs.
 */
export interface Estimate1 {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
/**
 * Mean reward over valid runs. A failed combination counts as 0.
 */
export interface Estimate2 {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
/**
 * A value with its confidence interval. Rates and their differences use score intervals (wilson, newcombe); other values a seeded percentile bootstrap. ci_low/ci_high are null when the value is null, or for a bootstrap from fewer than 2 runs.
 */
export interface Estimate3 {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
/**
 * Mean per run, one per token type. There is deliberately no combined total.
 */
export interface TokenEstimates {
  input: Estimate3;
  output: Estimate3;
  cache_write: Estimate3;
  cache_read: Estimate3;
}
/**
 * Total cost of all valid runs, failures included, divided by successful runs. No CI. Unavailable while any valid run is ungraded, since its success is not known.
 */
export interface CostPerSuccess {
  value: number | null;
  total_cost_usd: number | null;
  successful_runs: number;
  /**
   * 'unavailable: N valid runs not graded yet', 'undefined: no successful run', or 'cost unavailable for N valid runs', checked in that order.
   */
  unavailable_reason: string | null;
}
/**
 * A value with its confidence interval. Rates and their differences use score intervals (wilson, newcombe); other values a seeded percentile bootstrap. ci_low/ci_high are null when the value is null, or for a bootstrap from fewer than 2 runs.
 */
export interface Estimate4 {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
/**
 * Null for configurations without a coordination engine.
 */
export interface CoordinationMetrics {
  /**
   * Valid runs with conflict ground-truth labels made before detector output was seen.
   */
  runs_labeled: number;
  reports: number;
  true_conflicts: number;
  precision: Estimate3;
  recall: Estimate3;
  detection_latency_s: Estimate3;
  overhead: CoordinationOverhead | null;
  kappa: Estimate5;
}
/**
 * Coordination-engine usage per run, its own line, never mixed into agent tokens.
 */
export interface CoordinationOverhead {
  tokens: TokenEstimates;
  cost_usd: Estimate3;
  wall_clock_s: Estimate3;
  /**
   * Reported against this configuration (Baseline C).
   */
  reference_configuration: string;
}
/**
 * A value with its confidence interval. Rates and their differences use score intervals (wilson, newcombe); other values a seeded percentile bootstrap. ci_low/ci_high are null when the value is null, or for a bootstrap from fewer than 2 runs.
 */
export interface Estimate5 {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
/**
 * Mean numerator tokens / mean denominator tokens, per type, with a bootstrap CI (unpaired resampling within each configuration).
 */
export interface TokenRatio {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  numerator: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  denominator: string;
  input: Estimate3;
  output: Estimate3;
  cache_write: Estimate3;
  cache_read: Estimate3;
}
/**
 * Difference b - a with its confidence interval. Paired by seed when both configurations have runs for the same seeds.
 */
export interface Comparison {
  metric: "success_rate" | "reward" | "cost_per_run_usd";
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  a: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  b: string;
  difference: Estimate6;
  paired_by_seed: boolean;
}
/**
 * A value with its confidence interval. Rates and their differences use score intervals (wilson, newcombe); other values a seeded percentile bootstrap. ci_low/ci_high are null when the value is null, or for a bootstrap from fewer than 2 runs.
 */
export interface Estimate6 {
  /**
   * Point estimate (a mean or a rate). Null when unavailable or undefined.
   */
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  /**
   * Runs (or pairs) the value is computed from.
   */
  n: number;
  /**
   * Runs in scope whose value was unavailable and therefore left out. Never estimated.
   */
  missing: number;
  /**
   * Why value is null: e.g. 'no valid runs', 'undefined: no successful run', 'provider does not report it'.
   */
  unavailable_reason: string | null;
  /**
   * How ci_low/ci_high were computed. wilson: Wilson score interval of a rate. newcombe / newcombe_paired: Newcombe's score interval of a difference of rates, unpaired or paired by seed. bootstrap_percentile: everything else. Null when there is no interval.
   */
  interval: "bootstrap_percentile" | "wilson" | "newcombe" | "newcombe_paired" | null;
  /**
   * True for a bootstrap interval from fewer than 5 runs (in the smaller sample, for a difference or ratio): too few for a percentile bootstrap to be trusted. Never true for wilson or newcombe intervals.
   */
  unreliable_interval: boolean;
}
