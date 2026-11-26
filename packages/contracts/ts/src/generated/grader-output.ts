/* Generated from schemas/grader-output.schema.json by ts/scripts/generate.mjs. Do not edit. */

export type CheckOutcome = "pass" | "fail" | "error" | "skipped";
export type TamperKind = "modified" | "added" | "deleted" | "read_attempt";

/**
 * Raw output of an environment's hidden grader, before weave-eval aggregates it into a GradeResult.
 */
export interface GraderOutput {
  schema_version: "1";
  checks: CheckResult[];
  hard_fail_reasons: HardFailReason[];
  /**
   * Tampering the grader itself detected (weave-eval adds protected-path diffs).
   */
  tamper_flags: TamperFlag[];
  /**
   * Free-form diagnostics; never used for scoring.
   */
  notes: string[];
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
