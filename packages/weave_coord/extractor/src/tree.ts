// The tree being indexed: its source files and tsconfig.json projects, and a guard that keeps
// the compiler from reading anything outside it.
import { createHash } from "node:crypto";
import { lstatSync, readdirSync, realpathSync } from "node:fs";
import path from "node:path";

import ts from "typescript";

/** Directories never walked: dependencies, build output, git metadata. */
export const SKIPPED_DIRS: ReadonlySet<string> = new Set(["node_modules", "dist", ".git"]);

const SOURCE_EXTENSIONS = [".ts", ".tsx", ".mts", ".cts"];

export function isSourceFile(name: string): boolean {
  return SOURCE_EXTENSIONS.some((ext) => name.endsWith(ext));
}

export interface TreeListing {
  /** Repository-relative POSIX paths of every tsconfig.json, sorted. */
  tsconfigs: string[];
  /** Repository-relative POSIX paths of every TypeScript source file, sorted. */
  files: string[];
}

export function compareStrings(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/** Walks `root` without following symbolic links (a link could lead out of the tree). */
export function listTree(root: string): TreeListing {
  const tsconfigs: string[] = [];
  const files: string[] = [];
  const visit = (dir: string, rel: string): void => {
    const entries = readdirSync(dir).sort(compareStrings);
    for (const name of entries) {
      const abs = path.join(dir, name);
      const relPath = rel ? `${rel}/${name}` : name;
      const st = lstatSync(abs);
      if (st.isSymbolicLink()) continue;
      if (st.isDirectory()) {
        if (!SKIPPED_DIRS.has(name)) visit(abs, relPath);
      } else if (st.isFile()) {
        if (name === "tsconfig.json") tsconfigs.push(relPath);
        else if (isSourceFile(name)) files.push(relPath);
      }
    }
  };
  visit(root, "");
  return { tsconfigs: tsconfigs.sort(compareStrings), files: files.sort(compareStrings) };
}

export function sha256(data: string | Uint8Array): string {
  return `sha256:${createHash("sha256").update(data).digest("hex")}`;
}

export function within(p: string, dir: string): boolean {
  const rel = path.relative(dir, p);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

/** The directories holding TypeScript's default library files (lexical and real path). */
export function libDirs(): string[] {
  const lexical = path.dirname(ts.getDefaultLibFilePath({}));
  let real = lexical;
  try {
    real = realpathSync(lexical);
  } catch {
    // Keep the lexical path.
  }
  return [...new Set([lexical, real])];
}

/**
 * A predicate allowing only paths inside `root` or TypeScript's library directory, both as
 * written and after resolving links. Module resolution otherwise walks up into ancestor
 * node_modules, which would make the index depend on whatever lies around the tree.
 */
export function makeGuard(root: string): (p: string) => boolean {
  const allowedDirs = [root, ...libDirs()];
  const cache = new Map<string, boolean>();
  const inside = (p: string): boolean => allowedDirs.some((d) => within(p, d));
  return (p: string): boolean => {
    const abs = path.resolve(p);
    const hit = cache.get(abs);
    if (hit !== undefined) return hit;
    let real = abs;
    try {
      real = realpathSync(abs);
    } catch {
      // A missing path is judged by its lexical form; reading it fails anyway.
    }
    const ok = inside(abs) && inside(real);
    cache.set(abs, ok);
    return ok;
  };
}

export function isLibFile(fileName: string, dirs: readonly string[]): boolean {
  return dirs.some((d) => within(path.resolve(fileName), d));
}
