/* Generated from schemas/grade-result.schema.json by ts/scripts/generate.mjs. Do not edit. */

export type CheckOutcome = "pass" | "fail" | "error" | "skipped";
export type TamperKind = "modified" | "added" | "deleted" | "read_attempt";

/**
 * Output of the hidden grader for one artifact (EVALUATION.md §4). RL-compatible: 'reward' is a scalar in [0, 1].
 */
export interface GradeResult {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  run_id: string | null;
  environment: EnvironmentRef;
  grader: GraderRef;
  /**
   * Content hash, 'sha256:' followed by 64 lowercase hex digits.
   */
  artifact_hash: string;
  started_at: string;
  finished_at: string;
  duration_s: number;
  checks: CheckResult[];
  /**
   * @minItems 1
   */
  criteria: [CriterionScore, ...CriterionScore[]];
  /**
   * Weighted sum of criterion scores, before hard-fail.
   */
  composite: number;
  hard_fail: HardFail;
  tamper_flags: TamperFlag[];
  success_threshold: number;
  /**
   * No hard failure and composite >= success_threshold.
   */
  success: boolean;
  /**
   * composite, or 0 on hard failure.
   */
  reward: number;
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
export interface CheckResult {
  id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  criterion: string;
  /**
   * Requirements this check traces to.
   *
   * @minItems 1
   */
  requirement_ids: [string, ...string[]];
  outcome: CheckOutcome;
  seeds: number[];
  duration_s: number;
  message: string | null;
}
export interface CriterionScore {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  id: string;
  weight: number;
  score: number;
  checks_passed: number;
  checks_total: number;
}
export interface HardFail {
  failed: boolean;
  reasons: HardFailReason[];
}
export interface HardFailReason {
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  rule: string;
  detail: string;
}
export interface TamperFlag {
  path: string;
  kind: TamperKind;
  detail: string | null;
}
