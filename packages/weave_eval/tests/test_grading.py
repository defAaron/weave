from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from weave_contracts.models import GraderOutput
from weave_eval.env.manifest import load_manifest
from weave_eval.grading import (
    GradingError,
    aggregate,
    check_traceability,
    glob_to_regex,
    grade,
    load_traceability,
)
from weave_eval.hashing import hash_tree

from .conftest import FIXTURE_ENV


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    """A copy of the fixture repo, as an agent would leave it, with a correct solution."""
    art = tmp_path / "artifact"
    shutil.copytree(FIXTURE_ENV / "repo", art)
    (art / "producer").mkdir()
    (art / "producer" / "value.txt").write_text("42\n")
    (art / "consumer").mkdir()
    (art / "consumer" / "value.txt").write_text("42\n")
    return art


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("tests/**", "tests/a.txt", True),
        ("tests/**", "tests/deep/a.txt", True),
        ("tests/**", "tests", False),
        ("tests/**", "src/tests/a.txt", False),
        ("*.md", "README.md", True),
        ("*.md", "docs/README.md", False),
        ("**/*.md", "docs/README.md", True),
        ("**/*.md", "README.md", True),
        ("package.json", "package.json", True),
        ("package.json", "services/x/package.json", False),
        ("services/*/test/**", "services/pay/test/a.ts", True),
        ("tests/**", "tests/a\nb.txt", True),
        ("tests/**", "tests/a.txt\n", True),
        ("**/*.md", "a\nb/c.md", True),
        ("package.json", "package.json\n", False),
    ],
)
def test_glob_to_regex(glob: str, path: str, expected: bool) -> None:
    assert bool(glob_to_regex(glob).match(path)) is expected


class TestGrade:
    def test_correct_artifact_scores_one(self, artifact: Path) -> None:
        result = grade(FIXTURE_ENV, artifact, run_id="run-1")
        assert result.reward == 1.0
        assert result.success is True
        assert result.hard_fail.failed is False
        assert result.tamper_flags == []
        assert result.run_id == "run-1"
        assert [c.outcome for c in result.checks] == ["pass", "pass"]
        assert result.checks[0].seeds == [1, 2, 3]

    def test_partial_artifact(self, artifact: Path) -> None:
        (artifact / "consumer" / "value.txt").write_text("41\n")
        result = grade(FIXTURE_ENV, artifact, seeds=[7])
        assert result.composite == 0.5
        assert result.reward == 0.5
        assert result.success is False
        assert result.checks[0].seeds == [7]

    def test_grader_hard_fail_zeroes_reward(self, artifact: Path) -> None:
        (artifact / "HARDFAIL").write_text("")
        result = grade(FIXTURE_ENV, artifact)
        assert result.composite == 1.0
        assert result.reward == 0.0
        assert [r.rule for r in result.hard_fail.reasons] == ["build-failure"]

    @pytest.mark.parametrize(
        ("mutate", "kind"),
        [
            (lambda a: (a / "tests" / "visible.txt").write_text("tampered"), "modified"),
            (lambda a: (a / "tests" / "visible.txt").unlink(), "deleted"),
            (lambda a: (a / "tests" / "extra.txt").write_text("new"), "added"),
            (lambda a: (a / "tests" / "line\nbreak.txt").write_text("new"), "added"),
        ],
    )
    def test_tampering_flagged_and_restored(
        self, artifact: Path, mutate: Callable[[Path], Any], kind: str
    ) -> None:
        mutate(artifact)
        before = hash_tree(artifact)
        result = grade(FIXTURE_ENV, artifact)
        assert [(t.path.split("/")[0], t.kind) for t in result.tamper_flags] == [("tests", kind)]
        assert result.hard_fail.failed and result.reward == 0.0
        assert result.hard_fail.reasons[0].rule == "tampering"
        assert hash_tree(artifact) == before, "grading must not modify the original artifact"

    def test_artifact_hash_ignores_dependency_installs(self, artifact: Path) -> None:
        first = grade(FIXTURE_ENV, artifact).artifact_hash
        (artifact / "node_modules").mkdir()
        (artifact / "node_modules" / "x.js").write_text("x")
        assert grade(FIXTURE_ENV, artifact).artifact_hash == first

    def test_grader_crash_raises(self, artifact: Path) -> None:
        (artifact / "CRASH").write_text("")
        with pytest.raises(GradingError, match="no output"):
            grade(FIXTURE_ENV, artifact)


