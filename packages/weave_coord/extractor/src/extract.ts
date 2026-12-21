// Builds a symbol-index for a tree of TypeScript code with the TypeScript Compiler API.
//
// One Program per tsconfig.json project (plus one, with default options, for files no project
// includes) gives the checker that resolves symbols and prints types. Each file is analyzed in
// the Program of the first project (in sorted path order) that includes it.
import { readFileSync, realpathSync, statSync } from "node:fs";
import path from "node:path";

import ts from "typescript";

import { compareStrings, isLibFile, libDirs, listTree, makeGuard, sha256, within } from "./tree.js";
import type {
  CodeEdge,
  CodeSymbol,
  EdgeKind,
  SourceFile,
  SymbolIndex,
  SymbolKind,
  Unresolved,
} from "./types.js";

export interface ExtractOptions {
  /** Directory to index. Every path in the output is relative to it. */
  root: string;
  /** Repository-relative paths: index only these files (scope "files"). */
  files?: readonly string[] | undefined;
  /** Commit or snapshot id of the tree, if known. */
  revision?: string | null | undefined;
}

export const EXTRACTOR_NAME = "weave-extractor";

/** A usage error: the CLI reports it and exits non-zero. */
export class ExtractError extends Error {}

function extractorVersion(): string {
  const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")) as {
    version: string;
  };
  return pkg.version;
}

const TYPE_FLAGS = ts.TypeFormatFlags.NoTruncation;

function normalizeRel(p: string): string {
  const posix = p.split(path.sep).join("/");
  const norm = path.posix.normalize(posix);
  if (path.posix.isAbsolute(norm) || norm === ".." || norm.startsWith("../") || norm === ".") {
    throw new ExtractError(`not a repository-relative path: ${p}`);
  }
  return norm;
}

interface Project {
  /** Repository-relative tsconfig path, or null for the default-options group. */
  config: string | null;
  options: ts.CompilerOptions;
  rootNames: string[];
}

interface DeclInfo {
  name: string;
  kind: SymbolKind;
  /** The declaration holding this one, or the source file. */
  container: ts.Node;
}

function nameText(name: ts.PropertyName | ts.BindingName | undefined): string | null {
  if (!name) return null;
  if (
    ts.isIdentifier(name) ||
    ts.isPrivateIdentifier(name) ||
    ts.isStringLiteral(name) ||
    ts.isNumericLiteral(name) ||
    ts.isNoSubstitutionTemplateLiteral(name)
  ) {
    return name.text;
  }
  return null;
}

function isModuleLevel(node: ts.Node): boolean {
  return ts.isSourceFile(node.parent) || ts.isModuleBlock(node.parent);
}

function moduleLevelContainer(node: ts.Node): ts.Node {
  return ts.isModuleBlock(node.parent) ? node.parent.parent : node.parent;
}

