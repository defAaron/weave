"""``weave-eval``: run environments, experiments, grader QA, and reports headlessly.

The CLI runs without the workspace UI or any database (docs/ARCHITECTURE.md). Commands that
belong to later roadmap stages exit with status 2 and say which stage implements them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from weave_contracts.models import RunSummary
from weave_eval import __version__
from weave_eval.env.manifest import (
    ManifestError,
    Severity,
    compute_content_hash,
    validate_environment,
)
from weave_eval.experiment import ExperimentError, load_experiment
from weave_eval.grader_qa import run_qa, write_report
from weave_eval.grader_setup import grade_artifact
from weave_eval.grading import GradingError, check_traceability
from weave_eval.runner import ExperimentRunner, RunsDirBusyError
from weave_eval.summary import out_of_area_lines

app = typer.Typer(
    name="weave-eval",
    help="Weave evaluation infrastructure: environments, runs, grading, grader QA, reports.",
    no_args_is_help=True,
    add_completion=False,
)

EnvDir = Annotated[
    Path,
    typer.Argument(exists=True, file_okay=False, resolve_path=True, help="Environment directory."),
]
NOT_IMPLEMENTED_EXIT = 2


def _not_implemented(command: str, stage: str) -> NoReturn:
    typer.echo(
        f"weave-eval {command}: not implemented yet ({stage}; see docs/ROADMAP.md)", err=True
    )
    raise typer.Exit(NOT_IMPLEMENTED_EXIT)


@app.callback(invoke_without_command=True)
def main(
    version: Annotated[bool, typer.Option("--version", help="Show version and exit.")] = False,
) -> None:
    if version:
        typer.echo(__version__)
        raise typer.Exit()


@app.command("validate-env")
def validate_env(
    env_dir: EnvDir,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")] = False,
    strict: Annotated[bool, typer.Option(help="Treat warnings as errors.")] = False,
) -> None:
    """Validate an environment manifest: schema, cross-references, isolation, and hash."""
    manifest, issues = validate_environment(env_dir)
    failing = [i for i in issues if i.severity is Severity.ERROR or strict]
    if as_json:
        payload = {
            "environment": str(env_dir),
            "id": manifest.id if manifest else None,
            "version": manifest.version if manifest else None,
            "valid": not failing,
            "issues": [
                {"severity": i.severity.value, "code": i.code, "message": i.message} for i in issues
            ],
        }
        typer.echo(json.dumps(payload, indent=2))
    else:
        for issue in issues:
            typer.echo(str(issue), err=True)
        if not failing and manifest is not None:
            typer.echo(f"ok: {manifest.id}@{manifest.version} ({len(issues)} warning(s))")
    raise typer.Exit(1 if failing else 0)


@app.command("hash-env")
def hash_env(env_dir: EnvDir) -> None:
    """Print the environment content hash (to record in manifest.yaml when freezing)."""
    typer.echo(compute_content_hash(env_dir))


@app.command()
def run(
    experiment_file: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, resolve_path=True, help="Experiment YAML."),
    ],
    runs_dir: Annotated[
        Path, typer.Option(help="Where run directories are stored.", file_okay=False)
    ] = Path("runs"),
    max_runs: Annotated[
        int | None, typer.Option(min=0, help="Start at most this many new runs, then stop.")
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the run summaries as JSON.")
    ] = False,
) -> None:
    """Run what is left of an experiment, one run at a time: agents, combination, hidden grading."""
    error: ExperimentError | None = None
    summaries: list[RunSummary] = []
    try:
        runner = ExperimentRunner(
            load_experiment(experiment_file),
            runs_dir,
            log=lambda message: typer.echo(message, err=True),
        )
        try:
            summaries = runner.run(max_runs)
        except ExperimentError as exc:
            error = exc
            if not isinstance(exc, RunsDirBusyError):
                summaries = runner.summaries()
    except ExperimentError as exc:
        error = exc
    if as_json:
        typer.echo(json.dumps([s.model_dump(mode="json") for s in summaries], indent=2))
    else:
        for summary in summaries:
            typer.echo(_run_line(summary))
        for line in out_of_area_lines(summaries):
            typer.echo(line)
        if any(s.synthetic for s in summaries):
            typer.echo("Scripted agents: these runs test the pipeline and are not results.")
    if error is not None:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1)


def _run_line(s: RunSummary) -> str:
    def show(value: float | int | None, form: str = "g") -> str:
        return "unavailable" if value is None else format(value, form)

    parts = [
        f"{s.run_id}: {'SYNTHETIC ' if s.synthetic else ''}{s.outcome}",
        f"success={'n/a' if s.success is None else str(s.success).lower()}",
        f"composite={show(s.composite, '.4f')}",
        f"hard_fails={','.join(s.hard_fails) or 'none' if s.hard_fails is not None else 'n/a'}",
        f"cost_usd={show(s.totals.cost_usd, '.4f')}",
        f"capped={str(s.capped).lower()}",
    ]
    for name in sorted({a.service_check.name for a in s.agents if a.service_check}):
        status = {
            a.agent_id: a.service_check.status
            for a in s.agents
            if a.service_check and a.service_check.name == name
        }
        lost = ",".join(agent for agent, value in status.items() if value == "lost")
        unknown = ",".join(agent for agent, value in status.items() if value == "unavailable")
        parts.append(f"{name}_lost={lost or 'none'}")
        if unknown:
            parts.append(f"{name}_unchecked={unknown}")
    if s.diagnostic_grade is not None:
        parts.append(f"diagnostic_composite={s.diagnostic_grade.composite:.4f} (not a result)")
    if s.grading_error is not None:
        parts.append(f"grading_error={s.grading_error!r}")
    reason = s.invalid_reason or (s.combination.reason if s.outcome != "graded" else None)
    return " ".join(parts) + (f" ({reason})" if reason else "")


@app.command()
def grade(
    env_dir: EnvDir,
    artifact: Annotated[
        Path,
        typer.Option(
            exists=True, file_okay=False, resolve_path=True, help="Final repository to grade."
        ),
    ],
    out: Annotated[
        Path | None, typer.Option(help="Write the grade result JSON here (default: stdout).")
    ] = None,
    seeds: Annotated[
        str | None, typer.Option(help="Comma-separated seeds (default: manifest grading.seeds).")
    ] = None,
    run_id: Annotated[str | None, typer.Option(help="Run id to record in the result.")] = None,
) -> None:
    """Grade a final artifact with the environment's hidden grader.

    A failure of the grading setup is an error, not a score."""
    try:
        seed_list = [int(s) for s in seeds.split(",")] if seeds else None
    except ValueError as exc:
        raise typer.BadParameter(f"invalid seeds {seeds!r}") from exc
    try:
        result = grade_artifact(env_dir, artifact, seeds=seed_list, run_id=run_id)
    except (GradingError, ManifestError) as exc:
        typer.echo(f"grading failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    text = json.dumps(result.model_dump(mode="json"), indent=2)
    if out:
        out.write_text(text + "\n", encoding="utf-8")
    else:
        typer.echo(text)
    flags = ", ".join(r.rule for r in result.hard_fail.reasons) or "none"
    typer.echo(
        f"reward={result.reward:.4f} composite={result.composite:.4f} "
        f"success={result.success} hard_fail={flags}",
        err=True,
    )


@app.command("check-traceability")
def check_traceability_cmd(
    env_dir: EnvDir,
    no_grader: Annotated[
        bool, typer.Option("--no-grader", help="Skip comparing against the grader's check list.")
    ] = False,
) -> None:
    """Verify every hidden check traces to a requirement in the shared contracts."""
    try:
        report = check_traceability(env_dir, query_grader=not no_grader)
    except ManifestError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    for w in report.warnings:
        typer.echo(f"warning: {w}", err=True)
    for e in report.errors:
        typer.echo(f"error: {e}", err=True)
    if report.ok:
        typer.echo(
            f"ok: traceability ({len(report.uncovered_requirements)} uncovered requirement(s))"
        )
    raise typer.Exit(0 if report.ok else 1)


@app.command("grader-qa")
def grader_qa(
    env_dir: EnvDir,
    corpus: Annotated[
        Path | None, typer.Option(help="QA corpus YAML (default: <env>/mutants/corpus.yaml).")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Write the JSON QA report here.")] = None,
    seeds: Annotated[str | None, typer.Option(help="Comma-separated seeds.")] = None,
    only: Annotated[str | None, typer.Option(help="Comma-separated artifact ids.")] = None,
    repeats: Annotated[
        int | None, typer.Option(min=1, help="Gradings per valid artifact (flakiness).")
    ] = None,
) -> None:
    """Grade the QA corpus: valid, incorrect, mutant, and adversarial artifacts."""
    try:
        seed_list = [int(s) for s in seeds.split(",")] if seeds else None
    except ValueError as exc:
        raise typer.BadParameter(f"invalid seeds {seeds!r}") from exc
    try:
        report = run_qa(
            env_dir,
            corpus,
            seeds=seed_list,
            only=only.split(",") if only else (),
            repeats=repeats,
            progress=lambda msg: typer.echo(msg, err=True),
        )
    except (GradingError, ManifestError) as exc:
        typer.echo(f"grader-qa failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    if out:
        write_report(report, out)
    else:
        typer.echo(json.dumps(report.to_json(), indent=2))
    for a in report.artifacts:
        if not a.as_expected:
            detail = a.error or "; ".join(a.problems + [f"flaky: {c}" for c in a.flaky_checks])
            typer.echo(f"UNEXPECTED {a.id} ({a.kind}): {detail}", err=True)
    score = report.mutation_score
    typer.echo(
        f"artifacts={len(report.artifacts)} ok={report.ok} "
        f"mutation_score={'n/a' if score is None else f'{score:.3f}'}",
        err=True,
    )
    raise typer.Exit(0 if report.ok else 1)


@app.command()
def report() -> None:
    """Generate a report from stored run directories (Stage 6)."""
    _not_implemented("report", "Stage 6")
