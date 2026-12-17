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
}
