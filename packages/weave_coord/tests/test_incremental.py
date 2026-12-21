"""Incremental graph updates from git changes.

Each scripted edit is followed by a check that the updated graph equals a full rebuild. Tests that
run Node follow test_extract.py: skipped when Node or the built extractor is missing, an error
under ``WEAVE_REQUIRE_EXTRACTOR=1``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from weave_coord.intel.extract import EXTRACTOR_DIR, extract
from weave_coord.intel.graph import CodeGraph
from weave_coord.intel.incremental import (
    ChangeSet,
    IncrementalIndexer,
    UpdateResult,
    changed_paths,
)
from weave_coord.intel.ownership import Ownership
from weave_coord.intel.paths import HiddenAssetError

BUILT_CLI = EXTRACTOR_DIR / "dist" / "cli.js"
OWNERSHIP = Ownership.from_globs(
    {
        "orders": ["services/orders/**"],
        "payments": ["services/payments/**"],
        "shared": ["shared/**"],
    }
)


def _require(available: bool, what: str) -> None:
    if available:
        return
    if os.environ.get("WEAVE_REQUIRE_EXTRACTOR") == "1":
        pytest.fail(f"WEAVE_REQUIRE_EXTRACTOR=1 but {what}")
    pytest.skip(what)


@pytest.fixture
def built() -> Path:
    _require(shutil.which("node") is not None, "Node.js is not on PATH")
    _require(BUILT_CLI.is_file(), f"the extractor is not built ({BUILT_CLI})")
    return BUILT_CLI


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
    ).stdout.strip()


def _commit(repo: Path, message: str = "edit") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _tsconfig(*include: str) -> str:
    return json.dumps(
        {"compilerOptions": {"strict": True, "module": "commonjs"}, "include": list(include)}
    )


FILES = {
    "shared/types.ts": (
        "export interface Money {\n  amount: number;\n  currency: string;\n}\n"
        "export type Id = string;\n"
    ),
    "shared/util.ts": (
        "import { Money } from './types';\n\n"
        "export function add(a: Money, b: Money): Money {\n"
        "  return { amount: a.amount + b.amount, currency: a.currency };\n}\n"
    ),
    "services/orders/tsconfig.json": _tsconfig("src/**/*.ts", "../../shared/**/*.ts"),
    "services/orders/src/order.ts": (
        "import { add } from '../../../shared/util';\n\n"
        "export const total = (xs: Parameters<typeof add>[0][]) => xs.reduce(add).amount;\n"
    ),
    "services/orders/src/index.ts": (
        "import { total } from './order';\n\nexport const run = total;\n"
    ),
    "services/payments/tsconfig.json": _tsconfig("src/**/*.ts", "../../shared/**/*.ts"),
    "services/payments/src/pay.ts": (
        "import { Id, Money } from '../../../shared/types';\nimport { fmt } from './lib';\n\n"
        "export function charge(id: Id, m: Money) {\n  return fmt(id) + m.amount;\n}\n"
    ),
    "services/payments/src/lib/index.ts": "export function fmt(s: string): string {\n"
    "  return s;\n}\n",
    "README.md": "# demo\n",
    ".gitignore": "ignored.ts\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    for rel, text in FILES.items():
        _write(root, rel, text)
    _commit(root, "start")
    return root


def _full(root: Path) -> CodeGraph:
    return CodeGraph.from_index(extract(root), OWNERSHIP)


def _step(indexer: IncrementalIndexer, root: Path, *, commit: bool = True) -> UpdateResult:
    """Apply the change on disk since the indexer's revision; check it against a full rebuild."""
    old = indexer.revision
    new = _commit(root) if commit else None
    result = indexer.update(changed_paths(root, old, new), revision=new or old)
    assert indexer.graph.equivalent(_full(root)), result
    return result


def _start(root: Path) -> IncrementalIndexer:
    indexer = IncrementalIndexer(root, OWNERSHIP)
    indexer.build(_git(root, "rev-parse", "HEAD"))
    return indexer


def _signature(g: CodeGraph, node: str) -> str | None:
    sig: str | None = g.graph.nodes[node]["signature_hash"]
    return sig


# --- changed_paths (git only) --------------------------------------------------------------------


def test_changed_paths_between_commits_and_the_working_tree(repo: Path) -> None:
    c0 = _git(repo, "rev-parse", "HEAD")
    _write(repo, "shared/types.ts", FILES["shared/types.ts"] + "export type X = 1;\n")
    _git(repo, "mv", "shared/util.ts", "shared/math.ts")
    (repo / "README.md").unlink()
    _write(repo, "services/orders/src/new file.ts", "export const n = 1;\n")
    c1 = _commit(repo)
    cs = changed_paths(repo, c0, c1)
    assert cs.modified == ("services/orders/src/new file.ts", "shared/types.ts")
    assert cs.deleted == ("README.md",)
    assert cs.renamed == (("shared/util.ts", "shared/math.ts"),)
    assert cs.present == {"services/orders/src/new file.ts", "shared/types.ts", "shared/math.ts"}
    assert cs.gone == {"README.md", "shared/util.ts"}
    assert cs.git_s > 0

    # Working tree: tracked edits, untracked files, but no ignored ones.
    _write(repo, "shared/math.ts", "export const m = 2;\n")
    _write(repo, "untracked.ts", "export const u = 1;\n")
    _write(repo, "ignored.ts", "export const i = 1;\n")
    (repo / "shared/types.ts").unlink()
    cs = changed_paths(repo, c1, None)
    assert cs.modified == ("shared/math.ts", "untracked.ts")
    assert cs.deleted == ("shared/types.ts",)
    assert cs.renamed == ()
    assert changed_paths(repo, c1, c1).empty

    # From the empty tree every tracked file is added; paths are relative to a subdirectory.
    assert "shared/types.ts" in changed_paths(repo, None, c1).modified
    sub = changed_paths(repo / "services", c0, c1)
    assert sub.modified == ("orders/src/new file.ts",)
    assert sub.deleted == ()