/** What an indexable declaration is called and where it sits; null if it is not indexed. */
function declInfo(node: ts.Node): DeclInfo | null {
  if (ts.isFunctionDeclaration(node) && isModuleLevel(node)) {
    return {
      name: node.name?.text ?? "default",
      kind: "function",
      container: moduleLevelContainer(node),
    };
  }
  if (ts.isClassDeclaration(node) && isModuleLevel(node)) {
    return {
      name: node.name?.text ?? "default",
      kind: "class",
      container: moduleLevelContainer(node),
    };
  }
  if (ts.isInterfaceDeclaration(node) && isModuleLevel(node)) {
    return { name: node.name.text, kind: "interface", container: moduleLevelContainer(node) };
  }
  if (ts.isTypeAliasDeclaration(node) && isModuleLevel(node)) {
    return { name: node.name.text, kind: "type_alias", container: moduleLevelContainer(node) };
  }
  if (ts.isEnumDeclaration(node) && isModuleLevel(node)) {
    return { name: node.name.text, kind: "enum", container: moduleLevelContainer(node) };
  }
  if (ts.isModuleDeclaration(node)) {
    const p = node.parent;
    if (!(ts.isSourceFile(p) || ts.isModuleBlock(p) || ts.isModuleDeclaration(p))) return null;
    const container = ts.isModuleBlock(p) ? p.parent : p;
    const kind: SymbolKind = ts.isStringLiteral(node.name)
      ? "module"
      : node.flags & ts.NodeFlags.GlobalAugmentation
        ? "module"
        : "namespace";
    return { name: node.name.text, kind, container };
  }
  if (ts.isVariableDeclaration(node) || ts.isBindingElement(node)) {
    if (!ts.isIdentifier(node.name)) return null;
    let decl: ts.Node = node;
    while (ts.isBindingElement(decl)) decl = decl.parent.parent; // pattern, then its owner
    if (!ts.isVariableDeclaration(decl)) return null;
    const list = decl.parent;
    if (!ts.isVariableDeclarationList(list) || !ts.isVariableStatement(list.parent)) return null;
    if (!isModuleLevel(list.parent)) return null;
    return { name: node.name.text, kind: "variable", container: moduleLevelContainer(list.parent) };
  }
  const parent = node.parent;
  if (parent && ts.isClassDeclaration(parent) && declInfo(parent)) {
    if (ts.isConstructorDeclaration(node)) {
      return { name: "constructor", kind: "method", container: parent };
    }
    const name = nameText((node as ts.NamedDeclaration).name as ts.PropertyName | undefined);
    if (name === null) return null;
    if (ts.isMethodDeclaration(node)) return { name, kind: "method", container: parent };
    if (ts.isPropertyDeclaration(node) || ts.isGetAccessor(node) || ts.isSetAccessor(node)) {
      return { name, kind: "property", container: parent };
    }
    return null;
  }
  if (parent && ts.isInterfaceDeclaration(parent) && declInfo(parent)) {
    const name = nameText((node as ts.NamedDeclaration).name as ts.PropertyName | undefined);
    if (name === null) return null;
    if (ts.isMethodSignature(node)) return { name, kind: "method", container: parent };
    if (ts.isPropertySignature(node)) return { name, kind: "property", container: parent };
    return null;
  }
  if (
    ts.isParameter(node) &&
    ts.isParameterPropertyDeclaration(node, node.parent) &&
    ts.isIdentifier(node.name)
  ) {
    const cls = node.parent.parent;
    if (ts.isClassDeclaration(cls) && declInfo(cls)) {
      return { name: node.name.text, kind: "property", container: cls };
    }
  }
  return null;
}

/** Qualified names, with a per-run cache (declInfo walks parents repeatedly otherwise). */
class Namer {
  private readonly cache = new Map<ts.Node, string | null>();

  qualified(node: ts.Node): string | null {
    const hit = this.cache.get(node);
    if (hit !== undefined) return hit;
    const info = declInfo(node);
    let result: string | null = null;
    if (info) {
      if (ts.isSourceFile(info.container)) result = info.name;
      else {
        const outer = this.qualified(info.container);
        result = outer === null ? null : `${outer}.${info.name}`;
      }
    }
    this.cache.set(node, result);
    return result;
  }
}

function hasModifier(node: ts.Node, kind: ts.SyntaxKind): boolean {
  return ts.canHaveModifiers(node) && (ts.getModifiers(node) ?? []).some((m) => m.kind === kind);
}

/** The statement carrying a declaration's modifiers (a variable's is its VariableStatement). */
function statementOf(node: ts.Node): ts.Node {
  let n = node;
  while (ts.isBindingElement(n)) n = n.parent.parent;
  if (ts.isVariableDeclaration(n) && ts.isVariableDeclarationList(n.parent)) return n.parent.parent;
  return n;
}

function lineOf(sf: ts.SourceFile, pos: number): number {
  return sf.getLineAndCharacterOfPosition(pos).line + 1;
}

