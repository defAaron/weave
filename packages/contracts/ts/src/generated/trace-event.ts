/* Generated from schemas/trace-event.schema.json by ts/scripts/generate.mjs. Do not edit. */

export type TraceEventKind =
  | "instruction"
  | "message"
  | "tool_call"
  | "tool_result"
  | "command"
  | "file_change"
  | "snapshot"
  | "error"
  | "retry"
  | "usage"
  | "intervention"
  | "termination";
/**
 * provider_native: emitted by the provider; derived: computed by Weave from provider data; harness: produced by the harness itself.
 */
export type TraceEventSource = "provider_native" | "derived" | "harness";

/**
 * One normalized, observable event from an agent run (one JSON object per line in traces.jsonl).
 */
export interface TraceEvent {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  run_id: string;
  /**
   * Agent id, or 'harness' for harness-level events.
   */
  agent_id: string;
  /**
   * Monotonic per (run_id, agent_id).
   */
  seq: number;
  ts: string;
  kind: TraceEventKind;
  source: TraceEventSource;
  payload: {
    [k: string]: unknown;
  };
  /**
   * Payload fields the provider does not expose for this event. Never filled with estimates.
   */
  unavailable: string[];
}
