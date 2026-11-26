"""Every committed environment must validate and have a complete traceability table."""

from __future__ import annotations

from pathlib import Path

import pytest

from weave_eval.env.manifest import Severity, validate_environment
from weave_eval.grading import check_traceability

ENVIRONMENTS = sorted(
    p.parent for p in (Path(__file__).resolve().parents[3] / "environments").glob("*/manifest.yaml")
)


@pytest.mark.parametrize("env_dir", ENVIRONMENTS, ids=lambda p: p.name)
def test_environment_manifest_valid(env_dir: Path) -> None:
    _, issues = validate_environment(env_dir)
    assert [str(i) for i in issues if i.severity is Severity.ERROR] == []


@pytest.mark.parametrize("env_dir", ENVIRONMENTS, ids=lambda p: p.name)
def test_environment_traceability_table(env_dir: Path) -> None:
    # The grader registry comparison runs in CI (it needs the grader's uv project);
    # this test checks the table against the manifest and the shared contracts.
    report = check_traceability(env_dir, query_grader=False)
    assert report.errors == []


def test_at_least_one_environment_exists() -> None:
    assert ENVIRONMENTS