function collapse(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** The package an absolute node_modules path belongs to, e.g. `@types/node` or `zod`. */
function packageName(fileName: string): string | null {
  const parts = fileName.split(/[\\/]/);
  const i = parts.lastIndexOf("node_modules");
  if (i < 0 || i + 1 >= parts.length) return null;
  const first = parts[i + 1]!;
  if (first.startsWith("@") && i + 2 < parts.length) return `${first}/${parts[i + 2]}`;
  return first;
}

function isImportOrExportClause(node: ts.Node): boolean {
  for (let n: ts.Node | undefined = node; n; n = n.parent) {
    if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n) || ts.isImportEqualsDeclaration(n)) {
      return true;
    }
    if (ts.isStatement(n) || ts.isSourceFile(n)) return false;
  }
  return false;
}

/** True when `id` names the declaration it belongs to (a definition, not a use). */
function isDeclarationName(id: ts.Node): boolean {
  const p = id.parent;
  if (!p) return false;
  if (ts.isShorthandPropertyAssignment(p)) return false; // also a use of the value
  if (ts.isBindingElement(p)) return p.name === id || p.propertyName === id;
  if (
    ts.isBreakOrContinueStatement(p) ||
    ts.isLabeledStatement(p) ||
    ts.isMetaProperty(p) ||
    ts.isJsxAttribute(p)
  ) {
    return true;
  }
  return "name" in p && (p as ts.NamedDeclaration).name === id && !ts.isPropertyAccessExpression(p)
    ? ts.isVariableDeclaration(p) ||
        ts.isFunctionDeclaration(p) ||
        ts.isFunctionExpression(p) ||
        ts.isClassDeclaration(p) ||
        ts.isClassExpression(p) ||
        ts.isInterfaceDeclaration(p) ||
        ts.isTypeAliasDeclaration(p) ||
        ts.isEnumDeclaration(p) ||
        ts.isEnumMember(p) ||
        ts.isModuleDeclaration(p) ||
        ts.isMethodDeclaration(p) ||
        ts.isMethodSignature(p) ||
        ts.isPropertyDeclaration(p) ||
        ts.isPropertySignature(p) ||
        ts.isPropertyAssignment(p) ||
        ts.isGetAccessor(p) ||
        ts.isSetAccessor(p) ||
        ts.isParameter(p) ||
        ts.isTypeParameterDeclaration(p) ||
        ts.isImportSpecifier(p) ||
        ts.isExportSpecifier(p) ||
        ts.isNamespaceImport(p) ||
        ts.isNamespaceExport(p) ||
        ts.isImportClause(p) ||
        ts.isImportEqualsDeclaration(p) ||
        ts.isNamedTupleMember(p) ||
        ts.isJsxAttribute(p)
    : false;
}

/** The outermost expression for which `id` is the rightmost name (`a.b.c` for `c`). */
function rightmostOwner(id: ts.Node): ts.Node {
  let top: ts.Node = id;
  while (
    top.parent &&
    ((ts.isPropertyAccessExpression(top.parent) && top.parent.name === top) ||
      (ts.isQualifiedName(top.parent) && top.parent.right === top))
  ) {
    top = top.parent;
  }
  return top;
}

function isTypePosition(id: ts.Node): boolean {
  let n: ts.Node = id;
  while (n.parent && ts.isQualifiedName(n.parent)) n = n.parent;
  const p = n.parent;
  if (!p) return false;
  return (
    (ts.isTypeReferenceNode(p) && p.typeName === n) ||
    (ts.isTypeQueryNode(p) && p.exprName === n) ||
    (ts.isImportTypeNode(p) && p.qualifier === n)
  );
}

type UseKind = Exclude<EdgeKind, "imports"> | "new";

