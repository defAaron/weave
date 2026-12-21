#!/usr/bin/env node
// weave-extractor --root <dir> [--files <relpath>...] [--revision <id>]
// Writes one symbol-index JSON document to stdout. Errors go to stderr with a non-zero exit.
import { USAGE, parseArgs } from "./args.js";
import { ExtractError, extract, serialize } from "./extract.js";

function main(): number {
  try {
    const args = parseArgs(process.argv.slice(2));
    const index = extract({ root: args.root, files: args.files, revision: args.revision ?? null });
    process.stdout.write(serialize(index));
    return 0;
  } catch (err) {
    if (err instanceof ExtractError) {
      process.stderr.write(`weave-extractor: ${err.message}\n${USAGE}\n`);
      return 2;
    }
    process.stderr.write(
      `weave-extractor: ${err instanceof Error ? (err.stack ?? err.message) : String(err)}\n`,
    );
    return 1;
  }
}

process.exitCode = main();
