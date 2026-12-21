"""Fixture-based correctness tests for the TypeScript extractor.

Each project under ``packages/weave_coord/extractor/test-fixtures/<name>/`` has an
``expected.json`` written by hand from the extractor's documented behaviour (not from its
output). Every expected record must be present with the asserted fields, and the symbol and edge
sets must match exactly. Fixtures are copied to a temporary directory first: files named
``*.ts.txt`` become ``*.ts`` there (so prettier never parses the deliberately broken one), and
``_packages/<name>`` is installed as ``node_modules/<name>`` for fixtures that import it.

Like ``test_extract.py``, these skip when Node or the built CLI is missing, unless
``WEAVE_REQUIRE_EXTRACTOR=1``, which makes that a failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from weave_coord.intel.extract import EXTRACTOR_DIR, extract

FIXTURES = EXTRACTOR_DIR / "test-fixtures"
PACKAGES = FIXTURES / "_packages"
BUILT_CLI = EXTRACTOR_DIR / "dist" / "cli.js"
NAMES = ("declarations", "classes", "cross-file", "projects")
INSTALL = {"cross-file": ("extpkg",)}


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


def _materialize(name: str, dest: Path) -> Path:
    root = dest / name
    shutil.copytree(FIXTURES / name, root, ignore=shutil.ignore_patterns("expected.json"))
    for txt in sorted(root.rglob("*.ts.txt")):
        txt.rename(txt.with_suffix(""))
    for pkg in INSTALL.get(name, ()):
        shutil.copytree(PACKAGES / pkg, root / "node_modules" / pkg)
    return root


def _expected(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name / "expected.json").read_text())
    return data


def _index(root: Path, files: list[str] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = extract(root, files=files).model_dump(mode="json")
    return data


def _edge_key(e: dict[str, Any]) -> tuple[str, str, str, int]:
    return (e["source"], e["target"], e["kind"], e["line"])


def _source_file(source: str) -> str:
    return source.removeprefix("file:") if source.startswith("file:") else source.split("#", 1)[0]


@pytest.fixture(params=NAMES)
def case(
    request: pytest.FixtureRequest, built: Path, tmp_path: Path
) -> tuple[str, Path, dict[str, Any]]:
    name: str = request.param
    root = _materialize(name, tmp_path)
    return name, root, _index(root)


def test_projects_and_files(case: tuple[str, Path, dict[str, Any]]) -> None:
    name, _, index = case
    expected = _expected(name)
    assert index["scope"] == "full"
    assert sorted(index["projects"]) == sorted(expected["projects"])
    got = {f["path"]: (f["project"], f["parse_errors"]) for f in index["files"]}
    want = {f["path"]: (f["project"], f["parse_errors"]) for f in expected["files"]}
    assert got == want


def test_symbols(case: tuple[str, Path, dict[str, Any]]) -> None:
    name, _, index = case
    expected = _expected(name)["symbols"]
    by_id = {s["id"]: s for s in index["symbols"]}
    assert len(by_id) == len(index["symbols"]), "duplicate symbol ids"

    problems: list[str] = []
    for want in expected:
        got = by_id.get(want["id"])
        if got is None:
            problems.append(f"missing {want['id']}")
            continue
        for field in ("kind", "exported", "start_line", "end_line"):
            if got[field] != want[field]:
                problems.append(f"{want['id']}.{field}: got {got[field]!r}, want {want[field]!r}")
        if "signature" in want:
            if got["signature"] != want["signature"]:
                problems.append(
                    f"{want['id']}.signature: got {got['signature']!r}, want {want['signature']!r}"
                )
        elif got["signature"] is None:
            problems.append(f"{want['id']}.signature: got None, want non-null")
    extra = sorted(set(by_id) - {s["id"] for s in expected})
    problems += [f"unexpected {i}" for i in extra]
    assert not problems, "\n".join(problems)


def test_symbol_fields_are_consistent(case: tuple[str, Path, dict[str, Any]]) -> None:
    _, _, index = case
    for s in index["symbols"]:
        path, qualified = s["id"].split("#", 1)
        assert s["file"] == path
        assert s["qualified_name"] == qualified
        assert s["start_line"] <= s["end_line"]
        if s["signature"] is None:
            assert s["signature_hash"] is None, s["id"]
        else:
            digest = hashlib.sha256(s["signature"].encode()).hexdigest()
            assert s["signature_hash"] == f"sha256:{digest}", s["id"]
            assert " ".join(s["signature"].split()) == s["signature"], s["id"]


def test_edges(case: tuple[str, Path, dict[str, Any]]) -> None:
    name, _, index = case
    got = [_edge_key(e) for e in index["edges"]]
    want = {_edge_key(e) for e in _expected(name)["edges"]}
    missing = sorted(want - set(got))
    extra = sorted(set(got) - want)
    assert not missing and not extra, (
        "missing:\n" + "\n".join(map(str, missing)) + "\nunexpected:\n" + "\n".join(map(str, extra))
    )
    full = [(e["source"], e["target"], e["kind"], e["file"], e["line"]) for e in index["edges"]]
    assert len(full) == len(set(full)), "edges are not deduplicated"
    for e in index["edges"]:
        assert e["file"] == _source_file(e["source"]), e


def test_unresolved(case: tuple[str, Path, dict[str, Any]]) -> None:
    name, _, index = case
    got = {(u["file"], u["line"], u["specifier"]) for u in index["unresolved"]}
    want = {(u["file"], u["line"], u["specifier"]) for u in _expected(name)["unresolved"]}
    assert got == want
    assert all(u["reason"] for u in index["unresolved"])


def test_file_hashes_match_bytes(case: tuple[str, Path, dict[str, Any]]) -> None:
    _, root, index = case
    for f in index["files"]:
        digest = hashlib.sha256((root / f["path"]).read_bytes()).hexdigest()
        assert f["sha256"] == f"sha256:{digest}", f["path"]


def test_deterministic(case: tuple[str, Path, dict[str, Any]]) -> None:
    _, root, index = case
    assert _index(root) == index


def test_per_file_mode_equals_full_index_restricted(case: tuple[str, Path, dict[str, Any]]) -> None:
    _, root, full = case
    paths = sorted(f["path"] for f in full["files"])
    for chosen in ([paths[0]], paths[1:]):
        part = _index(root, files=chosen)
        wanted = set(chosen)
        assert part["scope"] == "files"
        assert part["projects"] == full["projects"]
        for key, field in (("files", "path"), ("symbols", "file"), ("edges", "file")):
            assert part[key] == [r for r in full[key] if r[field] in wanted], (chosen, key)
        assert part["unresolved"] == [u for u in full["unresolved"] if u["file"] in wanted]


def test_symlinks_are_not_followed(built: Path, tmp_path: Path) -> None:
    root = _materialize("declarations", tmp_path)
    outside = tmp_path / "elsewhere.ts"
    outside.write_text("export const elsewhere: number = 1;\n")
    (root / "src" / "linked.ts").symlink_to(outside)
    (root / "linked-dir").symlink_to(tmp_path / "declarations" / "src", target_is_directory=True)
    index = _index(root)
    paths = {f["path"] for f in index["files"]}
    assert "src/linked.ts" not in paths
    assert not any(p.startswith("linked-dir/") for p in paths)
    assert not any(s["id"].startswith(("src/linked.ts#", "linked-dir/")) for s in index["symbols"])


def test_package_in_parent_node_modules_is_unresolved(built: Path, tmp_path: Path) -> None:
    pkg = tmp_path / "node_modules" / "extpkg"
    shutil.copytree(PACKAGES / "extpkg", pkg)
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tsconfig.json").write_text(
        json.dumps(
            {
                "compilerOptions": {"module": "ESNext", "moduleResolution": "Bundler"},
                "include": ["src/**/*.ts"],
            }
        )
    )
    (root / "src" / "x.ts").write_text(
        'import { helper } from "extpkg";\n\nexport const y: number = helper(1);\n'
    )
    index = _index(root)
    assert [(u["file"], u["line"], u["specifier"]) for u in index["unresolved"]] == [
        ("src/x.ts", 1, "extpkg")
    ]
    assert not any(e["target"].startswith("external:extpkg#") for e in index["edges"])


def test_skips_node_modules_dist_and_git(built: Path, tmp_path: Path) -> None:
    root = _materialize("projects", tmp_path)
    for skipped in ("node_modules/dep", "dist", ".git"):
        d = root / skipped
        d.mkdir(parents=True)
        (d / "tsconfig.json").write_text('{"include": ["*.ts"]}')
        (d / "gen.ts").write_text("export const gen: number = 1;\n")
    index = _index(root)
    assert sorted(index["projects"]) == ["a/tsconfig.json", "b/tsconfig.json"]
    assert not any("gen.ts" in f["path"] for f in index["files"])
