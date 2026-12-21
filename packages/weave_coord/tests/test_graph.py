from __future__ import annotations

import json
import random
from collections.abc import Iterable
from pathlib import Path

import networkx as nx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from weave_contracts.models import CodeEdge, CodeSymbol, SourceFile, SymbolIndex
from weave_contracts.schemas import validate
from weave_coord.intel.graph import CodeGraph, CrossOwnerEdge, file_node, task_node
from weave_coord.intel.ownership import Ownership

FIXTURE = Path(__file__).parent / "fixtures" / "graph" / "two_services.json"
P = "services/payment-service/src/"
E = "services/event-delivery/src/"
ORD = "services/order-service/src/"
REFUND, LEDGER, PUBLISH, CLIENT = (
    P + "refund.ts",
    P + "ledger.ts",
    E + "publish.ts",
    ORD + "client.ts",
)
S_REFUND = REFUND + "#refund"
S_RUN = REFUND + "#RefundService.run"
S_SERVICE = REFUND + "#RefundService"
S_POST = LEDGER + "#postEntry"
S_PUBLISH = PUBLISH + "#publish"
S_EVENT = PUBLISH + "#Event"
S_ENCODE = PUBLISH + "#encode"
S_CANCEL = CLIENT + "#cancelOrder"
EXT_UUID = "external:node:crypto#randomUUID"

OWN = Ownership.from_globs(
    {
        "payment": ["services/payment-service/**"],
        "inventory": ["services/inventory-service/**"],
        "events": ["services/event-delivery/**"],
    }
)


def full_index() -> SymbolIndex:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    validate("symbol-index", data)
    return SymbolIndex.model_validate(data)


def sha(c: str) -> str:
    return "sha256:" + c * 64


def subset(index: SymbolIndex, paths: Iterable[str], scope: str = "files") -> SymbolIndex:
    keep = set(paths)
    return index.model_copy(
        update={
            "scope": scope,
            "files": [f for f in index.files if f.path in keep],
            "symbols": [s for s in index.symbols if s.file in keep],
            "edges": [e for e in index.edges if e.file in keep],
        }
    )


def without_symbol(index: SymbolIndex, symbol_id: str) -> SymbolIndex:
    return index.model_copy(
        update={
            "symbols": [s for s in index.symbols if s.id != symbol_id],
            "edges": [e for e in index.edges if symbol_id not in (e.source, e.target)],
        }
    )


def renamed(index: SymbolIndex, old: str, new: str) -> SymbolIndex:
    """Rename a symbol in its file and update every reference to it."""

    def sym(s: CodeSymbol) -> CodeSymbol:
        if s.id != old:
            return s
        q = new.partition("#")[2]
        return s.model_copy(update={"id": new, "name": q, "qualified_name": q})

    def edge(e: CodeEdge) -> CodeEdge:
        return e.model_copy(
            update={
                "source": new if e.source == old else e.source,
                "target": new if e.target == old else e.target,
            }
        )

    return index.model_copy(
        update={
            "symbols": [sym(s) for s in index.symbols],
            "edges": [edge(e) for e in index.edges],
        }
    )


@pytest.fixture
def graph() -> CodeGraph:
    return CodeGraph.from_index(full_index(), OWN)


# --- from_index ----------------------------------------------------------------------------------


def test_from_index_nodes(graph: CodeGraph) -> None:
    g = graph.graph
    assert g.nodes[file_node(REFUND)] == {
        "kind": "file",
        "path": REFUND,
        "owner": "payment",
        "sha256": sha("3"),
        "missing": False,
    }
    pub = g.nodes[S_PUBLISH]
    assert pub["kind"] == "function"
    assert pub["file"] == PUBLISH
    assert pub["name"] == "publish"
    assert pub["exported"] is True
    assert pub["signature_hash"] == sha("b")
    assert pub["owner"] == "events"
    assert pub["missing"] is False
    assert g.nodes[S_RUN]["name"] == "run"
    assert g.nodes[S_SERVICE]["signature_hash"] is None
    assert g.nodes[S_CANCEL]["owner"] is None
    assert {n for n in g if n.startswith("task:")} == {
        task_node(t) for t in ("payment", "inventory", "events")
    }
    assert g.nodes[task_node("events")] == {"kind": "task", "owner": "events", "missing": False}
    assert graph.missing_targets() == []


