/* Generated from schemas/run-manifest.schema.json by ts/scripts/generate.mjs. Do not edit. */

/**
 * 'whole': one agent does the whole task (Baseline A). 'subtasks': one agent per subtask.
 */
export type AgentMode = "whole" | "subtasks";
export type DetectionLevel = "off" | "deterministic" | "deterministic_llm";
export type InterventionLevel = "off" | "report_only" | "corrective";
export type TerminationReason =
  "completed" | "budget_exhausted" | "timeout" | "error" | "killed" | "environment_failure";
/**
 * 'lost': it did not accept connections in the last checks before the agent ended. 'not_lost': it did in the last check, made at most 15 seconds before the end. 'unavailable': neither was observed.
 */
export type ServiceStatus = "lost" | "not_lost" | "unavailable";
/**
 * Which budget-equivalence rule this run follows (EVALUATION.md §7).
 */
export type BudgetEquivalence = "total" | "per_agent";
export type ApprovalKind = "none" | "scripted" | "human";
export type RunOutcome = "pending" | "running" | "completed" | "environment_failure" | "aborted";
export type IntegrationStatus = "not_run" | "combined" | "combination_failed";

/**
 * Immutable record of one run's configuration and outcome (written as run.json in the run directory).
 */
export interface RunManifest {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  run_id: string;
  experiment_id: string | null;
  /**
   * What the experiment file fixed for this run. Null or absent for runs outside an experiment.
   */
  experiment?: ExperimentRecord | null;
  /**
   * True if any agent was a scripted program and not a model. A synthetic run tests the pipeline and is never a result. Null or absent: the record predates this field.
   */
  synthetic?: boolean | null;
  configuration: RunConfiguration;
  environment: EnvironmentRef;
  grader: GraderRef | null;
  seeds: number[];
  /**
   * @minItems 1
   */
  agents: [AgentRecord, ...AgentRecord[]];
  container_images: ContainerImage[];
  budgets: RunBudgets;
  approval_policy: ApprovalPolicy;
  started_at: string;
  ended_at: string | null;
  outcome: RunOutcome;
  integration: Integration;
}
export interface ExperimentRecord {
  /**
   * Hash of every setting in the experiment file that affects a run. The ceiling, approval, run list, invalid-run limit, and description are left out.
   */
  definition_hash: string;
  success_threshold: number;
  /**
   * The spending approval in force when the run started.
   */
  approval: SpendApproval | null;
  /**
   * Prices below the provider's long-prompt step, for the price-step check.
   */
  base_rates: TokenRates | null;
}
/**
 * A person's approval to spend money. It counts only when every field is filled in.
 */
export interface SpendApproval {
  approved_ceiling_usd: number | null;
  approved_by: string | null;
  date: string | null;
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
export interface RunConfiguration {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  agents: AgentMode;
  toggles: CoordinationToggles;
}
/**
 * Coordination mechanisms enabled for a configuration (EVALUATION.md §7-8).
 */
export interface CoordinationToggles {
  shared_context: boolean;
  detection: DetectionLevel;
  interventions: InterventionLevel;
  integration_validation: boolean;
}
/**
 * Identifies an exact environment version by content hash.
 */
export interface EnvironmentRef {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  version: string;
  /**
   * Content hash, 'sha256:' followed by 64 lowercase hex digits.
   */
  content_hash: string;
}
/**
 * Identifies an exact grader version by content hash.
 */
export interface GraderRef {
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  version: string;
  /**
   * Content hash, 'sha256:' followed by 64 lowercase hex digits.
   */
  hash: string;
}
export interface AgentRecord {
  agent_id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  role: string;
  provider: string;
  model: string;
  harness_version: string;
  /**
   * Provider options as they were put on the agent's command line, reported by the adapter. A null value means the adapter supports the option but it was not set, so the provider's default applied. Empty when the adapter reports no settings or the record predates this field.
   */
  provider_settings?: {
    [k: string]: string | number | boolean | null;
  } | null;
  budget: Budget;
  termination_reason: TerminationReason | null;
  /**
   * Which limit or provider error ended the agent. 'agent:<dimension>' and 'total:<dimension>' are harness budgets; 'provider:max_budget_usd', 'provider:max_turns', and other 'provider:' values are stops the provider made itself. Null if there is nothing to add to termination_reason.
   */
  termination_detail?: string | null;
  /**
   * Null or absent if the run was not set up to watch a service.
   */
  service_check?: ServiceCheck | null;
}
/**
 * Resource limits. An omitted or null field means no limit on that dimension.
 */
export interface Budget {
  /**
   * Input plus output tokens.
   */
  tokens?: number | null;
  cost_usd?: number | null;
  wall_clock_s?: number | null;
  tool_calls?: number | null;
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
export interface ContainerImage {
  name: string;
  digest: string;
}
export interface RunBudgets {
  per_agent: Budget;
  total: Budget;
  equivalence: BudgetEquivalence;
}
export interface ApprovalPolicy {
  kind: ApprovalKind;
  description: string;
  params: {
    [k: string]: unknown;
  };
}
export interface Integration {
  /**
   * Recorded procedure used to combine per-agent revisions.
   */
  procedure: string;
  status: IntegrationStatus;
  revision: string | null;
  /**
   * Why the combination failed or did not run. Null when it succeeded.
   */
  reason?: string | null;
}