function classifyUse(id: ts.Node): UseKind {
  const top = rightmostOwner(id);
  const p = top.parent;
  if (p && ts.isExpressionWithTypeArguments(p) && p.expression === top) {
    const clause = p.parent;
    if (ts.isHeritageClause(clause)) {
      return clause.token === ts.SyntaxKind.ExtendsKeyword ? "extends" : "implements";
    }
  }
  if (p && ts.isCallExpression(p) && p.expression === top) return "calls";
  if (p && ts.isDecorator(p) && p.expression === top) return "calls";
  if (p && ts.isNewExpression(p) && p.expression === top) return "new";
  if (isTypePosition(id)) return "type_reference";
  return "references";
}

function moduleSpecifierOf(node: ts.Node): ts.StringLiteralLike | null {
  if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier) {
    return ts.isStringLiteralLike(node.moduleSpecifier) ? node.moduleSpecifier : null;
  }
  if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
    const e = node.moduleReference.expression;
    return ts.isStringLiteralLike(e) ? e : null;
  }
  if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
    const arg = node.arguments[0];
    return arg && ts.isStringLiteralLike(arg) ? arg : null;
  }
  if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) {
    const lit = node.argument.literal;
    return ts.isStringLiteral(lit) ? lit : null;
  }
  return null;
}

interface Collected {
  file: SourceFile;
  symbols: CodeSymbol[];
  edges: CodeEdge[];
  unresolved: Unresolved[];
}

/** Everything one Program needs to analyze its files. */
class Analyzer {
  private readonly checker: ts.TypeChecker;
  private readonly namer = new Namer();
  private readonly resolutionCache: ts.ModuleResolutionCache;

  constructor(
    private readonly root: string,
    private readonly program: ts.Program,
    private readonly host: ts.CompilerHost,
    private readonly treeFiles: ReadonlySet<string>,
    private readonly libs: readonly string[],
  ) {
    this.checker = program.getTypeChecker();
    this.resolutionCache = ts.createModuleResolutionCache(
      root,
      (f) => (host.useCaseSensitiveFileNames() ? f : f.toLowerCase()),
      program.getCompilerOptions(),
    );
  }

  private rel(fileName: string): string | null {
    const abs = path.resolve(fileName);
    if (!within(abs, this.root)) return null;
    return path.relative(this.root, abs).split(path.sep).join("/");
  }

  /** The symbol id of an indexed declaration in the tree, or null. */
  private idOf(decl: ts.Node): string | null {
    const rel = this.rel(decl.getSourceFile().fileName);
    if (rel === null || !this.treeFiles.has(rel)) return null;
    const q = this.namer.qualified(decl);
    return q === null ? null : `${rel}#${q}`;
  }

  /** Edge target for a declaration: a tree symbol, an external package symbol, or null. */
  private targetOf(decl: ts.Node, sym: ts.Symbol): string | null {
    const fileName = decl.getSourceFile().fileName;
    if (isLibFile(fileName, this.libs)) return null; // default library: not recorded
    const pkg = fileName.split(/[\\/]/).includes("node_modules") ? packageName(fileName) : null;
    if (pkg !== null) {
      const q = this.namer.qualified(decl) ?? this.checker.symbolToString(sym);
      return `external:${pkg}#${q}`;
    }
    return this.idOf(decl);
  }

  private exportedDecls(sf: ts.SourceFile): Set<ts.Node> {
    const out = new Set<ts.Node>();
    const moduleSym = this.checker.getSymbolAtLocation(sf);
    if (!moduleSym) return out;
    for (const sym of this.checker.getExportsOfModule(moduleSym)) {
      for (const d of sym.declarations ?? []) out.add(d);
      if (sym.flags & ts.SymbolFlags.Alias) {
        const target = this.checker.getAliasedSymbol(sym);
        for (const d of target.declarations ?? []) out.add(d);
      }
    }
    return out;
  }