def test_from_index_edges(graph: CodeGraph) -> None:
    g = graph.graph
    assert g.has_edge(file_node(PUBLISH), S_PUBLISH, "contains")
    assert g.has_edge(task_node("payment"), file_node(REFUND), "owns")
    assert g.has_edge(task_node("payment"), file_node(LEDGER), "owns")
    assert not g.has_edge(task_node("inventory"), file_node(REFUND), "owns")
    assert not any(k == "owns" for _, _, k in g.in_edges(file_node(CLIENT), keys=True))
    assert g.edges[file_node(REFUND), file_node(PUBLISH), "imports"] == {
        "kind": "imports",
        "file": REFUND,
        "line": 1,
    }
    # Two calls refund -> publish (lines 11 and 9) collapse into one edge at the first line.
    assert g.number_of_edges(S_REFUND, S_PUBLISH) == 1
    assert g.edges[S_REFUND, S_PUBLISH, "calls"]["line"] == 9
    assert g.has_edge(S_REFUND, S_EVENT, "type_reference")


def test_scopes_are_checked(graph: CodeGraph) -> None:
    with pytest.raises(ValueError, match="full index"):
        CodeGraph.from_index(subset(full_index(), [REFUND]), OWN)
    with pytest.raises(ValueError, match="partial index"):
        graph.apply(full_index())


def test_apply_rejects_inconsistent_partials(graph: CodeGraph) -> None:
    p = subset(full_index(), [REFUND])
    stray = p.model_copy(update={"files": []})
    with pytest.raises(ValueError, match="does not list"):
        graph.apply(stray)
    with pytest.raises(ValueError, match="listed and removed"):
        graph.apply(p, removed=[REFUND])


def test_external_nodes(graph: CodeGraph) -> None:
    assert graph.graph.nodes[EXT_UUID] == {
        "kind": "external",
        "module": "node:crypto",
        "name": "randomUUID",
        "owner": None,
        "missing": False,
    }
    assert graph.owner(EXT_UUID) is None
    assert EXT_UUID in graph.dependencies(S_PUBLISH, depth=1)
    assert graph.dependents(EXT_UUID) == {S_PUBLISH, S_REFUND, S_RUN, S_CANCEL}


# --- queries -------------------------------------------------------------------------------------


def test_dependents_with_depth(graph: CodeGraph) -> None:
    assert graph.dependents(S_PUBLISH) == {S_REFUND, S_RUN, S_CANCEL}
    assert graph.dependents(S_PUBLISH, depth=1) == {S_REFUND}
    assert graph.dependents(S_PUBLISH, depth=0) == set()
    assert graph.dependents(S_EVENT, depth=1) == {S_REFUND, S_ENCODE}
    assert graph.dependents(file_node(PUBLISH)) == {file_node(REFUND), file_node(CLIENT)}
    with pytest.raises(KeyError):
        graph.dependents("nope#x")
    with pytest.raises(ValueError):
        graph.dependents(S_PUBLISH, depth=-1)


def test_dependencies_with_depth(graph: CodeGraph) -> None:
    assert graph.dependencies(S_RUN, depth=1) == {S_REFUND}
    assert graph.dependencies(S_RUN) == {S_REFUND, S_POST, S_PUBLISH, S_EVENT, S_ENCODE, EXT_UUID}
    # contains/owns are structure, not dependencies.
    assert graph.dependencies(file_node(REFUND)) == {file_node(PUBLISH), file_node(LEDGER)}
    assert graph.dependencies(task_node("payment")) == set()


def test_owner(graph: CodeGraph) -> None:
    assert graph.owner(S_REFUND) == "payment"
    assert graph.owner(file_node(PUBLISH)) == "events"
    assert graph.owner(task_node("inventory")) == "inventory"
    assert graph.owner(S_CANCEL) is None


def test_cross_owner_edges(graph: CodeGraph) -> None:
    assert graph.cross_owner_edges() == [
        CrossOwnerEdge(
            file_node(REFUND), file_node(PUBLISH), "imports", REFUND, 1, "payment", "events"
        ),
        CrossOwnerEdge(S_REFUND, S_EVENT, "type_reference", REFUND, 5, "payment", "events"),
        CrossOwnerEdge(S_REFUND, S_PUBLISH, "calls", REFUND, 9, "payment", "events"),
    ]


def test_impacted_owners(graph: CodeGraph) -> None:
    assert graph.impacted_owners([S_PUBLISH]) == {"payment": {S_REFUND, S_RUN}}
    assert graph.impacted_owners([S_PUBLISH], depth=1) == {"payment": {S_REFUND}}
    assert graph.impacted_owners([S_EVENT, S_ENCODE]) == {"payment": {S_REFUND, S_RUN}}
    # The order-service caller is unowned; payment-internal dependents are not "other" owners.
    assert graph.impacted_owners([S_REFUND]) == {}
    assert graph.impacted_owners(["gone.ts#x"]) == {}


