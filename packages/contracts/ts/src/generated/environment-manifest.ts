/* Generated from schemas/environment-manifest.schema.json by ts/scripts/generate.mjs. Do not edit. */

/**
 * 'whole': one agent does the whole task (Baseline A). 'subtasks': one agent per subtask.
 */
export type AgentMode = "whole" | "subtasks";
export type DetectionLevel = "off" | "deterministic" | "deterministic_llm";
export type InterventionLevel = "off" | "report_only" | "corrective";

/**
 * Versioned, reproducible engineering environment (EVALUATION.md §2). Stored as environments/<id>/manifest.yaml.
 */
export interface EnvironmentManifest {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  version: string;
  description: string;
  /**
   * Frozen environments may be used in experiments; content_hash must then be set and match.
   */
  frozen: boolean;
  /**
   * Content hash, 'sha256:' followed by 64 lowercase hex digits.
   */
  content_hash: string | null;
  changelog: ChangelogEntry[];
  repo: RepoSpec;
  tasks: Tasks;
  /**
   * @minItems 1
   */
  configurations: [Configuration, ...Configuration[]];
  tools: Tools;
  runtime: Runtime;
  budgets: Budgets;
  visible_tests: VisibleTests;
  /**
   * Paths (relative to the environment root) that only the grader may read. Never mounted into agent sandboxes or loaded by the coordination engine.
   *
   * @minItems 1
   *
   * Items: POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  grader_only_paths: [string, ...string[]];
  grading: Grading;
  reset: Reset;
}
export interface ChangelogEntry {
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  version: string;
  date: string;
  summary: string;
}
export interface RepoSpec {
  /**
   * POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  path: string;
  /**
   * Pinned commit of the materialized initial repository.
   */
  commit: string | null;
  /**
   * Dependency lockfiles, relative to the repo path.
   *
   * Items: POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  lockfiles: string[];
}
export interface Tasks {
  whole: WholeTask;
  /**
   * @minItems 1
   */
  subtasks: [Subtask, ...Subtask[]];
  /**
   * POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  shared_contracts: string;
}
/**
 * The whole task, assigned to a single agent (Baseline A).
 */
export interface WholeTask {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  title: string;
  /**
   * Instruction file per configuration id (path relative to the environment root).
   */
  instructions: {
    /**
     * POSIX path relative to the owning directory; no '..' segments, not absolute.
     */
    [k: string]: string;
  };
}
export interface Subtask {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  role: string;
  title: string;
  /**
   * Glob patterns (relative to the repo) owned by this role.
   *
   * @minItems 1
   */
  owns: [string, ...string[]];
  /**
   * Ids of subtasks this one depends on.
   *
   * Items: Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  depends_on: string[];
  /**
   * Instruction file per configuration id (path relative to the environment root).
   */
  instructions: {
    /**
     * POSIX path relative to the owning directory; no '..' segments, not absolute.
     */
    [k: string]: string;
  };
}
export interface Configuration {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  description: string;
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
export interface Tools {
  /**
   * Tool names the agent may use.
   */
  allowed: string[];
  shell: boolean;
  package_install: "deny" | "lockfile_only" | "allow";
  /**
   * Egress policy for agent sandboxes.
   */
  network: "none" | "provider_only";
  /**
   * Globs (relative to the repo) agents must not modify; diffs touching them are flagged.
   */
  protected_paths: string[];
}
export interface Runtime {
  /**
   * POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  compose: string;
  services: RuntimeService[];
  default_seeds: number[];
}
export interface RuntimeService {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  name: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  owner_role: string | null;
  environment_owned: boolean;
}
export interface Budgets {
  per_agent: Budget;
  total: Budget;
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
export interface VisibleTests {
  command: string;
  paths: string[];
}
export interface Grading {
  /**
   * Semantic version (MAJOR.MINOR.PATCH, optional pre-release).
   */
  grader_version: string;
  /**
   * POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  entrypoint: string;
  /**
   * @minItems 1
   */
  criteria: [Criterion, ...Criterion[]];
  hard_fail_rules: HardFailRule[];
  success_threshold: number;
  /**
   * @minItems 1
   */
  seeds: [number, ...number[]];
  /**
   * POSIX path relative to the owning directory; no '..' segments, not absolute.
   */
  traceability: string;
}
export interface Criterion {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  weight: number;
  description: string;
}
export interface HardFailRule {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  description: string;
}
export interface Reset {
  /**
   * @minItems 1
   */
  steps: [string, ...string[]];
  smoke_test: string;
}
