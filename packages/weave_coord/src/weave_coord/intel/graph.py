"""Dependency graph of files, symbols and tasks, built from a ``symbol-index``.

Nodes
    ``file:<path>``: ``kind="file"``, ``path``, ``owner``, ``sha256``, ``missing``.
    ``<path>#<qualified name>``: ``kind`` (the symbol kind), ``file``, ``name``,
    ``qualified_name``, ``start_line``, ``end_line``, ``exported``, ``signature_hash``,
    ``owner``, ``missing``.
    ``task:<subtask id>``: ``kind="task"``, ``owner`` (the subtask id), ``missing=False``.
    ``external:<module>#<name>``: ``kind="external"``, ``owner=None``, ``missing=False``.

Edges (``MultiDiGraph``, key = edge kind)
    Index edges keep ``kind``, ``file``, ``line``. Repeated edges with the same source, target and
    kind (two calls on different lines) collapse into one with the smallest line.
    ``contains``: file -> each of its symbols. ``owns``: task -> each file it owns. Both carry the
    file's path in ``file`` and ``line=None``.

Placeholders
    An edge may point at a symbol or file no indexed file declares: a removed or renamed export
    that another file still uses. The target is then a node with ``missing=True`` whose attributes
    depend on its id only (``kind="unknown"`` for symbols), so an incremental build equals a full
    rebuild. A placeholder or external node without edges is dropped.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import networkx as nx

from weave_contracts.models import SymbolIndex
from weave_coord.intel.ownership import Ownership

DEPENDENCY_KINDS: Final = frozenset(
    {"calls", "references", "imports", "extends", "implements", "type_reference"}
)
FILE_PREFIX: Final = "file:"
TASK_PREFIX: Final = "task:"
EXTERNAL_PREFIX: Final = "external:"
JSON_FORMAT: Final = 1

Attrs = dict[str, Any]
EdgeId = tuple[str, str, str]  # (source, target, kind)


@dataclass(frozen=True, order=True)
class CrossOwnerEdge:
    source: str
    target: str
    kind: str
    file: str
    line: int
    source_owner: str
    target_owner: str


@dataclass
class GraphDelta:
    """What one :meth:`CodeGraph.apply` changed. Lists are sorted."""

    added_symbols: list[str] = field(default_factory=list)
    removed_symbols: list[str] = field(default_factory=list)
    changed_symbols: list[str] = field(default_factory=list)  # signature_hash differs
    added_edges: list[EdgeId] = field(default_factory=list)  # dependency edges only
    removed_edges: list[EdgeId] = field(default_factory=list)
    new_missing: list[str] = field(default_factory=list)  # nodes that became placeholders
    restored: list[str] = field(default_factory=list)  # placeholders declared again

    @property
    def empty(self) -> bool:
        return not any(
            (
                self.added_symbols,
                self.removed_symbols,
                self.changed_symbols,
                self.added_edges,
                self.removed_edges,
                self.new_missing,
                self.restored,
            )
        )


def file_node(path: str) -> str:
    return FILE_PREFIX + path


def task_node(subtask: str) -> str:
    return TASK_PREFIX + subtask


def _is_symbol(attrs: Mapping[str, Any]) -> bool:
    return attrs["kind"] not in ("file", "task", "external")


class CodeGraph:
    """Symbols, files and tasks of one tree, with the queries the coordination engine needs."""

    def __init__(self, ownership: Ownership) -> None:
        self.ownership = ownership
        self.graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
        for subtask in ownership.subtasks:
            self.graph.add_node(task_node(subtask), kind="task", owner=subtask, missing=False)

    # --- construction --------------------------------------------------------------------------

    @classmethod
    def from_index(cls, index: SymbolIndex, ownership: Ownership) -> CodeGraph:
        if index.scope != "full":
            raise ValueError(f"from_index needs a full index, got scope {index.scope!r}")
        g = cls(ownership)
        g._apply(index, ())
        return g

    def apply(self, partial: SymbolIndex, *, removed: Sequence[str] = ()) -> GraphDelta:
        """Replace the files listed in ``partial`` and drop the ``removed`` paths.

        For each such file its symbols and every edge whose ``file`` is that path go; the
        partial's records come in. Edges from other files into symbols that no longer exist stay,
        and their targets become placeholders (``missing=True``).
        """
        if partial.scope != "files":
            raise ValueError(f"apply needs a partial index (scope 'files'), got {partial.scope!r}")
        return self._apply(partial, removed)

    def _apply(self, index: SymbolIndex, removed: Sequence[str]) -> GraphDelta:
        listed = [f.path for f in index.files]
        clash = set(listed) & set(removed)
        if clash:
            raise ValueError(f"paths both listed and removed: {sorted(clash)}")
        if len(set(listed)) != len(listed):
            raise ValueError("a file is listed twice in the index")
        affected = set(listed) | set(removed)
        stray = {r.file for r in index.symbols} | {r.file for r in index.edges}
        stray -= set(listed)
        if stray:
            raise ValueError(f"records in files the index does not list: {sorted(stray)}")
        ids = [s.id for s in index.symbols]
        if len(set(ids)) != len(ids):
            raise ValueError("a symbol id is declared twice in the index")

        g = self.graph
        touched: set[str] = set()
        before_missing = set(self.missing_targets())

        # Old state of the affected files.
        old_syms: dict[str, Attrs] = {}
        old_defined: set[str] = set()
        for n, a in g.nodes(data=True):
            if a["missing"]:
                continue
            if a["kind"] == "file" and a["path"] in affected:
                old_defined.add(n)
            elif _is_symbol(a) and a["file"] in affected:
                old_defined.add(n)
                old_syms[n] = dict(a)
        old_edges: set[EdgeId] = set()
        doomed = [
            (u, v, k) for u, v, k, d in g.edges(keys=True, data=True) if d.get("file") in affected
        ]
        for u, v, k in doomed:
            if k in DEPENDENCY_KINDS:
                old_edges.add((u, v, k))
            g.remove_edge(u, v, k)
            touched |= {u, v}
        for n in old_defined:
            g.nodes[n]["missing"] = True
        touched |= old_defined

        # New records.
        for f in index.files:
            fid = file_node(f.path)
            owner = self.ownership.owner_of(f.path)
            self._set_node(
                fid, kind="file", path=f.path, owner=owner, sha256=f.sha256, missing=False
            )
            if owner is not None:
                g.add_edge(task_node(owner), fid, key="owns", kind="owns", file=f.path, line=None)
            touched.add(fid)
        for s in index.symbols:
            self._set_node(
                s.id,
                kind=s.kind,
                file=s.file,
                name=s.name,
                qualified_name=s.qualified_name,
                start_line=s.start_line,
                end_line=s.end_line,
                exported=s.exported,
                signature_hash=s.signature_hash,
                owner=self.ownership.owner_of(s.file),
                missing=False,
            )
            g.add_edge(
                file_node(s.file), s.id, key="contains", kind="contains", file=s.file, line=None
            )
            touched.add(s.id)
        new_edges: set[EdgeId] = set()
        for e in index.edges:
            for n in (e.source, e.target):
                if n not in g:
                    g.add_node(n, missing=True, kind="unknown")
                touched.add(n)
            data = g.get_edge_data(e.source, e.target, e.kind)
            if data is None or e.line < data["line"]:
                g.add_edge(e.source, e.target, key=e.kind, kind=e.kind, file=e.file, line=e.line)
            new_edges.add((e.source, e.target, e.kind))

        # Undeclared nodes become placeholders or go.
        for n in touched:
            a = g.nodes[n]
            if a["kind"] == "task":
                continue
            if g.degree(n) == 0 and (a["missing"] or a["kind"] == "external"):
                g.remove_node(n)
            elif n.startswith(EXTERNAL_PREFIX):
                self._set_node(n, **self._external_attrs(n))
            elif a["missing"]:
                self._set_node(n, **self._placeholder_attrs(n))

        new_syms = {n: a for n in touched if n in g for a in [g.nodes[n]] if _is_symbol(a)}
        # Only the replaced files' own symbols can be added, removed or changed. Edge targets in
        # other files are touched too, but nothing about them changed.
        new_syms = {n: a for n, a in new_syms.items() if not a["missing"] and a["file"] in affected}
        now_missing = set(self.missing_targets())
        return GraphDelta(
            added_symbols=sorted(new_syms.keys() - old_syms.keys()),
            removed_symbols=sorted(old_syms.keys() - new_syms.keys()),
            changed_symbols=sorted(
                n
                for n in new_syms.keys() & old_syms.keys()
                if new_syms[n]["signature_hash"] != old_syms[n]["signature_hash"]
            ),
            added_edges=sorted(new_edges - old_edges),
            removed_edges=sorted(old_edges - new_edges),
            new_missing=sorted(now_missing - before_missing),
            restored=sorted(n for n in before_missing - now_missing if n in g),
        )

    def _set_node(self, n: str, **attrs: Any) -> None:
        if n in self.graph:
            self.graph.nodes[n].clear()
            self.graph.nodes[n].update(attrs)
        else:
            self.graph.add_node(n, **attrs)

    def _external_attrs(self, n: str) -> Attrs:
        module, _, name = n.removeprefix(EXTERNAL_PREFIX).rpartition("#")
        return {
            "kind": "external",
            "module": module or None,
            "name": name,
            "owner": None,
            "missing": False,
        }

    def _placeholder_attrs(self, n: str) -> Attrs:
        if n.startswith(FILE_PREFIX):
            path = n.removeprefix(FILE_PREFIX)
            return {
                "kind": "file",
                "path": path,
                "owner": self.ownership.owner_of(path),
                "sha256": None,
                "missing": True,
            }
        path, sep, qualified = n.partition("#")
        return {
            "kind": "unknown",
            "file": path if sep else None,
            "name": qualified.rpartition(".")[2] if sep else n,
            "qualified_name": qualified if sep else None,
            "start_line": None,
            "end_line": None,
            "exported": None,
            "signature_hash": None,
            "owner": self.ownership.owner_of(path) if sep else None,
            "missing": True,
        }

    # --- queries -------------------------------------------------------------------------------

    def _walk(self, start: str, depth: int | None, *, reverse: bool) -> set[str]:
        if start not in self.graph:
            raise KeyError(start)
        if depth is not None and depth < 0:
            raise ValueError("depth must be >= 0")
        g = self.graph
        seen = {start}
        queue: deque[tuple[str, int]] = deque([(start, 0)])
        while queue:
            n, d = queue.popleft()
            if depth is not None and d >= depth:
                continue
            edges = g.in_edges(n, keys=True) if reverse else g.out_edges(n, keys=True)
            for u, v, k in edges:
                nxt = u if reverse else v
                if k in DEPENDENCY_KINDS and nxt not in seen:
                    seen.add(nxt)
                    queue.append((nxt, d + 1))
        seen.discard(start)
        return seen

    def dependents(self, node_id: str, *, depth: int | None = None) -> set[str]:
        """Nodes that depend on ``node_id`` within ``depth`` dependency edges (all if ``None``)."""
        return self._walk(node_id, depth, reverse=True)

    def dependencies(self, node_id: str, *, depth: int | None = None) -> set[str]:
        """Nodes ``node_id`` depends on within ``depth`` dependency edges (all if ``None``)."""
        return self._walk(node_id, depth, reverse=False)

    def owner(self, node_id: str) -> str | None:
        owner: str | None = self.graph.nodes[node_id]["owner"]
        return owner

    def _dependency_edges(self) -> list[tuple[str, str, str, Attrs]]:
        return sorted(
            (u, v, k, d) for u, v, k, d in self.graph.edges(keys=True, data=True)
            if k in DEPENDENCY_KINDS
        )  # fmt: skip

    def cross_owner_edges(self) -> list[CrossOwnerEdge]:
        """Dependency edges whose endpoints have different, non-null owners."""
        out = []
        for u, v, k, d in self._dependency_edges():
            ou, ov = self.owner(u), self.owner(v)
            if ou is not None and ov is not None and ou != ov:
                out.append(CrossOwnerEdge(u, v, k, d["file"], d["line"], ou, ov))
        return out

    def impacted_owners(
        self, changed: Iterable[str], *, depth: int | None = None
    ) -> dict[str, set[str]]:
        """For changed symbols: owner -> its nodes depending on them, owners other than the
        changed symbol's own. Ids not in the graph (removed, unreferenced) are ignored."""
        out: dict[str, set[str]] = {}
        for c in changed:
            if c not in self.graph:
                continue
            own = self.owner(c)
            for d in self.dependents(c, depth=depth):
                od = self.owner(d)
                if od is not None and od != own:
                    out.setdefault(od, set()).add(d)
        return out

    def missing_targets(self) -> list[str]:
        return sorted(n for n, a in self.graph.nodes(data=True) if a["missing"])

    # --- comparison and storage ----------------------------------------------------------------

    def _canonical(self) -> tuple[list[Attrs], list[Attrs]]:
        nodes = [{"id": n, **dict(sorted(a.items()))} for n, a in sorted(self.graph.nodes.items())]
        edges = [
            {"source": u, "target": v, "key": k, **dict(sorted(d.items()))}
            for u, v, k, d in sorted(
                (u, v, k, d) for u, v, k, d in self.graph.edges(keys=True, data=True)
            )
        ]
        return nodes, edges

    def equivalent(self, other: CodeGraph) -> bool:
        """Same nodes and edges with the same attributes."""
        return self._canonical() == other._canonical()

    def to_json(self) -> str:
        """Deterministic node-link JSON, readable by :meth:`from_json` and
        ``networkx.node_link_graph(data, edges="edges")``."""
        nodes, edges = self._canonical()
        data = {
            "directed": True,
            "multigraph": True,
            "graph": {
                "format": JSON_FORMAT,
                "ownership": list(self.ownership.to_mapping().items()),
            },
            "nodes": nodes,
            "edges": edges,
        }
        return json.dumps(data, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> CodeGraph:
        data = json.loads(text)
        if data.get("graph", {}).get("format") != JSON_FORMAT:
            raise ValueError("not a CodeGraph JSON document of a known format")
        g = cls(Ownership((t, globs) for t, globs in data["graph"]["ownership"]))
        for node in data["nodes"]:
            attrs = dict(node)
            g._set_node(attrs.pop("id"), **attrs)
        for edge in data["edges"]:
            attrs = dict(edge)
            u, v, k = attrs.pop("source"), attrs.pop("target"), attrs.pop("key")
            g.graph.add_edge(u, v, key=k, **attrs)
        return g
