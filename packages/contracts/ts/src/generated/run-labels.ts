/* Generated from schemas/run-labels.schema.json by ts/scripts/generate.mjs. Do not edit. */

export type FailureCategory =
  | "incorrect_task_interpretation"
  | "incomplete_implementation"
  | "context_management_failure"
  | "tool_usage_failure"
  | "architectural_inconsistency"
  | "integration_failure"
  | "coordination_failure"
  | "regression"
  | "insufficient_verification"
  | "environment_failure"
  | "grader_failure"
  | "resource_exhaustion";

/**
 * One labeler's failure labels and true-conflict ground truth for one run. Stored as labels/<labeler>.json in the run directory; never overwritten.
 */
export interface RunLabels {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  run_id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  labeler: string;
  labeled_at: string;
  /**
   * Whether any conflict report existed in the run directory when labeling started. Conflict labels count as ground truth only when false or when detector_output_seen is false.
   */
  detector_output_present: boolean;
  /**
   * The labeler's statement that they did not look at detector output. Must be false for the labels to be ground truth.
   */
  detector_output_seen: boolean;
  /**
   * At most one primary.
   */
  failure_labels: FailureLabel[];
  /**
   * Null: conflicts were not labeled. Empty: labeled, none found.
   */
  true_conflicts: TrueConflict[] | null;
  notes: string | null;
}
export interface FailureLabel {
  category: FailureCategory;
  role: "primary" | "contributing";
  status: "confirmed" | "plausible";
  /**
   * Required when status is confirmed.
   */
  confirmed_by: "trace" | "counterfactual" | null;
  earliest_event: EventRef;
  /**
   * Hidden check ids this label explains.
   */
  failed_checks: string[];
  evidence: string;
  origin: "human" | "llm_proposed_human_confirmed";
}
/**
 * Earliest trace event or snapshot where the failure becomes observable.
 */
export interface EventRef {
  kind: "trace_event" | "snapshot" | "none";
  agent_id: string | null;
  /**
   * Trace event seq, for kind trace_event.
   */
  seq: number | null;
  /**
   * Snapshot id or commit, for kind snapshot.
   */
  snapshot: string | null;
}
export interface TrueConflict {
  id: string;
  /**
   * Changes by at least two different agents.
   *
   * @minItems 2
   */
  changes: [LabeledChange, LabeledChange, ...LabeledChange[]];
  basis: "hidden_check_failure" | "invariant_violation" | "incompatible_assumption";
  failed_checks: string[];
  evidence: string;
  /**
   * Time of the first snapshot containing both sides. Used for detection latency.
   */
  both_sides_visible_at: string | null;
}
export interface LabeledChange {
  agent_id: string;
  path: string;
  symbol: string | null;
}