  private isExported(node: ts.Node, info: DeclInfo, exported: Set<ts.Node>): boolean {
    const container = info.container;
    if (ts.isSourceFile(container)) {
      if (ts.isModuleDeclaration(node) && info.kind === "module") return true;
      return exported.has(node);
    }
    const containerInfo = declInfo(container);
    if (!containerInfo || !this.isExported(container, containerInfo, exported)) return false;
    if (ts.isModuleDeclaration(container)) {
      if (ts.isModuleDeclaration(node) && node.parent === container) return true; // A.B
      return hasModifier(statementOf(node), ts.SyntaxKind.ExportKeyword);
    }
    if (ts.isClassDeclaration(container)) {
      const name = (node as ts.NamedDeclaration).name;
      if (name && ts.isPrivateIdentifier(name)) return false;
      return !hasModifier(node, ts.SyntaxKind.PrivateKeyword);
    }
    return true; // interface members
  }

  private symbolOfDecl(node: ts.Node): ts.Symbol | undefined {
    const name = (node as ts.NamedDeclaration).name;
    if (name) {
      const s = this.checker.getSymbolAtLocation(name);
      if (s) return s;
    }
    return (node as unknown as { symbol?: ts.Symbol }).symbol;
  }

  private signatureOf(node: ts.Node, info: DeclInfo): string | null {
    const c = this.checker;
    if (info.kind === "namespace" || info.kind === "module") return null;
    if (ts.isConstructorDeclaration(node)) {
      const cls = this.symbolOfDecl(node.parent);
      return cls ? this.constructSignatures(cls, node.parent) : null;
    }
    const sym = this.symbolOfDecl(node);
    if (!sym) return null;
    switch (info.kind) {
      case "class":
        return this.constructSignatures(sym, node);
      case "interface":
        return c.typeToString(c.getDeclaredTypeOfSymbol(sym), node, TYPE_FLAGS);
      case "type_alias":
        return c.typeToString(
          c.getDeclaredTypeOfSymbol(sym),
          node,
          TYPE_FLAGS | ts.TypeFormatFlags.InTypeAlias,
        );
      case "enum": {
        const members: string[] = [];
        for (const d of sym.declarations ?? []) {
          if (!ts.isEnumDeclaration(d)) continue;
          for (const m of d.members) {
            const value = c.getConstantValue(m);
            const text = m.name.getText();
            members.push(value === undefined ? text : `${text} = ${JSON.stringify(value)}`);
          }
        }
        return `{ ${members.join("; ")} }`;
      }
      default:
        return c.typeToString(c.getTypeOfSymbolAtLocation(sym, node), node, TYPE_FLAGS);
    }
  }

  private constructSignatures(cls: ts.Symbol, node: ts.Node): string {
    const c = this.checker;
    const sigs = c.getSignaturesOfType(c.getTypeOfSymbol(cls), ts.SignatureKind.Construct);
    return sigs
      .map((s) =>
        c.signatureToString(
          s,
          node,
          TYPE_FLAGS | ts.TypeFormatFlags.WriteArrowStyleSignature,
          ts.SignatureKind.Construct,
        ),
      )
      .join("; ");
  }

  /** Rewrites `import("/abs/root/x")` in printed types to `import("x")`, so output is portable. */
  private relativize(text: string): string {
    const prefix = this.root.split(path.sep).join("/") + "/";
    return text.split(`"${prefix}`).join('"');
  }

  /** The innermost indexed declaration enclosing `node`, as an edge source. */
  private sourceOf(node: ts.Node, rel: string): string {
    for (let n: ts.Node | undefined = node.parent; n && !ts.isSourceFile(n); n = n.parent) {
      const id = this.idOf(n);
      if (id !== null) return id;
    }
    return `file:${rel}`;
  }

