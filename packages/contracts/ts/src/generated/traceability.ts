/* Generated from schemas/traceability.schema.json by ts/scripts/generate.mjs. Do not edit. */

/**
 * Maps every hidden check to the requirements it verifies (EVALUATION.md §2, ambiguity control). Stored as hidden/traceability.yaml.
 */
export interface Traceability {
  schema_version: "1";
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  environment: string;
  /**
   * @minItems 1
   */
  checks: [TracedCheck, ...TracedCheck[]];
}
export interface TracedCheck {
  /**
   * Stable check id, conventionally '<criterion>.<name>'.
   */
  id: string;
  /**
   * Lowercase identifier: letters, digits, '.', '_', '-'.
   */
  criterion: string;
  /**
   * Requirement ids from the environment's shared contracts.
   *
   * @minItems 1
   */
  requirement_ids: [string, ...string[]];
  description: string;
}
