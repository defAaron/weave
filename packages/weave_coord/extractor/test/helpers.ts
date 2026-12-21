import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

/** Writes `files` (relative path -> content) under a new temporary directory and returns it. */
export function writeTree(files: Record<string, string>, parent?: string): string {
  const root = mkdtempSync(path.join(parent ?? tmpdir(), "weave-extractor-"));
  for (const [rel, content] of Object.entries(files)) {
    const abs = path.join(root, rel);
    mkdirSync(path.dirname(abs), { recursive: true });
    writeFileSync(abs, content);
  }
  return root;
}

export const NODENEXT_TSCONFIG = JSON.stringify({
  compilerOptions: {
    target: "ES2022",
    module: "NodeNext",
    moduleResolution: "NodeNext",
    strict: true,
    skipLibCheck: true,
  },
  include: ["src/**/*.ts"],
});

/** A small two-project tree exercising every symbol and edge kind. */
export const SHAPES: Record<string, string> = {
  "pkg/tsconfig.json": NODENEXT_TSCONFIG,
  "pkg/src/base.ts": `export interface Shape {
  area(): number;
  name: string;
}

export abstract class Base {
  constructor(protected readonly label: string) {}
  describe(): string {
    return this.label;
  }
}

export enum Color {
  Red = "red",
  Blue = 2,
}

export type Pair<T> = [T, T];

export const DEFAULT_LABEL = "shape";

function hidden(): void {}

export namespace Geometry {
  export const PI = 3.14;
  export function twice(x: number): number {
    return x * 2;
  }
  function inner(): void {
    hidden();
  }
}

export function overloaded(x: string): string;
export function overloaded(x: number): number;
export function overloaded(x: string | number): string | number {
  return x;
}
`,
  "pkg/src/circle.ts": `import { Base, Color, DEFAULT_LABEL, Geometry, type Pair, type Shape } from "./base.js";
import { z } from "zod";
import missing from "./missing.js";

export class Circle extends Base implements Shape {
  name = DEFAULT_LABEL;
  #secret = 1;
  private hiddenField = 0;
  constructor(private readonly r: number) {
    super("circle");
  }
  area(): number {
    const local = () => Geometry.PI * this.r;
    return local();
  }
  color(): Color {
    return Color.Red;
  }
}

export function makeCircle(r: number): Pair<Circle> {
  const helper = (x: number) => new Circle(x);
  return [helper(r), new Circle(Geometry.twice(r))];
}

export function parse(input: string): unknown {
  return z.string().parse(input) ?? missing;
}
`,
  "other/tsconfig.json": NODENEXT_TSCONFIG,
  "other/src/use.ts": `import { makeCircle } from "../../pkg/src/circle.js";

export const first = makeCircle(1)[0];
`,
  "loose/script.ts": `import { overloaded } from "../pkg/src/base.js";

export const value = overloaded(2);
`,
  "loose/broken.ts": `export const x = ;
`,
  "pkg/node_modules/ignored/index.ts": "export const ignored = 1;\n",
  "pkg/dist/base.ts": "export const built = 1;\n",
};
