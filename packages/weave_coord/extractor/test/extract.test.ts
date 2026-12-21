import { createHash } from "node:crypto";
import { cpSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { type SymbolIndex as ContractSymbolIndex, validationErrors } from "@weave/contracts";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { ExtractError, extract, serialize } from "../src/extract.js";
import type { CodeEdge, SymbolIndex } from "../src/types.js";
import { NODENEXT_TSCONFIG, SHAPES, writeTree } from "./helpers.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const PAYMENTS_REPO = path.resolve(here, "../../../../environments/payments-v1/repo");

// The local types must stay assignable to the contract's generated types.
const asContract = (index: SymbolIndex): ContractSymbolIndex => index;

const BASE = "pkg/src/base.ts";
const CIRCLE = "pkg/src/circle.ts";

let root: string;
let full: SymbolIndex;

beforeAll(() => {
  root = writeTree(SHAPES);
  full = extract({ root, revision: "abc123" });
});

afterAll(() => rmSync(root, { recursive: true, force: true }));

const symbol = (index: SymbolIndex, id: string) => {
  const s = index.symbols.find((x) => x.id === id);
  if (!s) throw new Error(`no symbol ${id}`);
  return s;
};

const hasEdge = (index: SymbolIndex, edge: Partial<CodeEdge>): boolean =>
  index.edges.some((e) => Object.entries(edge).every(([k, v]) => e[k as keyof CodeEdge] === v));

describe("full extraction", () => {
  it("validates against the symbol-index schema", () => {
    expect(validationErrors("symbol-index", asContract(full))).toEqual([]);
    expect(full.scope).toBe("full");
    expect(full.revision).toBe("abc123");
    expect(full.extractor.name).toBe("weave-extractor");
  });

  it("lists projects and assigns files to them, skipping node_modules and dist", () => {
    expect(full.projects).toEqual(["other/tsconfig.json", "pkg/tsconfig.json"]);
    expect(full.files.map((f) => [f.path, f.project])).toEqual([
      ["loose/broken.ts", null],
      ["loose/script.ts", null],
      ["other/src/use.ts", "other/tsconfig.json"],
      [BASE, "pkg/tsconfig.json"],
      [CIRCLE, "pkg/tsconfig.json"],
    ]);
  });

  it("hashes file bytes and records parse errors", () => {
    const base = full.files.find((f) => f.path === BASE)!;
    const expected = createHash("sha256").update(SHAPES[BASE]!).digest("hex");
    expect(base.sha256).toBe(`sha256:${expected}`);
    expect(base.parse_errors).toEqual([]);
    const broken = full.files.find((f) => f.path === "loose/broken.ts")!;
    expect(broken.parse_errors).toEqual(["line 1: Expression expected."]);
  });

  it("indexes module-level declarations and members with kinds and lines", () => {
    const kinds = Object.fromEntries(
      full.symbols.filter((s) => s.file === BASE).map((s) => [s.qualified_name, s.kind]),
    );
    expect(kinds).toEqual({
      Base: "class",
      "Base.constructor": "method",
      "Base.describe": "method",
      "Base.label": "property",
      Color: "enum",
      DEFAULT_LABEL: "variable",
      Geometry: "namespace",
      "Geometry.PI": "variable",
      "Geometry.inner": "function",
      "Geometry.twice": "function",
      Pair: "type_alias",
      Shape: "interface",
      "Shape.area": "method",
      "Shape.name": "property",
      hidden: "function",
      overloaded: "function",
    });
    const describeMethod = symbol(full, `${BASE}#Base.describe`);
    expect([describeMethod.start_line, describeMethod.end_line]).toEqual([8, 10]);
    expect(describeMethod.name).toBe("describe");
    // Overloads share one id spanning every declaration.
    const ov = symbol(full, `${BASE}#overloaded`);
    expect([ov.start_line, ov.end_line]).toEqual([34, 38]);
  });

  it("does not index locals inside function bodies", () => {
    const ids = full.symbols.filter((s) => s.file === CIRCLE).map((s) => s.qualified_name);
    for (const local of ["local", "helper", "x", "input", "r", "Circle.area.local"]) {
      expect(ids).not.toContain(local);
    }
    expect(ids).not.toContain(`${CIRCLE}#Circle.area.local`);
  });

  it("marks exported symbols", () => {
    const exported = (id: string) => symbol(full, id).exported;
    expect(exported(`${BASE}#Base`)).toBe(true);
    expect(exported(`${BASE}#hidden`)).toBe(false);
    expect(exported(`${BASE}#Geometry.PI`)).toBe(true);
    expect(exported(`${BASE}#Geometry.twice`)).toBe(true);
    expect(exported(`${BASE}#Geometry.inner`)).toBe(false);
    expect(exported(`${BASE}#Shape.name`)).toBe(true);
    expect(exported(`${BASE}#Base.label`)).toBe(true); // protected: visible to subclasses
    expect(exported(`${CIRCLE}#Circle.area`)).toBe(true);
    expect(exported(`${CIRCLE}#Circle.#secret`)).toBe(false);
    expect(exported(`${CIRCLE}#Circle.hiddenField`)).toBe(false);
    expect(exported(`${CIRCLE}#Circle.r`)).toBe(false);
  });

  it("records checker signatures and their hashes", () => {
    const sig = (id: string) => symbol(full, id).signature;
    expect(sig(`${BASE}#Geometry.twice`)).toBe("(x: number) => number");
    expect(sig(`${BASE}#Pair`)).toBe("[T, T]");
    expect(sig(`${BASE}#Color`)).toBe('{ Red = "red"; Blue = 2 }');
    expect(sig(`${BASE}#DEFAULT_LABEL`)).toBe('"shape"');
    expect(sig(`${BASE}#Shape`)).toBe("Shape");
    expect(sig(`${BASE}#Geometry`)).toBeNull();
    expect(sig(`${BASE}#overloaded`)).toBe("{ (x: string): string; (x: number): number; }");
    expect(sig(`${CIRCLE}#Circle`)).toBe("new (r: number) => Circle");
    expect(sig(`${CIRCLE}#Circle.constructor`)).toBe("new (r: number) => Circle");
    expect(sig(`${CIRCLE}#makeCircle`)).toBe("(r: number) => Pair<Circle>");
    // Types from other files are printed relative to the root, never as absolute paths.
    expect(sig("other/src/use.ts#first")).toBe('import("pkg/src/circle").Circle');
    for (const s of full.symbols) {
      if (s.signature === null) expect(s.signature_hash).toBeNull();
      else {
        expect(s.signature).toBe(s.signature.replace(/\s+/g, " ").trim());
        const hex = createHash("sha256").update(s.signature).digest("hex");
        expect(s.signature_hash).toBe(`sha256:${hex}`);
      }
    }
    expect(serialize(full)).not.toContain(root);
  });

  it("records each edge kind with its source, file and line", () => {
    const c = `${CIRCLE}#`;
    const b = `${BASE}#`;
    const expected: CodeEdge[] = [
      { source: `file:${CIRCLE}`, target: `file:${BASE}`, kind: "imports", file: CIRCLE, line: 1 },
      { source: `${c}Circle`, target: `${b}Base`, kind: "extends", file: CIRCLE, line: 5 },
      { source: `${c}Circle`, target: `${b}Shape`, kind: "implements", file: CIRCLE, line: 5 },
      {
        source: `${c}Circle.name`,
        target: `${b}DEFAULT_LABEL`,
        kind: "references",
        file: CIRCLE,
        line: 6,
      },
      {
        source: `${c}Circle.constructor`,
        target: `${b}Base.constructor`,
        kind: "calls",
        file: CIRCLE,
        line: 10,
      },
      {
        source: `${c}Circle.area`,
        target: `${b}Geometry.PI`,
        kind: "references",
        file: CIRCLE,
        line: 13,
      },
      {
        source: `${c}Circle.area`,
        target: `${c}Circle.r`,
        kind: "references",
        file: CIRCLE,
        line: 13,
      },
      {
        source: `${c}Circle.color`,
        target: `${b}Color`,
        kind: "type_reference",
        file: CIRCLE,
        line: 16,
      },
      {
        source: `${c}makeCircle`,
        target: `${b}Pair`,
        kind: "type_reference",
        file: CIRCLE,
        line: 21,
      },
      {
        source: `${c}makeCircle`,
        target: `${c}Circle.constructor`,
        kind: "calls",
        file: CIRCLE,
        line: 22,
      },
      {
        source: `${c}makeCircle`,
        target: `${b}Geometry.twice`,
        kind: "calls",
        file: CIRCLE,
        line: 23,
      },
      {
        source: `${b}Base.describe`,
        target: `${b}Base.label`,
        kind: "references",
        file: BASE,
        line: 9,
      },
      { source: `${b}Geometry.inner`, target: `${b}hidden`, kind: "calls", file: BASE, line: 30 },
      {
        source: "other/src/use.ts#first",
        target: `${c}makeCircle`,
        kind: "calls",
        file: "other/src/use.ts",
        line: 3,
      },
      // A file in no project is still parsed and resolved, with default options.
      {
        source: "file:loose/script.ts",
        target: `file:${BASE}`,
        kind: "imports",
        file: "loose/script.ts",
        line: 1,
      },
      {
        source: "loose/script.ts#value",
        target: `${b}overloaded`,
        kind: "calls",
        file: "loose/script.ts",
        line: 3,
      },
    ];
    for (const e of expected) expect(full.edges).toContainEqual(e);
  });

  it("keeps edges between indexed symbols, files and packages only", () => {
    const ids = new Set(full.symbols.map((s) => s.id));
    const files = new Set(full.files.map((f) => `file:${f.path}`));
    for (const e of full.edges) {
      expect(ids.has(e.source) || files.has(e.source)).toBe(true);
      expect(ids.has(e.target) || files.has(e.target) || e.target.startsWith("external:")).toBe(
        true,
      );
    }
    // Calls to locals and to the default library (Array, Math...) are not recorded.
    expect(hasEdge(full, { kind: "calls", file: CIRCLE, line: 14 })).toBe(false);
    const keys = full.edges.map((e) => JSON.stringify(e));
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("records unresolved imports without node_modules instead of guessing", () => {
    expect(full.unresolved).toEqual([
      { file: CIRCLE, line: 2, specifier: "zod", reason: "module not found" },
      { file: CIRCLE, line: 3, specifier: "./missing.js", reason: "module not found" },
    ]);
    expect(hasEdge(full, { file: CIRCLE, line: 27, kind: "calls" })).toBe(false);
  });
});

describe("per-file extraction", () => {
  it.each([[[CIRCLE]], [[BASE, "loose/script.ts"]], [["other/src/use.ts"]]])(
    "returns exactly the full index restricted to %j",
    (files) => {
      const part = extract({ root, files, revision: "abc123" });
      expect(validationErrors("symbol-index", asContract(part))).toEqual([]);
      expect(part.scope).toBe("files");
      const listed = new Set(files);
      expect(part.files.map((f) => f.path)).toEqual([...files].sort());
      expect(part.files).toEqual(full.files.filter((f) => listed.has(f.path)));
      expect(part.symbols).toEqual(full.symbols.filter((s) => listed.has(s.file)));
      expect(part.edges).toEqual(full.edges.filter((e) => listed.has(e.file)));
      expect(part.unresolved).toEqual(full.unresolved.filter((u) => listed.has(u.file)));
      expect(part.projects).toEqual(full.projects);
    },
  );

  it("accepts ./-prefixed paths and refuses files outside the index", () => {
    expect(extract({ root, files: [`./${CIRCLE}`] }).files.map((f) => f.path)).toEqual([CIRCLE]);
    expect(() => extract({ root, files: ["pkg/src/nope.ts"] })).toThrow(ExtractError);
    expect(() => extract({ root, files: ["../x.ts"] })).toThrow(ExtractError);
    expect(() => extract({ root, files: ["pkg/dist/base.ts"] })).toThrow(ExtractError);
  });
});

describe("determinism and isolation", () => {
  it("produces byte-identical JSON for the same tree, wherever it lives", () => {
    const again = extract({ root, revision: "abc123" });
    expect(serialize(again)).toBe(serialize(full));
    const copy = mkdtempSync(path.join(tmpdir(), "weave-extractor-copy-"));
    try {
      cpSync(root, copy, { recursive: true });
      expect(serialize(extract({ root: copy, revision: "abc123" }))).toBe(serialize(full));
    } finally {
      rmSync(copy, { recursive: true, force: true });
    }
  });

  it("targets packages inside the tree's node_modules as external symbols", () => {
    const tree = writeTree({
      "app/tsconfig.json": NODENEXT_TSCONFIG,
      "app/src/main.ts": `import { helper } from "fake-pkg";\n\nexport function run(): number {\n  return helper();\n}\n`,
      "app/node_modules/fake-pkg/package.json": JSON.stringify({
        name: "fake-pkg",
        version: "1.0.0",
        types: "index.d.ts",
      }),
      "app/node_modules/fake-pkg/index.d.ts": "export declare function helper(): number;\n",
    });
    try {
      const index = extract({ root: tree });
      expect(index.unresolved).toEqual([]);
      expect(index.edges).toContainEqual({
        source: "file:app/src/main.ts",
        target: "external:fake-pkg",
        kind: "imports",
        file: "app/src/main.ts",
        line: 1,
      });
      expect(index.edges).toContainEqual({
        source: "app/src/main.ts#run",
        target: "external:fake-pkg#helper",
        kind: "calls",
        file: "app/src/main.ts",
        line: 4,
      });
      expect(index.files.map((f) => f.path)).toEqual(["app/src/main.ts"]);
    } finally {
      rmSync(tree, { recursive: true, force: true });
    }
  });

  it("never resolves modules from outside the root", () => {
    // node_modules beside the root would be found by normal resolution walking upward.
    const outer = writeTree({
      "node_modules/fake-pkg/package.json": JSON.stringify({
        name: "fake-pkg",
        types: "index.d.ts",
      }),
      "node_modules/fake-pkg/index.d.ts": "export declare function helper(): number;\n",
    });
    try {
      const tree = writeTree(
        {
          "tsconfig.json": NODENEXT_TSCONFIG,
          "src/main.ts": `import { helper } from "fake-pkg";\nexport const n = helper();\n`,
        },
        outer,
      );
      const index = extract({ root: tree });
      expect(index.unresolved).toEqual([
        { file: "src/main.ts", line: 1, specifier: "fake-pkg", reason: "module not found" },
      ]);
      expect(index.edges.filter((e) => e.target.startsWith("external:"))).toEqual([]);
    } finally {
      rmSync(outer, { recursive: true, force: true });
    }
  });
});

describe("payments-v1 starting repo", () => {
  let payments: SymbolIndex;
  beforeAll(() => {
    payments = extract({ root: PAYMENTS_REPO });
  });

  it("extracts and validates", () => {
    expect(validationErrors("symbol-index", asContract(payments))).toEqual([]);
    expect(payments.projects).toHaveLength(7);
    expect(payments.files.length).toBeGreaterThan(20);
    expect(payments.symbols.length).toBeGreaterThan(100);
    expect(new Set(payments.edges.map((e) => e.kind))).toEqual(
      new Set(["imports", "calls", "references", "type_reference", "extends"]),
    );
    // No node_modules: package imports are unresolved, never guessed.
    expect(payments.unresolved.some((u) => u.specifier === "fastify")).toBe(true);
    expect(serialize(payments)).not.toContain(PAYMENTS_REPO);
  });

  it("agrees with the full index for one file", () => {
    const file = "services/order-service/src/saga.ts";
    const part = extract({ root: PAYMENTS_REPO, files: [file] });
    expect(part.symbols).toEqual(payments.symbols.filter((s) => s.file === file));
    expect(part.edges).toEqual(payments.edges.filter((e) => e.file === file));
  });
});
