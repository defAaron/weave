import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { type GradeResult, type SchemaName, schemas, validationErrors } from "../src/index.js";

const examples = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../examples");
const load = (p: string): unknown => JSON.parse(readFileSync(p, "utf8"));
const list = (dir: string) =>
  readdirSync(path.join(examples, dir))
    .filter((f) => f.endsWith(".json"))
    .sort();

describe("contract examples", () => {
  it("has a valid example for every contract schema", () => {
    const names = list("valid").map((f) => f.replace(/\.json$/, ""));
    expect(names.sort()).toEqual(Object.keys(schemas).sort());
  });

  it.each(list("valid"))("accepts valid/%s", (file) => {
    const name = file.replace(/\.json$/, "") as SchemaName;
    expect(validationErrors(name, load(path.join(examples, "valid", file)))).toEqual([]);
  });

  it.each(list("invalid"))("rejects invalid/%s", (file) => {
    const name = file.split("--")[0] as SchemaName;
    expect(
      validationErrors(name, load(path.join(examples, "invalid", file))).length,
    ).toBeGreaterThan(0);
  });
});

describe("generated types", () => {
  it("type-checked GradeResult value satisfies the schema", () => {
    const hash = `sha256:${"0".repeat(64)}`;
    const result: GradeResult = {
      schema_version: "1",
      run_id: null,
      environment: { id: "example-env", version: "0.1.0", content_hash: hash },
      grader: { version: "0.1.0", hash },
      artifact_hash: hash,
      started_at: "2026-11-25T00:00:00Z",
      finished_at: "2026-11-25T00:00:01Z",
      duration_s: 1,
      checks: [],
      criteria: [{ id: "functional", weight: 1, score: 1, checks_passed: 0, checks_total: 0 }],
      composite: 1,
      hard_fail: { failed: false, reasons: [] },
      tamper_flags: [],
      success_threshold: 0.8,
      success: true,
      reward: 1,
    };
    expect(validationErrors("grade-result", result)).toEqual([]);
  });
});
