/* Generated from schemas/experiment.schema.json by ts/scripts/generate.mjs. Do not edit. */

export type AgentNetwork = "none" | "provider_only";
/**
 * What every configuration gets the same amount of (EVALUATION.md §7). Checked when the file is loaded.
 */
export type ExperimentEquivalence = "total" | "per_agent";

/**
 * Definition of one experiment, read by `weave-eval run` (experiments/<id>/*.yaml).
 */
export interface Experiment {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  description: string;
  environment: ExperimentEnvironment;
  agent: ExperimentAgent;
  /**
   * By configuration id from the environment manifest.
   */
  configurations: {
    [k: string]: ExperimentConfiguration;
  };
  /**
   * @minItems 1
   */
  grading_seeds: [number, ...number[]];
  /**
   * Must equal the environment's threshold.
   */
  success_threshold: number;
  budget: ExperimentBudget;
  /**
   * No further run starts once more than this many stored runs are invalid.
   */
  max_invalid_runs: number;
  /**
   * Configuration ids in the order they run. Append to add runs; never reorder after the first run.
   *
   * @minItems 1
   *
   * Items: Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  runs: [string, ...string[]];
  approval: SpendApproval;
}
/**
 * The run is refused if the environment on disk has other versions.
 */
export interface ExperimentEnvironment {
  /**
   * Environment directory, relative to the experiment file.
   */
  path: string;
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  version: string;
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  grader_version: string;
}
/**
 * Used for every agent of every run.
 */
export interface ExperimentAgent {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  provider: string;
  model: string;
  /**
   * Sandbox image. There is no default. It must exist locally; its id is recorded for every run.
   */
  image: string;
  /**
   * A service that the image starts before the agent's command, to be watched during the run. Null: not watched.
   */
  service_check: ServiceProbe | null;
  network: AgentNetwork;
  /**
   * Provider options. Null marks a value nobody has chosen yet: a paid run refuses to start.
   */
  options: {
    [k: string]: string | number | boolean | null;
  };
  /**
   * Prices below the provider's long-prompt step, for the price-step check. Null: not checked.
   */
  base_rates: TokenRates | null;
}
/**
 * Both commands run inside the sandbox, as the agent's user. Their output never reaches the agent.
 */
export interface ServiceProbe {
  name: string;
  /**
   * Exits 0 if the service accepts connections. It must limit its own run time to a few seconds.
   *
   * @minItems 1
   */
  command: [string, ...string[]];
  /**
   * Run once, after the first confirmed outage. Its output is stored, cut off at 4000 bytes.
   */
  evidence_command: [string, ...string[]] | null;
}
/**
 * List prices in USD per million tokens.
 */
export interface TokenRates {
  input: number;
  output: number;
  cache_write: number;
  cache_read: number;
}
export interface ExperimentConfiguration {
  per_agent: AgentLimits;
  /**
   * Scripted provider only: JSON program per agent id, relative to the experiment file.
   */
  programs?: {
    [k: string]: string;
  } | null;
}
/**
 * Limits of each agent in a configuration. Null means no limit.
 */
export interface AgentLimits {
  /**
   * Spending cap of each agent, also given to the provider's own limit. Required for a paid provider.
   */
  cost_usd: number | null;
  tool_calls: number | null;
  /**
   * The provider's own turn limit.
   */
  max_turns: number | null;
  wall_clock_s: number;
}
export interface ExperimentBudget {
  equivalence: ExperimentEquivalence;
  /**
   * Limit on everything the experiment spends. Required for a paid provider.
   */
  ceiling_usd: number | null;
  /**
   * Other experiment ids whose stored spend counts toward this ceiling.
   *
   * Items: Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  shares_ceiling_with?: string[];
}
/**
 * A person's approval to spend money. It counts only when every field is filled in.
 */
export interface SpendApproval {
  approved_ceiling_usd: number | null;
  approved_by: string | null;
  date: string | null;
}
