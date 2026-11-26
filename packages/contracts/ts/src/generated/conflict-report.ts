/* Generated from schemas/conflict-report.schema.json by ts/scripts/generate.mjs. Do not edit. */

export type ConflictType =
  | "type_incompatibility"
  | "interface_mismatch"
  | "schema_mismatch"
  | "architectural_divergence"
  | "duplicate_implementation"
  | "constraint_violation"
  | "behavioral_conflict";
export type ConflictOrigin = "deterministic" | "llm";
export type ConflictStatus = "open" | "stale" | "approved" | "dismissed";

/**
 * Evidence-backed semantic conflict report from the coordination engine, tied to the revisions it was computed against.
 */
export interface ConflictReport {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  id: string;
  run_id: string | null;
  created_at: string;
  /**
   * @minItems 1
   */
  revisions: [Revision, ...Revision[]];
  conflict_type: ConflictType;
  origin: ConflictOrigin;
  confidence: number;
  summary: string;
  /**
   * @minItems 1
   */
  evidence: [Evidence, ...Evidence[]];
  proposed_instructions: ProposedInstruction[];
  status: ConflictStatus;
  llm_usage: LlmUsage | null;
}
export interface Revision {
  agent_id: string;
  worktree: string;
  commit: string;
}
export interface Evidence {
  agent_id: string;
  file: string;
  symbol?: string | null;
  line_start?: number | null;
  line_end?: number | null;
  excerpt?: string | null;
}
export interface ProposedInstruction {
  agent_id: string;
  text: string;
}
export interface LlmUsage {
  model: string;
  input_tokens: number | null;
  output_tokens: number | null;
}
