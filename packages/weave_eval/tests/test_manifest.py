from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from weave_eval.env.manifest import (
    Severity,
    compute_content_hash,
    validate_environment,
)

from .conftest import FIXTURE_ENV

Edit = Callable[[Callable[[dict[str, Any]], None]], Path]


def error_codes(env_dir: Path) -> set[str]:
    _, issues = validate_environment(env_dir)
    return {i.code for i in issues if i.severity is Severity.ERROR}


def test_fixture_environment_is_valid() -> None:
    manifest, issues = validate_environment(FIXTURE_ENV)
    assert manifest is not None
    assert manifest.id == "example-env"
    assert [i for i in issues if i.severity is Severity.ERROR] == []


def test_schema_violation_reported(edit_manifest: Edit) -> None:
    env = edit_manifest(lambda d: d.__setitem__("version", "one"))
    assert error_codes(env) == {"schema"}


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d["grading"]["criteria"][0].__setitem__("weight", 0.7), "criterion-weights"),
        (lambda d: d["tasks"]["subtasks"][0]["depends_on"].append("consumer"), "dependency-cycle"),
        (lambda d: d["tasks"]["subtasks"][1]["depends_on"].append("ghost"), "unknown-dependency"),
        (lambda d: d["configurations"].append(dict(d["configurations"][0])), "duplicate-id"),
        (
            lambda d: d["tasks"]["subtasks"][0].__setitem__(
                "instructions", {"baseline-a": "tasks/producer.md"}
            ),
            "missing-instructions",
        ),
        (
            lambda d: d["tasks"]["whole"]["instructions"].__setitem__("nope", "tasks/whole.md"),
            "unknown-configuration",
        ),
        (lambda d: d["runtime"]["services"][0].__setitem__("owner_role", "ghost"), "unknown-role"),
        (lambda d: d["tasks"].__setitem__("shared_contracts", "tasks/missing.md"), "missing-path"),
        (lambda d: d["budgets"]["per_agent"].__setitem__("tokens", 10**9), "budget"),
        (lambda d: d.__setitem__("frozen", True), "frozen-unhashed"),
        (lambda d: d.__setitem__("content_hash", "sha256:" + "0" * 64), "content-hash"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_semantic_error_detected(
    edit_manifest: Edit, mutate: Callable[[dict[str, Any]], None], code: str
) -> None:
    assert code in error_codes(edit_manifest(mutate))


class TestIsolation:
    def test_repo_containing_grader_paths_rejected(self, edit_manifest: Edit) -> None:
        env = edit_manifest(lambda d: d["repo"].__setitem__("path", "."))
        assert "isolation" in error_codes(env)

    def test_hidden_inside_repo_rejected(self, edit_manifest: Edit) -> None:
        env = edit_manifest(lambda d: d.__setitem__("grader_only_paths", ["repo/hidden"]))
        assert "isolation" in error_codes(env)

    def test_instructions_in_grader_path_rejected(self, env_dir: Path, edit_manifest: Edit) -> None:
        (env_dir / "hidden" / "leak.md").write_text("leak")
        env = edit_manifest(
            lambda d: d["tasks"]["whole"]["instructions"].__setitem__(
                "baseline-a", "hidden/leak.md"
            )
        )
        assert "isolation" in error_codes(env)

    def test_grader_entrypoint_outside_grader_paths_rejected(self, edit_manifest: Edit) -> None:
        env = edit_manifest(lambda d: d["grading"].__setitem__("entrypoint", "runtime"))
        assert "isolation" in error_codes(env)


class TestContentHash:
    def test_matching_hash_accepted(self, env_dir: Path, edit_manifest: Edit) -> None:
        digest = compute_content_hash(env_dir)
        env = edit_manifest(lambda d: d.__setitem__("content_hash", digest))
        assert error_codes(env) == set()

    def test_hash_independent_of_location_and_hash_fields(
        self, env_dir: Path, tmp_path: Path, edit_manifest: Edit
    ) -> None:
        before = compute_content_hash(env_dir)
        other = tmp_path / "elsewhere" / "example-env"
        shutil.copytree(env_dir, other)
        assert compute_content_hash(other) == before
        edit_manifest(lambda d: d.update(content_hash="sha256:" + "1" * 64, frozen=True))
        assert compute_content_hash(env_dir) == before

    def test_hash_changes_with_content(self, env_dir: Path) -> None:
        before = compute_content_hash(env_dir)
        (env_dir / "tasks" / "whole.md").write_text("changed")
        assert compute_content_hash(env_dir) != before

    def test_hash_ignores_dependency_installs(self, env_dir: Path) -> None:
        before = compute_content_hash(env_dir)
        (env_dir / "repo" / "node_modules").mkdir()
        (env_dir / "repo" / "node_modules" / "x.js").write_text("x")
        assert compute_content_hash(env_dir) == before
