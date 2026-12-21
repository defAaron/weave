// Command-line arguments of weave-extractor.
import { ExtractError } from "./extract.js";

export const USAGE = "usage: weave-extractor --root <dir> [--files <relpath>...] [--revision <id>]";

export interface Args {
  root: string;
  files: string[] | undefined;
  revision: string | undefined;
}

export function parseArgs(argv: readonly string[]): Args {
  let root: string | undefined;
  let files: string[] | undefined;
  let revision: string | undefined;
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    const value = (): string => {
      const v = argv[++i];
      if (v === undefined || v.startsWith("--")) throw new ExtractError(`${arg} needs a value`);
      return v;
    };
    if (arg === "--root") root = value();
    else if (arg === "--revision") revision = value();
    else if (arg === "--files") {
      files ??= [];
      while (i + 1 < argv.length && !argv[i + 1]!.startsWith("--")) files.push(argv[++i]!);
    } else throw new ExtractError(`unknown argument: ${arg}`);
  }
  if (root === undefined) throw new ExtractError("--root is required");
  return { root, files, revision };
}