  private resolveUse(id: ts.Identifier | ts.PrivateIdentifier, use: UseKind): string[] {
    const c = this.checker;
    const p = id.parent;
    let sym =
      ts.isShorthandPropertyAssignment(p) && p.name === id
        ? c.getShorthandAssignmentValueSymbol(p)
        : c.getSymbolAtLocation(id);
    if (!sym) return [];
    if (sym.flags & ts.SymbolFlags.Alias) sym = c.getAliasedSymbol(sym);
    let decls: readonly ts.Declaration[] = sym.declarations ?? [];
    if (use === "new" && sym.flags & ts.SymbolFlags.Class) {
      const ctor = sym.members?.get(ts.InternalSymbolName.Constructor);
      const ctorDecls = (ctor?.declarations ?? []).filter((d) => this.idOf(d) !== null);
      if (ctorDecls.length > 0) decls = ctorDecls;
    }
    const targets = new Set<string>();
    for (const d of decls) {
      const t = this.targetOf(d, sym);
      if (t !== null) targets.add(t);
    }
    return [...targets];
  }

  private resolveImport(
    sf: ts.SourceFile,
    spec: ts.StringLiteralLike,
  ): { target: string } | { reason: string } {
    const options = this.program.getCompilerOptions();
    const mode = ts.getModeForUsageLocation(sf, spec, options);
    const result = ts.resolveModuleName(
      spec.text,
      sf.fileName,
      options,
      this.host,
      this.resolutionCache,
      undefined,
      mode,
    );
    const resolved = result.resolvedModule;
    if (!resolved) return { reason: "module not found" };
    const fileName = resolved.resolvedFileName;
    if (resolved.isExternalLibraryImport || fileName.split(/[\\/]/).includes("node_modules")) {
      return { target: `external:${spec.text}` };
    }
    const rel = this.rel(fileName);
    if (rel !== null && this.treeFiles.has(rel)) return { target: `file:${rel}` };
    if (isLibFile(fileName, this.libs)) return { target: `external:${spec.text}` };
    return { reason: `resolves to a file that is not indexed: ${rel ?? "outside the tree"}` };
  }

  analyze(rel: string, project: string | null): Collected {
    const sf = this.program.getSourceFile(path.join(this.root, rel));
    if (!sf) throw new ExtractError(`compiler did not load ${rel}`);
    const parseErrors = this.program
      .getSyntacticDiagnostics(sf)
      .map(
        (d) =>
          `line ${d.start === undefined ? 1 : lineOf(sf, d.start)}: ${collapse(
            ts.flattenDiagnosticMessageText(d.messageText, "\n"),
          )}`,
      );
    const exported = this.exportedDecls(sf);
    const symbols = new Map<string, CodeSymbol>();
    const edges = new Map<string, CodeEdge>();
    const unresolved = new Map<string, Unresolved>();

    const addEdge = (source: string, target: string, kind: EdgeKind, line: number): void => {
      const key = JSON.stringify([source, target, kind, line]);
      if (!edges.has(key)) edges.set(key, { source, target, kind, file: rel, line });
    };

    const visit = (node: ts.Node): void => {
      const info = declInfo(node);
      if (info) {
        const q = this.namer.qualified(node);
        if (q !== null) {
          const id = `${rel}#${q}`;
          const start = lineOf(sf, node.getStart(sf));
          const end = lineOf(sf, node.getEnd());
          const isExp = this.isExported(node, info, exported);
          const prev = symbols.get(id);
          if (prev) {
            // Overloads and declaration merging share one id.
            prev.start_line = Math.min(prev.start_line, start);
            prev.end_line = Math.max(prev.end_line, end);
            prev.exported ||= isExp;
          } else {
            const raw = this.signatureOf(node, info);
            const signature = raw === null ? null : this.relativize(collapse(raw));
            symbols.set(id, {
              id,
              kind: info.kind,
              name: info.name,
              qualified_name: q,
              file: rel,
              start_line: start,
              end_line: end,
              exported: isExp,
              signature,
              signature_hash: signature === null ? null : sha256(signature),
            });
          }
        }
      }

      const spec = moduleSpecifierOf(node);
      if (spec) {
        const line = lineOf(sf, spec.getStart(sf));
        const r = this.resolveImport(sf, spec);
        if ("target" in r) addEdge(`file:${rel}`, r.target, "imports", line);
        else {
          const u = { file: rel, line, specifier: spec.text, reason: r.reason };
          unresolved.set(JSON.stringify(u), u);
        }
      }

      if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.SuperKeyword) {
        // super(...) calls the base constructor; an implicit one has no declaration to target.
        const decl = this.checker.getResolvedSignature(node)?.declaration;
        const target = decl && ts.isConstructorDeclaration(decl) ? this.idOf(decl) : null;
        if (target !== null) {
          addEdge(this.sourceOf(node, rel), target, "calls", lineOf(sf, node.getStart(sf)));
        }
      }

      if (
        (ts.isIdentifier(node) || ts.isPrivateIdentifier(node)) &&
        !isDeclarationName(node) &&
        !isImportOrExportClause(node)
      ) {
        const use = classifyUse(node);
        const targets = this.resolveUse(node, use);
        if (targets.length > 0) {
          const source = this.sourceOf(node, rel);
          const kind: EdgeKind = use === "new" ? "calls" : use;
          const line = lineOf(sf, node.getStart(sf));
          for (const t of targets) addEdge(source, t, kind, line);
        }
      }

      ts.forEachChild(node, visit);
    };
    ts.forEachChild(sf, visit);

