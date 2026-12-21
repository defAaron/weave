/* Generated from schemas/symbol-index.schema.json by ts/scripts/generate.mjs. Do not edit. */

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

/**
 * Output of the TypeScript extractor for some or all files of one tree. A partial index (scope 'files') covers only the listed files: their symbols and the edges that start in them.
 */
export interface SymbolIndex {
  /**
   * Version of this schema. Bumped on breaking changes.
   */
  schema_version: "1";
  /**
   * 'full': every source file under the project roots. 'files': only the files listed.
   */
  scope: "full" | "files";
  /**
   * Commit or snapshot id the tree was read at, if known.
   */
  revision: string | null;
  extractor: ExtractorInfo;
  /**
   * tsconfig.json files used, repository-relative.
   *
   * Items: Repository-relative POSIX path.
   */
  projects: string[];
  files: SourceFile[];
  symbols: CodeSymbol[];
  edges: CodeEdge[];
  /**
   * Imports or references the compiler could not resolve. Never guessed.
   */
  unresolved: Unresolved[];
}
export interface ExtractorInfo {
  name: string;
  version: string;
  typescript_version: string;
}
export interface SourceFile {
  /**
   * Repository-relative POSIX path.
   */
  path: string;
  sha256: string;
  project: string | null;
  parse_errors: string[];
}
export interface CodeSymbol {
  /**
   * '<path>#<qualified name>', e.g. 'payment-service/src/refund.ts#RefundService.refund'. Stable across runs for the same declaration. Overloads and declaration merging share one id.
   */
  id: string;
  kind: SymbolKind;
  name: string;
  qualified_name: string;
  /**
   * Repository-relative POSIX path.
   */
  file: string;
  start_line: number;
  end_line: number;
  exported: boolean;
  /**
   * The checker's type text for the declaration, normalized (whitespace collapsed). Null if none.
   */
  signature: string | null;
  /**
   * sha256 of signature, so a changed signature is cheap to detect.
   */
  signature_hash: string | null;
}
/**
 * Starts in 'file'. A partial index holds exactly the edges whose 'file' is listed.
 */
export interface CodeEdge {
  /**
   * Symbol id, or 'file:<path>' for file-level edges (imports).
   */
  source: string;
  /**
   * Symbol id or 'file:<path>'. For targets outside the tree (node_modules, lib.d.ts): 'external:<module>#<name>'.
   */
  target: string;
  kind: EdgeKind;
  /**
   * Repository-relative POSIX path.
   */
  file: string;
  line: number;
}
export interface Unresolved {
  /**
   * Repository-relative POSIX path.
   */
  file: string;
  line: number;
  specifier: string;
  reason: string;
}