# --- apply ---------------------------------------------------------------------------------------


def test_apply_changed_signature(graph: CodeGraph) -> None:
    full = full_index()
    p = subset(full, [PUBLISH])
    p.symbols = [
        s.model_copy(update={"signature": "(e: Event, retries: number) => Promise<void>"})
        if s.id != S_PUBLISH
        else s.model_copy(update={"signature_hash": sha("9")})
        for s in p.symbols
    ]
    delta = graph.apply(p)
    assert delta.changed_symbols == [S_PUBLISH]
    assert delta.added_symbols == delta.removed_symbols == []
    assert delta.added_edges == delta.removed_edges == []
    assert graph.graph.nodes[S_PUBLISH]["signature_hash"] == sha("9")
    assert graph.impacted_owners(delta.changed_symbols) == {"payment": {S_REFUND, S_RUN}}


def test_apply_added_symbol(graph: CodeGraph) -> None:
    p = subset(full_index(), [PUBLISH])
    new = PUBLISH + "#publishBatch"
    p.symbols.append(
        CodeSymbol(
            id=new,
            kind="function",
            name="publishBatch",
            qualified_name="publishBatch",
            file=PUBLISH,
            start_line=20,
            end_line=24,
            exported=True,
            signature="(events: Event[]) => Promise<void>",
            signature_hash=sha("7"),
        )
    )
    p.edges.append(CodeEdge(source=new, target=S_PUBLISH, kind="calls", file=PUBLISH, line=22))
    delta = graph.apply(p)
    assert delta.added_symbols == [new]
    assert delta.added_edges == [(new, S_PUBLISH, "calls")]
    assert delta.changed_symbols == delta.removed_symbols == []
    assert delta.removed_edges == []
    assert graph.graph.nodes[new]["owner"] == "events"
    assert graph.graph.has_edge(file_node(PUBLISH), new, "contains")
    assert graph.dependents(S_PUBLISH, depth=1) == {S_REFUND, new}


def test_apply_removed_export_still_referenced_then_readded(graph: CodeGraph) -> None:
    full = full_index()
    delta = graph.apply(subset(without_symbol(full, S_PUBLISH), [PUBLISH]))
    assert delta.removed_symbols == [S_PUBLISH]
    assert delta.new_missing == [S_PUBLISH]
    assert sorted(delta.removed_edges) == [
        (S_PUBLISH, EXT_UUID, "calls"),
        (S_PUBLISH, S_ENCODE, "calls"),
    ]
    assert graph.missing_targets() == [S_PUBLISH]
    node = graph.graph.nodes[S_PUBLISH]
    assert node["missing"] is True
    assert node["kind"] == "unknown"
    assert node["owner"] == "events"
    assert node["file"] == PUBLISH
    assert not graph.graph.has_edge(file_node(PUBLISH), S_PUBLISH, "contains")
    # The call from payment-service survives and still crosses owners.
    assert graph.graph.has_edge(S_REFUND, S_PUBLISH, "calls")
    assert any(e.target == S_PUBLISH for e in graph.cross_owner_edges())
    assert graph.impacted_owners(delta.removed_symbols) == {"payment": {S_REFUND, S_RUN}}
    # The external node was only used by publish; it goes.
    assert EXT_UUID not in graph.graph

    delta = graph.apply(subset(full, [PUBLISH]))
    assert delta.added_symbols == [S_PUBLISH]
    assert delta.restored == [S_PUBLISH]
    assert graph.missing_targets() == []
    assert graph.graph.nodes[S_PUBLISH]["missing"] is False
    assert graph.equivalent(CodeGraph.from_index(full, OWN))


def test_apply_removed_file(graph: CodeGraph) -> None:
    full = full_index()
    empty = subset(full, [])
    delta = graph.apply(empty, removed=[PUBLISH])
    assert delta.removed_symbols == sorted([S_PUBLISH, S_EVENT, S_ENCODE])
    # Used from refund.ts: placeholders. encode was only used inside publish.ts: gone.
    assert graph.missing_targets() == sorted([file_node(PUBLISH), S_PUBLISH, S_EVENT])
    assert delta.new_missing == graph.missing_targets()
    assert S_ENCODE not in graph.graph
    fnode = graph.graph.nodes[file_node(PUBLISH)]
    assert fnode["missing"] is True
    assert fnode["sha256"] is None
    assert fnode["owner"] == "events"
    assert not graph.graph.has_edge(task_node("events"), file_node(PUBLISH), "owns")
    rebuilt = CodeGraph.from_index(subset(full, [LEDGER, REFUND, CLIENT], scope="full"), OWN)
    assert graph.equivalent(rebuilt)


