// Public entry point for @weave/contracts: generated types plus a JSON Schema validator.
import { Ajv, type ValidateFunction } from "ajv";
import addFormatsModule from "ajv-formats";

import common from "../../schemas/common.schema.json" with { type: "json" };
import conflictReport from "../../schemas/conflict-report.schema.json" with { type: "json" };
import environmentManifest from "../../schemas/environment-manifest.schema.json" with { type: "json" };
import experiment from "../../schemas/experiment.schema.json" with { type: "json" };
import experimentMetrics from "../../schemas/experiment-metrics.schema.json" with { type: "json" };
import gradeResult from "../../schemas/grade-result.schema.json" with { type: "json" };
import graderOutput from "../../schemas/grader-output.schema.json" with { type: "json" };
import runLabels from "../../schemas/run-labels.schema.json" with { type: "json" };
import runManifest from "../../schemas/run-manifest.schema.json" with { type: "json" };
import runSummary from "../../schemas/run-summary.schema.json" with { type: "json" };
import symbolIndex from "../../schemas/symbol-index.schema.json" with { type: "json" };
import traceEvent from "../../schemas/trace-event.schema.json" with { type: "json" };
import traceability from "../../schemas/traceability.schema.json" with { type: "json" };

export type { ConflictReport } from "./generated/conflict-report.js";
export type { EnvironmentManifest } from "./generated/environment-manifest.js";
export type { Experiment } from "./generated/experiment.js";
export type { ExperimentMetrics } from "./generated/experiment-metrics.js";
export type { GradeResult } from "./generated/grade-result.js";
export type { GraderOutput } from "./generated/grader-output.js";
export type { RunLabels } from "./generated/run-labels.js";
export type { RunManifest } from "./generated/run-manifest.js";
export type { RunSummary } from "./generated/run-summary.js";
export type { SymbolIndex } from "./generated/symbol-index.js";
export type { TraceEvent } from "./generated/trace-event.js";
export type { Traceability } from "./generated/traceability.js";

export const schemas = {
  "environment-manifest": environmentManifest,
  "trace-event": traceEvent,
  "conflict-report": conflictReport,
  "grade-result": gradeResult,
  "run-manifest": runManifest,
  "grader-output": graderOutput,
  traceability,
  experiment,
  "run-summary": runSummary,
  "experiment-metrics": experimentMetrics,
  "run-labels": runLabels,
  "symbol-index": symbolIndex,
} as const;

export type SchemaName = keyof typeof schemas;

// ajv-formats ships CommonJS with `exports.default`; under NodeNext the callable is `.default`.
const addFormats = addFormatsModule.default;

const ajv = new Ajv({ allErrors: true, strict: true });
addFormats(ajv);
ajv.addSchema(common);
const compiled = new Map<SchemaName, ValidateFunction>();

function getValidator(name: SchemaName): ValidateFunction {
  let fn = compiled.get(name);
  if (!fn) {
    fn = ajv.compile(schemas[name]);
    compiled.set(name, fn);
  }
  return fn;
}

/** Validation errors for `data` against schema `name`; an empty array means valid. */
export function validationErrors(name: SchemaName, data: unknown): string[] {
  const fn = getValidator(name);
  if (fn(data)) return [];
  return (fn.errors ?? []).map((e) => `${e.instancePath || "<root>"}: ${e.message ?? "invalid"}`);
}