def test_refuses_hidden_assets(tmp_path: Path) -> None:
    env = tmp_path / "environments" / "demo"
    (env / "hidden").mkdir(parents=True)
    (env / "manifest.yaml").write_text("id: demo\n")
    with pytest.raises(HiddenAssetError):
        IncrementalIndexer(env / "hidden", OWNERSHIP)
    with pytest.raises(HiddenAssetError):
        IncrementalIndexer(env, OWNERSHIP)


# --- updates (Node) ------------------------------------------------------------------------------


def test_function_body_change_reextracts_the_file_and_its_dependents(
    repo: Path, built: Path
) -> None:
    indexer = _start(repo)
    _write(repo, "shared/util.ts", FILES["shared/util.ts"].replace("a.amount +", "b.amount +"))
    r = _step(indexer, repo)
    assert not r.full_rebuild and r.reason is None
    assert r.extracted == [
        "services/orders/src/index.ts",
        "services/orders/src/order.ts",
        "shared/util.ts",
    ]
    assert r.delta.changed_symbols == []
    assert r.timings.extract > 0 and r.timings.total >= r.timings.extract + r.timings.git


def test_signature_change_reaches_transitive_importers(repo: Path, built: Path) -> None:
    """Why direct importers are not enough: ``index.ts`` imports only ``order.ts``, yet the type
    of ``run`` changes when ``Money`` in ``shared/types.ts`` changes."""
    indexer = _start(repo)
    run = "services/orders/src/index.ts#run"
    before = _signature(indexer.graph, run)
    _write(
        repo,
        "shared/types.ts",
        FILES["shared/types.ts"].replace("amount: number", "amount: bigint"),
    )
    r = _step(indexer, repo)
    assert not r.full_rebuild
    assert _signature(indexer.graph, run) != before
    assert "services/orders/src/index.ts" in r.extracted
    direct = {
        d["file"]
        for _, _v, k, d in indexer.graph.graph.in_edges(
            "file:shared/types.ts", keys=True, data=True
        )
        if k == "imports"
    }
    assert "services/orders/src/index.ts" not in direct
    # Nor would stopping where printed signatures did not change: ``add`` still prints as
    # ``(a: Money, b: Money) => Money`` while ``run``, which depends on it, changed.
    assert "services/orders/src/index.ts#run" in r.delta.changed_symbols
    assert "shared/util.ts#add" not in r.delta.changed_symbols

    _write(repo, "shared/types.ts", FILES["shared/types.ts"].replace("string;\n", "number;\n", 1))
    _step(indexer, repo)
    _write(repo, "shared/types.ts", FILES["shared/types.ts"].replace("= string", "= number"))
    _step(indexer, repo)


