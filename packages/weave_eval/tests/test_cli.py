from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from weave_eval.cli import NOT_IMPLEMENTED_EXIT, app

from .conftest import FIXTURE_ENV

runner = CliRunner()


def test_validate_env_ok() -> None:
    result = runner.invoke(app, ["validate-env", str(FIXTURE_ENV)])
    assert result.exit_code == 0, result.output
    assert "ok: example-env@0.1.0" in result.stdout


def test_validate_env_json() -> None:
    result = runner.invoke(app, ["validate-env", str(FIXTURE_ENV), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["valid"] is True
    assert payload["id"] == "example-env"


def test_validate_env_strict_fails_on_warnings(env_dir: Path) -> None:
    import shutil

    # A missing grader-only directory is a warning; --strict turns it into a failure.
    shutil.rmtree(env_dir / "mutants")
    assert runner.invoke(app, ["validate-env", str(env_dir)]).exit_code == 0
    result = runner.invoke(app, ["validate-env", str(env_dir), "--strict"])
    assert result.exit_code == 1


def test_validate_env_invalid(env_dir: Path) -> None:
    (env_dir / "manifest.yaml").write_text("id: [not, valid]\n")
    result = runner.invoke(app, ["validate-env", str(env_dir)])
    assert result.exit_code == 1


def test_hash_env_prints_sha256() -> None:
    result = runner.invoke(app, ["hash-env", str(FIXTURE_ENV)])
    assert result.exit_code == 0
    assert result.stdout.strip().startswith("sha256:")


@pytest.mark.parametrize("command", ["run", "report"])
def test_unimplemented_commands_exit_2(command: str) -> None:
    result = runner.invoke(app, [command])
    assert result.exit_code == NOT_IMPLEMENTED_EXIT


def test_grade_writes_result(tmp_path: Path) -> None:
    import shutil

    art = tmp_path / "artifact"
    shutil.copytree(FIXTURE_ENV / "repo", art)
    out = tmp_path / "grade.json"
    result = runner.invoke(
        app, ["grade", str(FIXTURE_ENV), "--artifact", str(art), "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text())
    assert data["reward"] == 0.0
    assert data["hard_fail"]["failed"] is False


def test_check_traceability_cli() -> None:
    result = runner.invoke(app, ["check-traceability", str(FIXTURE_ENV)])
    assert result.exit_code == 0, result.output