    return {
      file: {
        path: rel,
        sha256: sha256(readFileSync(path.join(this.root, rel))),
        project,
        parse_errors: parseErrors,
      },
      symbols: [...symbols.values()],
      edges: [...edges.values()],
      unresolved: [...unresolved.values()],
    };
  }
}

function makeHosts(root: string, guard: (p: string) => boolean) {
  const parseHost: ts.ParseConfigFileHost = {
    useCaseSensitiveFileNames: ts.sys.useCaseSensitiveFileNames,
    readDirectory: (dir, ext, excl, incl, depth) =>
      guard(dir) ? ts.sys.readDirectory(dir, ext, excl, incl, depth).filter(guard) : [],
    fileExists: (p) => guard(p) && ts.sys.fileExists(p),
    readFile: (p) => (guard(p) ? ts.sys.readFile(p) : undefined),
    getCurrentDirectory: () => root,
    onUnRecoverableConfigFileDiagnostic: () => undefined,
  };
  const compilerHost = (options: ts.CompilerOptions): ts.CompilerHost => {
    const base = ts.createCompilerHost(options, true);
    return {
      ...base,
      getCurrentDirectory: () => root,
      fileExists: (p) => guard(p) && base.fileExists(p),
      readFile: (p) => (guard(p) ? base.readFile(p) : undefined),
      directoryExists: (p) => guard(p) && ts.sys.directoryExists(p),
      getDirectories: (p) => (guard(p) ? ts.sys.getDirectories(p) : []),
      // Links are not followed into real paths, so the guard sees every path the compiler uses.
      realpath: (p) => p,
      getSourceFile: (fileName, languageVersion, onError, shouldCreate) =>
        guard(fileName)
          ? base.getSourceFile(fileName, languageVersion, onError, shouldCreate)
          : undefined,
    };
  };
  return { parseHost, compilerHost };
}