def test_added_files(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    # A new file and a new import of it.
    _write(repo, "shared/currency.ts", "export const EUR = 'EUR' as const;\n")
    _write(
        repo,
        "services/payments/src/pay.ts",
        "import { EUR } from '../../../shared/currency';\n" + FILES["services/payments/src/pay.ts"],
    )
    r = _step(indexer, repo)
    assert not r.full_rebuild
    assert "shared/currency.ts" in r.extracted
    assert "shared/currency.ts#EUR" in r.delta.added_symbols


def test_added_file_resolves_a_previously_unresolved_import(repo: Path, built: Path) -> None:
    _write(
        repo,
        "services/orders/src/late.ts",
        "import { later } from './later';\n\nexport const l = later;\n",
    )
    _commit(repo)
    indexer = _start(repo)
    assert indexer.graph.graph.nodes["services/orders/src/late.ts#l"]["signature_hash"]
    _write(repo, "services/orders/src/later.ts", "export const later = 42;\n")
    r = _step(indexer, repo)
    assert "services/orders/src/late.ts" in r.extracted
    assert "services/orders/src/late.ts#l" in r.delta.changed_symbols


def test_added_file_shadows_an_index_module(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    # './lib' now resolves to lib.ts instead of lib/index.ts.
    _write(repo, "services/payments/src/lib.ts", "export function fmt(n: number): number {\n"
           "  return n;\n}\n")  # fmt: skip
    r = _step(indexer, repo)
    assert not r.full_rebuild
    assert "services/payments/src/pay.ts" in r.extracted


def test_deleted_file_still_imported(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    (repo / "shared/util.ts").unlink()
    r = _step(indexer, repo)
    assert not r.full_rebuild
    assert r.removed == ["shared/util.ts"]
    assert "services/orders/src/order.ts" in r.extracted
    assert "shared/util.ts#add" in r.delta.removed_symbols
    # The import no longer resolves, so a full extraction has no edge into the deleted file and
    # the updated graph has no placeholder for it either.
    assert "file:shared/util.ts" not in indexer.graph.graph


def test_deleted_symbol_still_referenced_leaves_no_stale_edges(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    _write(repo, "shared/util.ts", "export const other = 1;\n")
    r = _step(indexer, repo)
    assert "shared/util.ts#add" in r.delta.removed_symbols
    assert "services/orders/src/order.ts" in r.extracted


def test_rename(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    _git(repo, "mv", "shared/util.ts", "shared/math.ts")
    r = _step(indexer, repo)
    assert not r.full_rebuild
    assert r.removed == ["shared/util.ts"]
    assert "shared/math.ts" in r.extracted
    # And the importer follows the rename.
    _write(
        repo,
        "services/orders/src/order.ts",
        FILES["services/orders/src/order.ts"].replace("shared/util", "shared/math"),
    )
    _step(indexer, repo)


def test_non_typescript_change_extracts_nothing(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    _write(repo, "README.md", "# changed\n")
    _write(repo, "docs/notes.txt", "x\n")
    r = _step(indexer, repo)
    assert not r.full_rebuild
    assert r.extracted == [] and r.removed == []
    assert r.delta.empty
    assert r.timings.extract == 0
    assert indexer.update(ChangeSet(), revision=None).delta.empty


@pytest.mark.parametrize(
    ("path", "text", "reason"),
    [
        (
            "services/orders/tsconfig.json",
            _tsconfig("src/**/*.ts"),
            "project configuration changed: services/orders/tsconfig.json",
        ),
        ("package.json", "{}\n", "package.json changed: package.json"),
        ("pnpm-lock.yaml", "lockfileVersion: '9.0'\n", "lockfile changed: pnpm-lock.yaml"),
        ("shared/globals.d.ts", "declare const G: number;\n", "declaration file changed"),
        ("shared/script.ts", "const S = 1;\n", "global script or augmentation changed"),
        (
            "shared/aug.ts",
            "export {};\ndeclare global {\n  var A: number;\n}\n",
            "global script or augmentation changed",
        ),
    ],
)
def test_full_rebuild_triggers(repo: Path, built: Path, path: str, text: str, reason: str) -> None:
    indexer = _start(repo)
    _write(repo, path, text)
    r = _step(indexer, repo)
    assert r.full_rebuild
    assert r.reason is not None and r.reason.startswith(reason)


def test_tsconfig_change_moves_files_out_of_a_project(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    _write(repo, "services/orders/tsconfig.json", _tsconfig("src/**/*.ts"))
    _write(repo, "services/payments/tsconfig.json", _tsconfig("src/**/*.ts"))
    r = _step(indexer, repo)
    assert r.full_rebuild
    # Removing a global script afterwards still rebuilds (the graph says it had no imports).
    _write(repo, "shared/script.ts", "const S = 1;\n")
    _step(indexer, repo)
    (repo / "shared/script.ts").unlink()
    r = _step(indexer, repo)
    assert r.full_rebuild and r.reason is not None and "shared/script.ts" in r.reason


def test_uncommitted_working_tree_changes(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    head = indexer.revision
    _write(repo, "shared/types.ts", FILES["shared/types.ts"] + "export type Cents = number;\n")
    _write(repo, "services/orders/src/draft.ts", "import { Id } from '../../../shared/types';\n"
           "export const d: Id = 'x';\n")  # fmt: skip
    # Ignored files are not change capture's business. The extractor reads the disk, so an
    # ignored TypeScript file would be indexed by a full rebuild but never by an update.
    _write(repo, "ignored.ts", "export const i = 1;\n")
    assert "ignored.ts" not in changed_paths(repo, head, None).present
    (repo / "ignored.ts").unlink()
    r = _step(indexer, repo, commit=False)
    assert not r.full_rebuild
    assert "services/orders/src/draft.ts" in r.extracted
    assert indexer.revision == head
    # A second working-tree update from the same commit re-applies the same paths; still exact.
    _write(repo, "services/orders/src/draft.ts", "export const d = 2;\n")
    _step(indexer, repo, commit=False)


def test_a_sequence_of_edits_stays_equivalent(repo: Path, built: Path) -> None:
    indexer = _start(repo)
    edits = [
        ("shared/types.ts", FILES["shared/types.ts"] + "export interface Fee { pct: number }\n"),
        ("services/payments/src/fee.ts", "import { Fee } from '../../../shared/types';\n"
         "export const fee = (f: Fee) => f.pct;\n"),
        ("shared/types.ts", FILES["shared/types.ts"] + "export interface Fee { pct: string }\n"),
        ("services/orders/src/index.ts", "export const run = 1;\n"),
    ]  # fmt: skip
    for path, text in edits:
        _write(repo, path, text)
        _step(indexer, repo)