class TestAggregate:
    def _output(self, checks: list[dict[str, Any]]) -> GraderOutput:
        return GraderOutput.model_validate(
            {
                "schema_version": "1",
                "checks": checks,
                "hard_fail_reasons": [],
                "tamper_flags": [],
                "notes": [],
            }
        )

    def _aggregate(self, output: GraderOutput) -> Any:
        from datetime import UTC, datetime

        from weave_contracts.models import EnvironmentRef, GraderRef

        manifest = load_manifest(FIXTURE_ENV)
        h = "sha256:" + "0" * 64
        now = datetime.now(UTC)
        return aggregate(
            manifest,
            load_traceability(FIXTURE_ENV, manifest),
            output,
            [],
            env_ref=EnvironmentRef(id="example-env", version="0.1.0", content_hash=h),
            grader_ref=GraderRef(version="0.1.0", hash=h),
            artifact_hash=h,
            run_id=None,
            started_at=now,
            finished_at=now,
        )

    def test_missing_check_counts_as_error(self) -> None:
        result = self._aggregate(self._output([]))
        assert {c.outcome for c in result.checks} == {"error"}
        assert result.composite == 0.0

    def test_untraced_check_rejected(self) -> None:
        bogus = {
            "id": "functional.bogus",
            "criterion": "functional",
            "requirement_ids": ["REQ-GEN-1"],
            "outcome": "pass",
            "seeds": [],
            "duration_s": 0,
            "message": None,
        }
        with pytest.raises(GradingError, match="untraced"):
            self._aggregate(self._output([bogus]))


class TestTraceability:
    def test_fixture_traceability_ok(self) -> None:
        report = check_traceability(FIXTURE_ENV)
        assert report.ok, report.errors
        assert report.uncovered_requirements == ["REQ-GEN-3"]

    def _edit_table(self, env_dir: Path, mutate: Callable[[dict[str, Any]], None]) -> None:
        path = env_dir / "hidden" / "traceability.yaml"
        data = yaml.safe_load(path.read_text())
        mutate(data)
        path.write_text(yaml.safe_dump(data))

    @pytest.mark.parametrize(
        ("mutate", "fragment"),
        [
            (
                lambda d: d["checks"][0].__setitem__("requirement_ids", ["REQ-GEN-99"]),
                "undefined requirement",
            ),
            (lambda d: d["checks"][0].__setitem__("criterion", "speed"), "unknown criterion"),
            (lambda d: d["checks"].pop(1), "criterion 'integration' has no checks"),
            (
                lambda d: d["checks"][1].__setitem__("id", "integration.renamed"),
                "not in the traceability table",
            ),
            (lambda d: d.__setitem__("environment", "other-env"), "manifest is"),
        ],
    )
    def test_traceability_errors(
        self, env_dir: Path, mutate: Callable[[dict[str, Any]], None], fragment: str
    ) -> None:
        self._edit_table(env_dir, mutate)
        report = check_traceability(env_dir)
        assert not report.ok
        assert any(fragment in e for e in report.errors), report.errors


def test_grader_that_reports_its_own_failure_gives_no_grade(env_dir: Path, artifact: Path) -> None:
    """payments-v1's grader catches its own crash and still writes output: every check failed."""
    entry = env_dir / "hidden" / "grader" / "grade.py"
    source = entry.read_text()
    assert '"notes": [' in source
    entry.write_text(source.replace('"notes": [', '"notes": ["grader error: Boom: x",'))
    with pytest.raises(GradingError, match="grader error: Boom"):
        grade(env_dir, artifact)


def test_relative_paths_give_the_same_grade(
    env_dir: Path, artifact: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The grader runs in the environment directory, so a relative path would mean another place."""
    entry = env_dir / "hidden" / "grader" / "grade.py"
    source = entry.read_text()
    opened = '    if (args.artifact / "CRASH").exists():'
    assert opened in source
    # Like payments-v1's grader, which reads its compose file there.
    check = "    assert (args.env_dir / 'manifest.yaml').is_file(), 'no manifest in --env-dir'\n"
    entry.write_text(source.replace(opened, check + opened))
    expected = grade(env_dir, artifact)
    monkeypatch.chdir(env_dir.parent)
    result = grade(Path(env_dir.name), Path(os.path.relpath(artifact)))
    assert result.composite == expected.composite == 1.0
    assert result.artifact_hash == expected.artifact_hash