def test_apply_unreferenced_removal_leaves_no_placeholder(graph: CodeGraph) -> None:
    full = full_index()
    delta = graph.apply(subset(full, []), removed=[CLIENT])
    assert delta.removed_symbols == [S_CANCEL]
    assert delta.new_missing == []
    assert file_node(CLIENT) not in graph.graph
    assert graph.missing_targets() == []


# --- incremental == full rebuild -----------------------------------------------------------------


@settings(max_examples=50, deadline=None)
@given(st.randoms(use_true_random=False))
def test_partials_for_every_file_reproduce_from_index(rnd: random.Random) -> None:
    full = full_index()
    paths = [f.path for f in full.files]
    rnd.shuffle(paths)
    g = CodeGraph.from_index(subset(full, [], scope="full"), OWN)
    i = 0
    while i < len(paths):
        n = rnd.randint(1, len(paths) - i)
        g.apply(subset(full, paths[i : i + n]))
        i += n
    assert g.equivalent(CodeGraph.from_index(full, OWN))


@settings(max_examples=50, deadline=None)
@given(st.randoms(use_true_random=False))
def test_partials_move_one_full_index_to_another(rnd: random.Random) -> None:
    base = full_index()
    # Target: publish renamed (callers updated), a new file added, client.ts deleted.
    target = renamed(base, S_PUBLISH, PUBLISH + "#emit")
    added = P + "audit.ts"
    target = target.model_copy(
        update={
            "files": [
                *(f for f in target.files if f.path != CLIENT),
                SourceFile(path=added, sha256=sha("5"), project=None, parse_errors=[]),
            ],
            "symbols": [s for s in target.symbols if s.file != CLIENT],
            "edges": [
                *(e for e in target.edges if e.file != CLIENT),
                CodeEdge(source="file:" + added, target="file:" + PUBLISH, kind="imports",
                         file=added, line=1),
            ],
        }
    )  # fmt: skip
    g = CodeGraph.from_index(base, OWN)
    steps: list[tuple[list[str], list[str]]] = [([p], []) for p in (PUBLISH, REFUND, added)]
    steps.append(([], [CLIENT]))
    rnd.shuffle(steps)
    for listed, removed in steps:
        g.apply(subset(target, listed), removed=removed)
    assert g.equivalent(CodeGraph.from_index(target, OWN))
    assert g.missing_targets() == []


def test_equivalent_detects_differences(graph: CodeGraph) -> None:
    other = CodeGraph.from_index(full_index(), OWN)
    assert graph.equivalent(other)
    other.graph.nodes[S_PUBLISH]["signature_hash"] = sha("0")
    assert not graph.equivalent(other)


# --- JSON ----------------------------------------------------------------------------------------


def test_json_round_trip(graph: CodeGraph) -> None:
    graph.apply(subset(without_symbol(full_index(), S_PUBLISH), [PUBLISH]))
    text = graph.to_json()
    back = CodeGraph.from_json(text)
    assert back.equivalent(graph)
    assert back.to_json() == text
    assert back.ownership == OWN
    assert back.missing_targets() == [S_PUBLISH]
    # Still usable incrementally after loading.
    back.apply(subset(full_index(), [PUBLISH]))
    assert back.equivalent(CodeGraph.from_index(full_index(), OWN))


def test_json_is_deterministic() -> None:
    full = full_index()
    shuffled = full.model_copy(
        update={
            "files": list(reversed(full.files)),
            "symbols": list(reversed(full.symbols)),
            "edges": list(reversed(full.edges)),
        }
    )
    a = CodeGraph.from_index(full, OWN).to_json()
    b = CodeGraph.from_index(shuffled, OWN).to_json()
    assert a == b


def test_json_is_node_link(graph: CodeGraph) -> None:
    data = json.loads(graph.to_json())
    g2 = nx.node_link_graph(data, edges="edges")
    assert set(g2.nodes) == set(graph.graph.nodes)
    assert g2.number_of_edges() == graph.graph.number_of_edges()
    with pytest.raises(ValueError):
        CodeGraph.from_json(json.dumps({"graph": {}}))


def test_reapplying_an_unchanged_file_reports_no_change(graph: CodeGraph) -> None:
    """REFUND calls into another file. Its edges are rebuilt, but nothing changed: found when
    re-applying real extractor output for payments-v1 reported the callee as added."""
    before = CodeGraph.from_json(graph.to_json())
    for path in sorted({f.path for f in full_index().files}):
        delta = graph.apply(subset(full_index(), [path]))
        assert delta.empty, (path, delta)
    assert graph.equivalent(before)
