/* Generated from schemas/run-summary.schema.json by ts/scripts/generate.mjs. Do not edit. */

/**
 * 'ungraded' is neither success nor failure: grading has not finished and can be retried.
 */
export type SummaryOutcome = "graded" | "ungraded" | "combination_failed" | "invalid";
export type CombinationStatus = "not_run" | "combined" | "combination_failed";
export type TerminationReason =
  "completed" | "budget_exhausted" | "timeout" | "error" | "killed" | "environment_failure";
/**
 * 'lost': it did not accept connections in the last checks before the agent ended. 'not_lost': it did in the last check, made at most 15 seconds before the end. 'unavailable': neither was observed.
 */
export type ServiceStatus = "lost" | "not_lost" | "unavailable";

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
  /**
   * Why the last grading attempt gave no grade, such as a broken grading setup. It is never a score. Null once graded, or if grading was not tried.
   */
  grading_error: string | null;
  /**
   * Edits outside the agent's owned paths. Any of them fails the combination. Null if the work was not compared with the owned paths.
   */
  out_of_area_edits: OutOfAreaEdit[] | null;
  diagnostic_grade: DiagnosticGrade | null;
  combination: CombinationSummary;
  /**
   * Some agent stopped on a budget (cost, turns, tool calls, or tokens). Show this next to every cost. Timeouts are not included.
   */
  capped: boolean;
  agents: AgentSummary[];
  totals: UsageTotals;
}
export interface OutOfAreaEdit {
  agent_id: string;
  path: string;
  change: string;
}
/**
 * Grade of the work without its out-of-area edits, when those were the only reason the combination failed. Never a result: the run stays unsuccessful, and these numbers are left out of every comparison.
 */
export interface DiagnosticGrade {
  composite: number;
  criteria: {
    [k: string]: number;
  };
  hard_fails: string[];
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
  /**
   * Null if the run was not set up to watch a service.
   */
  service_check: ServiceCheck | null;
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
 * Whether a service that the sandbox image starts for the agent, such as its database, was still accepting connections. It records what was observed, not who or what stopped the service. It never changes the termination reason or the validity of a run.
 */
export interface ServiceCheck {
  /**
   * The service, for example 'database'.
   */
  name: string;
  status: ServiceStatus;
  /**
   * Times it was seen to stop accepting connections, including the one behind 'lost'. More than zero with 'not_lost': it was down for a while and came back. A lower bound: an outage between two checks goes unseen.
   */
  outages: number;
  /**
   * Checks that gave an answer.
   */
  checks: number;
  /**
   * Seconds from the last answer to the end of the agent. Null if there was none.
   */
  last_check_age_s: number | null;
  /**
   * Output of the evidence command, run in the sandbox right after the first outage was confirmed. It does not prove a cause. The agent can change what it reads. Null if there was no outage or nothing could be collected.
   */
  evidence: string | null;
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