/** Extracts a symbol-index for the tree at `opts.root`. */
export function extract(opts: ExtractOptions): SymbolIndex {
  let root: string;
  try {
    root = realpathSync(opts.root);
  } catch {
    throw new ExtractError(`root does not exist: ${opts.root}`);
  }
  if (!statSync(root).isDirectory()) throw new ExtractError(`root is not a directory: ${root}`);

  const listing = listTree(root);
  const treeFiles = new Set(listing.files);
  const wanted = opts.files === undefined ? null : new Set(opts.files.map(normalizeRel));
  for (const f of wanted ?? []) {
    if (!treeFiles.has(f)) throw new ExtractError(`not a TypeScript source file in the tree: ${f}`);
  }

  const guard = makeGuard(root);
  const libs = libDirs();
  const { parseHost, compilerHost } = makeHosts(root, guard);

  // Projects and file ownership: a file belongs to the first project (sorted) that includes it.
  const owner = new Map<string, number>();
  const projects: Project[] = [];
  for (const config of listing.tsconfigs) {
    const parsed = ts.getParsedCommandLineOfConfigFile(path.join(root, config), {}, parseHost);
    const options = parsed?.options ?? {};
    const rootNames = (parsed?.fileNames ?? []).filter(guard);
    projects.push({ config, options, rootNames });
    for (const f of rootNames) {
      const rel = path.relative(root, path.resolve(f)).split(path.sep).join("/");
      if (treeFiles.has(rel) && !owner.has(rel)) owner.set(rel, projects.length - 1);
    }
  }
  const orphans = listing.files.filter((f) => !owner.has(f));
  const orphanIndex = projects.length;
  projects.push({
    config: null,
    options: ts.getDefaultCompilerOptions(),
    rootNames: orphans.map((f) => path.join(root, f)),
  });
  for (const f of orphans) owner.set(f, orphanIndex);

  const byProject = new Map<number, string[]>();
  for (const f of listing.files) {
    if (wanted && !wanted.has(f)) continue;
    const i = owner.get(f)!;
    byProject.set(i, [...(byProject.get(i) ?? []), f]);
  }

  const files: SourceFile[] = [];
  const symbols = new Map<string, CodeSymbol>();
  const edges: CodeEdge[] = [];
  const unresolved: Unresolved[] = [];
  for (const [i, relFiles] of [...byProject.entries()].sort((a, b) => a[0] - b[0])) {
    const project = projects[i]!;
    const options: ts.CompilerOptions = { ...project.options, noEmit: true };
    const host = compilerHost(options);
    const program = ts.createProgram({ rootNames: project.rootNames, options, host });
    const analyzer = new Analyzer(root, program, host, treeFiles, libs);
    for (const rel of relFiles) {
      const c = analyzer.analyze(rel, project.config);
      files.push(c.file);
      for (const s of c.symbols) symbols.set(s.id, s);
      edges.push(...c.edges);
      unresolved.push(...c.unresolved);
    }
  }

  const byKeys =
    <T>(...keys: ((x: T) => string | number)[]) =>
    (a: T, b: T): number => {
      for (const k of keys) {
        const x = k(a);
        const y = k(b);
        if (x !== y)
          return typeof x === "number"
            ? (x as number) - (y as number)
            : compareStrings(String(x), String(y));
      }
      return 0;
    };

  return {
    schema_version: "1",
    scope: wanted ? "files" : "full",
    revision: opts.revision ?? null,
    extractor: {
      name: EXTRACTOR_NAME,
      version: extractorVersion(),
      typescript_version: ts.version,
    },
    projects: [...listing.tsconfigs],
    files: files.sort(byKeys<SourceFile>((f) => f.path)),
    symbols: [...symbols.values()].sort(byKeys<CodeSymbol>((s) => s.id)),
    edges: edges.sort(
      byKeys<CodeEdge>(
        (e) => e.file,
        (e) => e.line,
        (e) => e.kind,
        (e) => e.source,
        (e) => e.target,
      ),
    ),
    unresolved: unresolved.sort(
      byKeys<Unresolved>(
        (u) => u.file,
        (u) => u.line,
        (u) => u.specifier,
        (u) => u.reason,
      ),
    ),
  };
}

/** The index as the CLI prints it: two-space JSON with a trailing newline. */
export function serialize(index: SymbolIndex): string {
  return `${JSON.stringify(index, null, 2)}\n`;
}
