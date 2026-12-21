// The symbol-index contract (packages/contracts/schemas/symbol-index.schema.json), written out
// here so the build does not compile the contracts package's sources. A type test checks that
// these stay assignable to the generated types.

export type SymbolKind =
  | "function"
  | "class"
  | "interface"
  | "type_alias"
  | "enum"
  | "variable"
  | "method"
  | "property"
  | "namespace"
  | "module";

export type EdgeKind =
  "imports" | "calls" | "references" | "extends" | "implements" | "type_reference";

export interface ExtractorInfo {
  name: string;
  version: string;
  typescript_version: string;
}

export interface SourceFile {
  path: string;
  sha256: string;
  project: string | null;
  parse_errors: string[];
}

export interface CodeSymbol {
  id: string;
  kind: SymbolKind;
  name: string;
  qualified_name: string;
  file: string;
  start_line: number;
  end_line: number;
  exported: boolean;
  signature: string | null;
  signature_hash: string | null;
}

export interface CodeEdge {
  source: string;
  target: string;
  kind: EdgeKind;
  file: string;
  line: number;
}

export interface Unresolved {
  file: string;
  line: number;
  specifier: string;
  reason: string;
}

export interface SymbolIndex {
  schema_version: "1";
  scope: "full" | "files";
  revision: string | null;
  extractor: ExtractorInfo;
  projects: string[];
  files: SourceFile[];
  symbols: CodeSymbol[];
  edges: CodeEdge[];
  unresolved: Unresolved[];
}
