import { spawnSync } from "node:child_process";
import { existsSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { parseArgs } from "../src/args.js";
import { extract, serialize } from "../src/extract.js";
import { SHAPES, writeTree } from "./helpers.js";

// The package's test script builds dist/ first; the CLI is tested as shipped.
const CLI = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../dist/cli.js");

const run = (args: string[]) => spawnSync(process.execPath, [CLI, ...args], { encoding: "utf8" });

let root: string;
beforeAll(() => {
  root = writeTree(SHAPES);
});
afterAll(() => rmSync(root, { recursive: true, force: true }));

describe("cli", () => {
  it("is built", () => {
    expect(existsSync(CLI)).toBe(true);
  });

  it("parses --files lists", () => {
    expect(parseArgs(["--root", "r", "--files", "a.ts", "b.ts", "--revision", "x"])).toEqual({
      root: "r",
      files: ["a.ts", "b.ts"],
      revision: "x",
    });
    expect(parseArgs(["--root", "r"])).toEqual({
      root: "r",
      files: undefined,
      revision: undefined,
    });
  });

  it("writes the same index as the library", () => {
    const r = run(["--root", root, "--revision", "rev1"]);
    expect(r.status).toBe(0);
    expect(r.stderr).toBe("");
    expect(r.stdout).toBe(serialize(extract({ root, revision: "rev1" })));
  });

  it("supports per-file mode", () => {
    const r = run(["--root", root, "--files", "pkg/src/circle.ts", "loose/script.ts"]);
    expect(r.status).toBe(0);
    const index = JSON.parse(r.stdout) as { scope: string; files: { path: string }[] };
    expect(index.scope).toBe("files");
    expect(index.files.map((f) => f.path)).toEqual(["loose/script.ts", "pkg/src/circle.ts"]);
  });

  it.each([
    ["no arguments", () => []],
    ["a missing value", () => ["--root"]],
    ["an unknown flag", () => ["--root", root, "--bogus"]],
    ["a missing root", () => ["--root", path.join(root, "does-not-exist")]],
    ["an unknown file", () => ["--root", root, "--files", "nope.ts"]],
  ])("fails with a message on stderr for %s", (_name, args: () => string[]) => {
    const r = run(args());
    expect(r.status).not.toBe(0);
    expect(r.stdout).toBe("");
    expect(r.stderr).toMatch(/^weave-extractor: /);
  });
});
