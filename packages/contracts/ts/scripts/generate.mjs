// Generate TypeScript types from packages/contracts/schemas. Invoked by scripts/generate-contracts.sh.
import { readdir, readFile, writeFile, mkdir, rm } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { compile } from "json-schema-to-typescript";

const here = path.dirname(fileURLToPath(import.meta.url));
const schemaDir = path.resolve(here, "../../schemas");
const outDir = path.resolve(here, "../src/generated");
const BASE = "https://schemas.weave.dev/";

const files = (await readdir(schemaDir)).filter((f) => f.endsWith(".schema.json")).sort();
const byId = new Map();
for (const f of files) {
  const schema = JSON.parse(await readFile(path.join(schemaDir, f), "utf8"));
  byId.set(schema.$id, schema);
}

// Resolve "common.schema.json#/..." refs from local files rather than the network.
const localResolver = {
  order: 1,
  canRead: (file) => file.url.startsWith(BASE),
  read: (file) => {
    const schema = byId.get(file.url.split("#")[0]);
    if (!schema) throw new Error(`unknown schema ref ${file.url}`);
    return JSON.stringify(schema);
  },
};

await rm(outDir, { recursive: true, force: true });
await mkdir(outDir, { recursive: true });
for (const f of files) {
  if (f === "common.schema.json") continue;
  const schema = JSON.parse(await readFile(path.join(schemaDir, f), "utf8"));
  const ts = await compile(schema, schema.title, {
    bannerComment: `/* Generated from schemas/${f} by ts/scripts/generate.mjs. Do not edit. */`,
    cwd: schemaDir,
    additionalProperties: false,
    unknownAny: true,
    style: { printWidth: 100 },
    $refOptions: { resolve: { weave: localResolver, http: false } },
  });
  await writeFile(path.join(outDir, f.replace(".schema.json", ".ts")), ts);
}
console.log(`generated ${files.length - 1} TypeScript contract modules`);
