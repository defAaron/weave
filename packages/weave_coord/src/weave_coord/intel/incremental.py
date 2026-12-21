"""Keep a :class:`~weave_coord.intel.graph.CodeGraph` current as files in a git worktree change.

:func:`changed_paths` asks git what changed between two commits, or between a commit and the
working tree. :class:`IncrementalIndexer` re-extracts only what that change can affect and
applies the partial index to its graph. The invariant, checked by the tests: after any update the
graph is :meth:`~weave_coord.intel.graph.CodeGraph.equivalent` to
``CodeGraph.from_index(extract(root), ownership)``.

What gets re-extracted
    Signatures are the checker's printed types, and inferred types flow through imports: with
    ``c.ts: base(): number``, ``b.ts: mid = () => base()`` and ``a.ts: top = mid``, changing
    ``base`` to return ``string`` changes ``a.ts#top`` although ``a.ts`` does not import ``c.ts``.
    Re-extracting direct importers is therefore not enough. An update re-extracts the changed
    files plus every file that depends on one of them, transitively, through any dependency edge
    (``imports``, ``calls``, ``type_reference``, ...) of the current graph. A printed signature is
    not a complete fingerprint of a type (``() => Foo`` stays the same when ``Foo`` changes), so
    stopping where signatures did not change would be unsound.

    Resolution can change without an edge pointing at the change: an added file can satisfy an
    import that was unresolved, or shadow the file an import resolved to (``x.ts`` takes
    precedence over ``x/index.ts``). For each added file the indexer also re-extracts the
    dependents of files with the same module path and the files whose unresolved imports name it.

Full rebuilds
    Global declarations reach files without any edge, and project membership or module resolution
    may change with configuration. A full extraction runs instead when the change touches a
    ``tsconfig*.json``/``jsconfig*.json``, a ``package.json``, a lockfile, anything under
    ``node_modules``, a declaration file (``.d.ts`` and variants), or a TypeScript file that has
    no top-level ``import``/``export`` (a global script) or contains ``declare global`` /
    ``declare module`` (an augmentation), before or after the change.

Renames
    git runs with rename detection on (``-M``, its default 50 % similarity), so
    :attr:`ChangeSet.renamed` reports them; an update treats a rename as delete plus add. Against
    the working tree a rename is only seen when git tracks both sides (``git mv``); an untracked
    copy plus a deleted file come out as an add and a delete, which an update handles the same.

Every tree goes through :func:`~weave_coord.intel.extract.extract`, which applies the
hidden-asset guard to the root, the requested files and its output.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

from weave_contracts.models import SymbolIndex, Unresolved
from weave_coord.intel.extract import extract
from weave_coord.intel.graph import DEPENDENCY_KINDS, FILE_PREFIX, CodeGraph, GraphDelta
from weave_coord.intel.ownership import Ownership
from weave_coord.intel.paths import check_tree

SOURCE_SUFFIXES: Final = (".ts", ".tsx", ".mts", ".cts")
DECLARATION_SUFFIXES: Final = (".d.ts", ".d.tsx", ".d.mts", ".d.cts")
SKIPPED_DIRS: Final = frozenset({"node_modules", "dist", ".git"})  # as the extractor's listTree
LOCKFILES: Final = frozenset(
    {
        "pnpm-lock.yaml",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
    }
)
_CONFIG_RE: Final = re.compile(r"^(tsconfig|jsconfig)(\..*)?\.json$")
_MODULE_SYNTAX_RE: Final = re.compile(r"^[ \t]*(import|export)\b", re.MULTILINE)
_AUGMENTATION_RE: Final = re.compile(r"\bdeclare\s+(global\b|module\s)")
_GIT_TIMEOUT_S: Final = 60


class GitError(RuntimeError):
    """A git command failed."""


@dataclass(frozen=True)
class ChangeSet:
    """Paths changed in a tree, repository-relative POSIX, each list sorted."""

    modified: tuple[str, ...] = ()  # modified or added
    deleted: tuple[str, ...] = ()
    renamed: tuple[tuple[str, str], ...] = ()  # (old, new)
    git_s: float = 0.0  # time spent asking git

    @property
    def present(self) -> set[str]:
        """Paths that exist after the change."""
        return set(self.modified) | {new for _, new in self.renamed}

    @property
    def gone(self) -> set[str]:
        """Paths that no longer exist after the change."""
        return set(self.deleted) | {old for old, _ in self.renamed}

    @property
    def empty(self) -> bool:
        return not (self.modified or self.deleted or self.renamed)


@dataclass(frozen=True)
class Timings:
    """Seconds per phase of one update. ``git`` is copied from the :class:`ChangeSet`."""

    git: float = 0.0
    extract: float = 0.0
    apply: float = 0.0
    total: float = 0.0  # git + everything update() did


@dataclass
class UpdateResult:
    delta: GraphDelta
    full_rebuild: bool
    reason: str | None  # why a full rebuild ran
    extracted: list[str] = field(default_factory=list)  # files re-extracted (partial updates)
    removed: list[str] = field(default_factory=list)  # files dropped from the graph
    timings: Timings = field(default_factory=Timings)


# --- git -----------------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), "-c", "core.quotepath=off", *args]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} timed out in {repo}") from exc
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout


def _empty_tree(repo: Path) -> str:
    return _git(repo, "hash-object", "-t", "tree", "/dev/null").strip()


def _parse_name_status(out: str) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    modified: set[str] = set()
    deleted: set[str] = set()
    renamed: set[tuple[str, str]] = set()
    fields = out.split("\0")
    i = 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        if status[0] in "RC":
            old, new = fields[i + 1], fields[i + 2]
            i += 3
            if status[0] == "R":
                renamed.add((old, new))
            else:
                modified.add(new)
            continue
        path = fields[i + 1]
        i += 2
        if status[0] == "D":
            deleted.add(path)
        else:  # A, M, T (type change), U (unmerged)
            modified.add(path)
    return modified, deleted, renamed


def changed_paths(repo: Path, old: str | None, new: str | None) -> ChangeSet:
    """What changed in the tree at ``repo`` from commit ``old`` to commit ``new``.

    ``new=None`` compares with the working tree, untracked files included and ignored ones
    excluded. ``old=None`` compares with the empty tree (every file is added). Paths are relative
    to ``repo``, which may be a subdirectory of the repository; changes outside it are left out.
    """
    start = time.perf_counter()
    base = old if old is not None else _empty_tree(repo)
    diff = ["diff", "--name-status", "-z", "-M", "--relative", "--no-ext-diff"]
    diff += ["--ignore-submodules", base]
    if new is not None:
        diff.append(new)
    modified, deleted, renamed = _parse_name_status(_git(repo, *diff, "--"))
    if new is None:
        untracked = _git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
        modified |= {p for p in untracked.split("\0") if p}
    return ChangeSet(
        modified=tuple(sorted(modified)),
        deleted=tuple(sorted(deleted - modified)),
        renamed=tuple(sorted(renamed)),
        git_s=time.perf_counter() - start,
    )


# --- classification ------------------------------------------------------------------------------


def is_source(path: str) -> bool:
    return path.endswith(SOURCE_SUFFIXES)


def _module_key(path: str) -> str:
    """The import specifier a source file answers to: no extension, no trailing ``/index``."""
    for suffix in (*DECLARATION_SUFFIXES, *SOURCE_SUFFIXES):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return path.removesuffix("/index") if path != "index" else ""


def _rebuild_trigger(path: str) -> str | None:
    p = PurePosixPath(path)
    if "node_modules" in p.parts:
        return "node_modules"
    if _CONFIG_RE.match(p.name):
        return "project configuration"
    if p.name == "package.json":
        return "package.json"
    if p.name in LOCKFILES:
        return "lockfile"
    if p.name.endswith(DECLARATION_SUFFIXES):
        return "declaration file"
    return None


def _global_text(text: str) -> bool:
    return _MODULE_SYNTAX_RE.search(text) is None or _AUGMENTATION_RE.search(text) is not None


def _in_tree(root: Path, rel: str) -> bool:
    """Whether the extractor lists ``rel``: a regular file, no symlink or skipped dir on the way."""
    parts = PurePosixPath(rel).parts
    if any(part in SKIPPED_DIRS for part in parts[:-1]):
        return False
    p = root
    for part in parts:
        p = p / part
        if p.is_symlink():
            return False
    return p.is_file()


# --- indexer -------------------------------------------------------------------------------------


class IncrementalIndexer:
    """Owns the code graph of one tree and updates it from :class:`ChangeSet` values."""

    def __init__(self, root: Path, ownership: Ownership) -> None:
        self.root = check_tree(root)
        self.ownership = ownership
        self.revision: str | None = None
        self._graph: CodeGraph | None = None
        self._unresolved: dict[str, list[Unresolved]] = {}

    @property
    def graph(self) -> CodeGraph:
        if self._graph is None:
            raise RuntimeError("call build() first")
        return self._graph

    def build(self, revision: str | None = None) -> CodeGraph:
        """Index the whole tree."""
        index = extract(self.root, revision=revision)
        self._graph = CodeGraph.from_index(index, self.ownership)
        self._unresolved = self._group_unresolved(index.unresolved)
        self.revision = revision
        return self._graph

    def update(self, changes: ChangeSet, *, revision: str | None = None) -> UpdateResult:
        """Bring the graph up to date with ``changes`` (the tree on disk must already have them)."""
        start = time.perf_counter()
        graph = self.graph
        present = {p for p in changes.present if _in_tree(self.root, p)}
        gone = changes.gone | (changes.present - present)

        reason = self._full_rebuild_reason(graph, present, gone)
        if reason is not None:
            t0 = time.perf_counter()
            index = extract(self.root, revision=revision)
            t1 = time.perf_counter()
            old_files = self._file_paths(graph)
            new_files = {f.path for f in index.files}
            delta = graph.apply(
                index.model_copy(update={"scope": "files"}),
                removed=sorted(old_files - new_files),
            )
            t2 = time.perf_counter()
            self._unresolved = self._group_unresolved(index.unresolved)
            self.revision = revision
            return UpdateResult(
                delta=delta,
                full_rebuild=True,
                reason=reason,
                extracted=sorted(new_files),
                removed=sorted(old_files - new_files),
                timings=self._timings(changes, start, t1 - t0, t2 - t1),
            )

        indexed = self._file_paths(graph)
        changed_src = {p for p in present if is_source(p)}
        removed = sorted(p for p in gone if p in indexed)
        shadowed, unresolved_hits = self._shadowed(graph, changed_src - indexed)
        direct = changed_src | unresolved_hits
        seeds = direct | set(removed) | shadowed
        targets = (self._dependents(graph, seeds) | direct) - set(removed)
        targets = {p for p in targets if p in changed_src or p in indexed}

        delta = GraphDelta()
        extract_s = apply_s = 0.0
        if targets or removed:
            t0 = time.perf_counter()
            if targets:
                partial = extract(self.root, files=sorted(targets), revision=revision)
            else:
                partial = self._empty_partial(revision)
            t1 = time.perf_counter()
            delta = graph.apply(partial, removed=removed)
            t2 = time.perf_counter()
            extract_s, apply_s = t1 - t0, t2 - t1
            for p in (*targets, *removed):
                self._unresolved.pop(p, None)
            self._unresolved.update(self._group_unresolved(partial.unresolved))
        self.revision = revision
        return UpdateResult(
            delta=delta,
            full_rebuild=False,
            reason=None,
            extracted=sorted(targets),
            removed=removed,
            timings=self._timings(changes, start, extract_s, apply_s),
        )

    # --- helpers ---------------------------------------------------------------------------------

    @staticmethod
    def _timings(changes: ChangeSet, start: float, extract_s: float, apply_s: float) -> Timings:
        own = time.perf_counter() - start
        return Timings(
            git=changes.git_s, extract=extract_s, apply=apply_s, total=changes.git_s + own
        )

    @staticmethod
    def _group_unresolved(records: Iterable[Unresolved]) -> dict[str, list[Unresolved]]:
        out: dict[str, list[Unresolved]] = {}
        for u in records:
            out.setdefault(u.file, []).append(u)
        return out

    @staticmethod
    def _file_paths(graph: CodeGraph) -> set[str]:
        return {
            a["path"]
            for _, a in graph.graph.nodes(data=True)
            if a["kind"] == "file" and not a["missing"]
        }

    def _full_rebuild_reason(
        self, graph: CodeGraph, present: set[str], gone: set[str]
    ) -> str | None:
        for p in sorted(present | gone):
            trigger = _rebuild_trigger(p)
            if trigger is not None:
                return f"{trigger} changed: {p}"
        for p in sorted(present):
            if is_source(p) and _global_text((self.root / p).read_text(errors="replace")):
                return f"global script or augmentation changed: {p}"
        for p in sorted(gone | present):
            if is_source(p) and self._was_global(graph, p):
                return f"global script changed or removed: {p}"
        return None

    @staticmethod
    def _was_global(graph: CodeGraph, path: str) -> bool:
        """Whether the indexed ``path`` looked like a global script: no imports, no exports.

        The graph does not keep file text, so this is a conservative test on its records (a
        module with neither imports nor exported declarations counts as global).
        """
        node = FILE_PREFIX + path
        g = graph.graph
        if node not in g or g.nodes[node]["missing"]:
            return False
        for _, target, kind in g.out_edges(node, keys=True):
            if kind == "imports":
                return False
            if kind == "contains" and g.nodes[target].get("exported"):
                return False
        return True

    def _shadowed(self, graph: CodeGraph, added: set[str]) -> tuple[set[str], set[str]]:
        """For added files: indexed files with the same module path, whose importers may now
        resolve to the added file, and files with an unresolved import that may name one."""
        if not added:
            return set(), set()
        keys = {_module_key(p) for p in added}
        names = {k.rpartition("/")[2] for k in keys}
        same_key: set[str] = set()
        for _, a in graph.graph.nodes(data=True):
            if a["kind"] == "file" and _module_key(a["path"]) in keys:
                same_key.add(a["path"])
        out: set[str] = set()
        for file, records in self._unresolved.items():
            for u in records:
                spec = u.specifier.rstrip("/")
                last = spec.rpartition("/")[2]
                for suffix in (".js", ".jsx", ".mjs", ".cjs", *SOURCE_SUFFIXES):
                    last = last.removesuffix(suffix)
                if last in names or last in ("", ".", "..", "index"):
                    out.add(file)
        return same_key, out

    @staticmethod
    def _dependents(graph: CodeGraph, seeds: Iterable[str]) -> set[str]:
        """Files that depend on any of ``seeds``, transitively, through dependency edges."""
        g = graph.graph

        def file_of(n: str) -> str | None:
            a = g.nodes[n]
            if a["kind"] == "file":
                path: str = a["path"]
                return path
            f: str | None = a.get("file")
            return f

        # File-level reverse adjacency: target file -> files whose edges point into it.
        importers: dict[str, set[str]] = {}
        for _, v, k, d in g.edges(keys=True, data=True):
            if k not in DEPENDENCY_KINDS:
                continue
            target = file_of(v)
            if target is not None and target != d["file"]:
                importers.setdefault(target, set()).add(d["file"])
        seen = set(seeds)
        queue = deque(seen)
        while queue:
            for dep in importers.get(queue.popleft(), ()):
                if dep not in seen:
                    seen.add(dep)
                    queue.append(dep)
        return seen - set(seeds)

    def _empty_partial(self, revision: str | None) -> SymbolIndex:
        return SymbolIndex.model_validate(
            {
                "schema_version": "1",
                "scope": "files",
                "revision": revision,
                "extractor": {"name": "none", "version": "0", "typescript_version": "0"},
                "projects": [],
                "files": [],
                "symbols": [],
                "edges": [],
                "unresolved": [],
            }
        )
