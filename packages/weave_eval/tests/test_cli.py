from __future__ import annotations

import json
from pathlib import Path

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


def test_not_implemented_exit_code_is_reserved() -> None:
    """Every Stage 6 command is implemented now; the code stays for later stages."""
    assert NOT_IMPLEMENTED_EXIT == 2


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


# -- metrics, report, label (Stage 6) -------------------------------------------------------------


def _analysis_runs(tmp_path: Path) -> Path:
    from weave_core.runstore import RunStore

    from .test_metrics import _store_run

    runs = tmp_path / "runs"
    store = RunStore(runs)
    _store_run(store, "run-c1", "exp-cli", "coordinated", env_failure=False)
    _store_run(store, "run-c2", "exp-cli", "coordinated", env_failure=True)
    return runs


def _restore(runs: Path) -> None:
    from .test_metrics import _restore_writable

    _restore_writable(runs)


def test_metrics_then_report_from_stored_runs(tmp_path: Path) -> None:
    from weave_contracts.schemas import validate

    runs = _analysis_runs(tmp_path)
    try:
        out = tmp_path / "metrics.json"
        args = ["metrics", "--experiment", "exp-cli", "--runs-dir", str(runs)]
        result = runner.invoke(app, [*args, "--resamples", "200", "--out", str(out)])
        assert result.exit_code == 0, result.output
        data = json.loads(out.read_text())
        validate("experiment-metrics", data)
        assert data["runs"] == ["run-c1", "run-c2"] and data["synthetic"] is True
        assert "not results" in result.output

        md = runner.invoke(app, ["report", str(out), "--runs-dir", str(runs)])
        assert md.exit_code == 0, md.output
        assert md.stdout.startswith("> **SYNTHETIC")
        # Both runs have labels by bob and carol; only one labeler per run is reported.
        assert "Label files: 2." in md.stdout, md.stdout
        html = runner.invoke(app, ["report", str(out), "--format", "html"])
        assert html.exit_code == 0 and html.stdout.lstrip().lower().startswith("<!doctype html")
        bad = runner.invoke(app, ["report", str(out), "--format", "pdf"])
        assert bad.exit_code == 2
    finally:
        _restore(runs)


def test_metrics_refuses_an_unknown_experiment(tmp_path: Path) -> None:
    runs = _analysis_runs(tmp_path)
    try:
        args = ["metrics", "--experiment", "nope", "--runs-dir", str(runs)]
        result = runner.invoke(app, args)
        assert result.exit_code == 1
        assert "no runs of nope" in result.output
    finally:
        _restore(runs)


def test_label_draft_show_and_write(tmp_path: Path) -> None:
    runs = _analysis_runs(tmp_path)
    try:
        draft = tmp_path / "draft.json"
        args = ["label", "draft", "run-c2", "--labeler", "dana", "--runs-dir", str(runs)]
        result = runner.invoke(app, [*args, "--out", str(draft)])
        assert result.exit_code == 0, result.output
        data = json.loads(draft.read_text())
        assert data["labeler"] == "dana" and data["true_conflicts"] is None
        assert data["detector_output_present"] is True  # the run holds a conflict report
        assert [x["category"] for x in data["failure_labels"]] == ["environment_failure"]

        shown = runner.invoke(app, ["label", "show", "run-c2", "--runs-dir", str(runs)])
        assert shown.exit_code == 0, shown.output
        assert "cr-0001" not in shown.output  # never shows detector output

        write = ["label", "write", str(draft), "--runs-dir", str(runs)]
        first = runner.invoke(app, write)
        assert first.exit_code == 0, first.output
        assert (runs / "_labels" / "run-c2" / "dana.json").is_file()
        again = runner.invoke(app, write)
        assert again.exit_code == 1 and "never overwritten" in again.output
    finally:
        _restore(runs)
