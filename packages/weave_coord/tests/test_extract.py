"""The Python wrapper around the TypeScript extractor.

Tests that run Node are skipped when Node or the built CLI (``pnpm --filter @weave/extractor
build``) is missing, unless ``WEAVE_REQUIRE_EXTRACTOR=1`` (set by CI), which makes that an error.
The hidden-asset checks run first and need neither.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from weave_contracts.models import SymbolIndex
from weave_contracts.schemas import ContractValidationError
from weave_coord.intel.extract import (
    EXTRACTOR_DIR,
    ExtractorError,
    ExtractorUnavailableError,
    extract,
)
from weave_coord.intel.paths import HiddenAssetError

REPO_ROOT = Path(__file__).resolve().parents[3]
PAYMENTS_REPO = REPO_ROOT / "environments" / "payments-v1" / "repo"
BUILT_CLI = EXTRACTOR_DIR / "dist" / "cli.js"


def _require(available: bool, what: str) -> None:
    if available:
        return
    if os.environ.get("WEAVE_REQUIRE_EXTRACTOR") == "1":
        pytest.fail(f"WEAVE_REQUIRE_EXTRACTOR=1 but {what}")
    pytest.skip(what)


@pytest.fixture
def node() -> str:
    found = shutil.which("node")
    _require(found is not None, "Node.js is not on PATH")
    assert found is not None
    return found


@pytest.fixture
def built(node: str) -> Path:
    _require(BUILT_CLI.is_file(), f"the extractor is not built ({BUILT_CLI})")
    return BUILT_CLI


def _env(tmp_path: Path) -> Path:
    """A fake environment: repo/ plus hidden assets beside it."""
    env = tmp_path / "environments" / "demo"
    (env / "repo" / "src").mkdir(parents=True)
    (env / "hidden").mkdir()
    (env / "manifest.yaml").write_text("id: demo\n")
    (env / "hidden" / "secret.ts").write_text("export const answer = 42;\n")
    (env / "repo" / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"strict": True}, "include": ["src/**/*.ts"]})
    )
    (env / "repo" / "src" / "a.ts").write_text(
        "import { b } from './b';\n\nexport function a(): number {\n  return b();\n}\n"
    )
    (env / "repo" / "src" / "b.ts").write_text("export function b(): number {\n  return 1;\n}\n")
    return env


def test_refuses_hidden_trees_and_files_before_running_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Node is made unavailable: the guard must refuse before the extractor is looked up.
    monkeypatch.setenv("WEAVE_NODE", str(tmp_path / "no-node"))
    env = _env(tmp_path)
    with pytest.raises(HiddenAssetError):
        extract(env / "hidden")
    with pytest.raises(HiddenAssetError):
        extract(env)
    with pytest.raises(HiddenAssetError):
        extract(tmp_path)
    (env / "repo" / "src" / "link.ts").symlink_to(env / "hidden" / "secret.ts")
    with pytest.raises(HiddenAssetError):
        extract(env / "repo", files=["src/link.ts"])
    with pytest.raises(ValueError):
        extract(env / "repo", files=["../hidden/secret.ts"])
    with pytest.raises(ValueError):
        extract(env / "repo", files=[str(env / "hidden" / "secret.ts")])


def test_reports_missing_node_and_missing_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _env(tmp_path) / "repo"
    monkeypatch.setenv("WEAVE_NODE", str(tmp_path / "no-node"))
    with pytest.raises(ExtractorUnavailableError, match=r"Node\.js is required"):
        extract(repo)
    monkeypatch.delenv("WEAVE_NODE")
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(ExtractorUnavailableError, match="on PATH"):
        extract(repo)
    monkeypatch.undo()
    monkeypatch.setenv("WEAVE_NODE", __file__)  # any existing file; never run
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(tmp_path / "missing" / "cli.js"))
    with pytest.raises(ExtractorUnavailableError, match="not built"):
        extract(repo)


def _fake_cli(tmp_path: Path, output: object, status: int = 0) -> Path:
    cli = tmp_path / "fake-cli.mjs"
    text = json.dumps(output) if not isinstance(output, str) else output
    cli.write_text(f"process.stdout.write({json.dumps(text)});\nprocess.exitCode = {status};\n")
    return cli


def _index(paths: list[str]) -> dict[str, object]:
    return {
        "schema_version": "1",
        "scope": "full",
        "revision": None,
        "extractor": {"name": "fake", "version": "0", "typescript_version": "0"},
        "projects": [],
        "files": [
            {"path": p, "sha256": "sha256:" + "0" * 64, "project": None, "parse_errors": []}
            for p in paths
        ],
        "symbols": [],
        "edges": [],
        "unresolved": [],
    }


def test_validates_and_guards_the_extractor_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, node: str
) -> None:
    repo = _env(tmp_path) / "repo"
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(_fake_cli(tmp_path, {"files": []})))
    with pytest.raises(ContractValidationError):
        extract(repo)
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(_fake_cli(tmp_path, "not json")))
    with pytest.raises(ExtractorError, match="invalid JSON"):
        extract(repo)
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(_fake_cli(tmp_path, "", status=3)))
    with pytest.raises(ExtractorError, match="status 3"):
        extract(repo)
    # A file in the output that leads into hidden assets is refused, even if the CLI wrote it.
    (repo / "src" / "link.ts").symlink_to(repo.parent / "hidden" / "secret.ts")
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(_fake_cli(tmp_path, _index(["src/link.ts"]))))
    with pytest.raises(HiddenAssetError):
        extract(repo)
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(_fake_cli(tmp_path, _index(["../hidden/x.ts"]))))
    with pytest.raises((ContractValidationError, ValueError)):
        extract(repo)
    monkeypatch.setenv("WEAVE_EXTRACTOR_CLI", str(_fake_cli(tmp_path, _index(["src/a.ts"]))))
    assert [f.path for f in extract(repo).files] == ["src/a.ts"]


def test_extracts_a_small_tree(tmp_path: Path, built: Path) -> None:
    repo = _env(tmp_path) / "repo"
    index = extract(repo, revision="r1")
    assert isinstance(index, SymbolIndex)
    assert index.scope == "full"
    assert index.revision == "r1"
    assert [f.path for f in index.files] == ["src/a.ts", "src/b.ts"]
    assert sorted(s.id for s in index.symbols) == ["src/a.ts#a", "src/b.ts#b"]
    edges = {(e.source, e.target, e.kind) for e in index.edges}
    assert ("file:src/a.ts", "file:src/b.ts", "imports") in edges
    assert ("src/a.ts#a", "src/b.ts#b", "calls") in edges

    part = extract(repo, files=["src/a.ts"])
    assert part.scope == "files"
    assert [f.path for f in part.files] == ["src/a.ts"]
    assert part.edges == [e for e in index.edges if e.file == "src/a.ts"]


def test_reports_extractor_errors(tmp_path: Path, built: Path) -> None:
    repo = _env(tmp_path) / "repo"
    with pytest.raises(ExtractorError, match="not a TypeScript source file"):
        extract(repo, files=["src/missing.ts"])


def test_payments_starting_repo(built: Path) -> None:
    index = extract(PAYMENTS_REPO)
    assert len(index.projects) == 7
    assert len(index.files) > 20
    assert any(u.specifier == "fastify" for u in index.unresolved)
    one = "services/order-service/src/saga.ts"
    part = extract(PAYMENTS_REPO, files=[one])
    assert part.symbols == [s for s in index.symbols if s.file == one]
    assert part.edges == [e for e in index.edges if e.file == one]
