/* Generated from schemas/run-summary.schema.json by ts/scripts/generate.mjs. Do not edit. */

/**
 * 'ungraded' is neither success nor failure: grading has not finished and can be retried.
 */
export type SummaryOutcome = "graded" | "ungraded" | "combination_failed" | "invalid";
export type CombinationStatus = "not_run" | "combined" | "combination_failed";
export type TerminationReason =
  "completed" | "budget_exhausted" | "timeout" | "error" | "killed" | "environment_failure";

/**
 * One run, derived only from its stored files. Aggregation across runs is a separate step.
 */
export interface RunSummary {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  run_id: string;
  experiment_id: string | null;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  configuration: string;
  /**
   * True: scripted agents, a pipeline test and never a result. Null: unknown.
   */
  synthetic: boolean | null;
  /**
   * False for environment failures and for aborted, killed, or crashed runs. Invalid runs are left out of success rates, not out of spend.
   */
  valid: boolean;
  invalid_reason: string | null;
  outcome: SummaryOutcome;
  /**
   * No hard failure and composite at or above the experiment's threshold. False when the combination failed. Null when ungraded or invalid.
   */
  success: boolean | null;
  success_threshold: number | null;
  /**
   * Before hard failures.
   */
  composite: number | null;
  /**
   * Composite, or 0 on a hard failure.
   */
  reward: number | null;
  /**
   * Score per criterion.
   */
  criteria: {
    [k: string]: number;
  } | null;
  /**
   * Rules broken; empty if none.
   */
  hard_fails: string[] | null;
  combination: CombinationSummary;
  /**
   * Some agent stopped on a budget (cost, turns, tool calls, or tokens). Show this next to every cost. Timeouts are not included.
   */
  capped: boolean;
  agents: AgentSummary[];
  totals: UsageTotals;
}
export interface CombinationSummary {
  status: CombinationStatus;
  reason: string | null;
}
export interface AgentSummary {
  agent_id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  role: string;
  provider: string;
  model: string;
  termination_reason: TerminationReason | null;
  termination_detail: string | null;
  capped: boolean;
  /**
   * 'not_crossed': the reported cost equals the base rates times the tokens, so no request was priced above the step. 'mismatch': it does not, which a request above the step would cause. Null: cannot be computed.
   */
  price_step: "not_crossed" | "mismatch" | null;
  tokens: TokenCounts;
  /**
   * As reported by the provider's CLI (list price, not an invoice).
   */
  cost_usd: number | null;
  tool_calls: number | null;
  compactions: number | null;
  /**
   * From the launch of the run. For a run: until its last agent ended.
   */
  wall_clock_s: number | null;
  /**
   * Names of the values above that are null because they are unknown.
   */
  unavailable: string[];
}
/**
 * Four separate counts. They are never added up: their prices differ by up to 50 times.
 */
export interface TokenCounts {
  input: number | null;
  output: number | null;
  cache_write: number | null;
  cache_read: number | null;
}
/**
 * Sums over the run's agents. A total is null if any agent's value is.
 */
export interface UsageTotals {
  tokens: TokenCounts;
  /**
   * As reported by the provider's CLI (list price, not an invoice).
   */
  cost_usd: number | null;
  tool_calls: number | null;
  compactions: number | null;
  /**
   * From the launch of the run. For a run: until its last agent ended.
   */
  wall_clock_s: number | null;
  /**
   * Names of the values above that are null because they are unknown.
   */
  unavailable: string[];
}
