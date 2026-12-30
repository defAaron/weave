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
from weave_eval.design_check import DesignCheckRunner, load_check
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


@app.command("design-check")
def design_check(
    check_file: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, resolve_path=True, help="Design check YAML."),
    ],
    runs_dir: Annotated[
        Path, typer.Option(help="Where run directories are stored.", file_okay=False)
    ] = Path("runs"),
    max_repeats: Annotated[
        int | None, typer.Option(min=0, help="Do at most this many repeats now, then stop.")
    ] = None,
) -> None:
    """Agents design an open interface in two rounds, without code. A person judges the files."""
    try:
        runner = DesignCheckRunner(
            load_check(check_file), runs_dir, log=lambda message: typer.echo(message, err=True)
        )
        repeats = runner.run(max_repeats)
    except ExperimentError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    for r in repeats:
        if r.problem is not None:
            typer.echo(f"repeat {r.number}: not judged ({r.problem})")
        else:
            note = f" (no final file from: {', '.join(r.missing)})" if r.missing else ""
            typer.echo(f"repeat {r.number}: judge the files in {r.copies / 'final'}{note}")
    for line in runner.out_of_area():
        typer.echo(line)
    typer.echo(f"spent: USD {runner.spent_usd():.4f}")
    usable, wanted = sum(r.problem is None for r in repeats), runner.check.definition.repeats
    typer.echo(f"usable repeats: {usable} of {wanted}")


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


RunsDir = Annotated[Path, typer.Option(help="Where run directories are stored.", file_okay=False)]


@app.command()
def metrics(
    experiment: Annotated[
        list[str], typer.Option(help="Experiment id to include; repeat for several.")
    ],
    runs_dir: RunsDir = Path("runs"),
    reference: Annotated[
        str | None, typer.Option(help="Denominator configuration for token ratios.")
    ] = None,
    labeler: Annotated[
        str | None, typer.Option(help="Primary labeler (default: first by name).")
    ] = None,
    resamples: Annotated[int, typer.Option(min=1, help="Bootstrap resamples.")] = 10000,
    seed: Annotated[int, typer.Option(help="Bootstrap seed.")] = 20261221,
    confidence: Annotated[
        float, typer.Option(min=0.5, max=0.999, help="Confidence level of the intervals.")
    ] = 0.95,
    out: Annotated[
        Path | None, typer.Option(dir_okay=False, help="Write here, not stdout.")
    ] = None,
) -> None:
    """Compute per-configuration metrics with bootstrap intervals from stored runs only."""
    from weave_contracts.models import BootstrapSettings
    from weave_core.runstore import RunStore
    from weave_eval.metrics import compute_metrics

    settings = BootstrapSettings(
        resamples=resamples, seed=seed, confidence=confidence, method="percentile"
    )
    try:
        result = compute_metrics(
            RunStore(runs_dir),
            experiment_ids=experiment,
            settings=settings,
            reference=reference,
            labeler=labeler,
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    if not result.runs:
        typer.echo(f"error: no runs of {', '.join(experiment)} in {runs_dir}", err=True)
        raise typer.Exit(1)
    text = json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {out} ({len(result.runs)} runs)", err=True)
    if result.synthetic:
        typer.echo(
            "Scripted agents: these metrics test the pipeline and are not results.", err=True
        )


@app.command()
def report(
    metrics_file: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, help="Output of weave-eval metrics."),
    ],
    runs_dir: Annotated[
        Path | None,
        typer.Option(file_okay=False, help="Also report failure labels stored with these runs."),
    ] = None,
    labeler: Annotated[
        str | None,
        typer.Option(help="Use only this labeler's labels (default: first by name per run)."),
    ] = None,
    fmt: Annotated[str, typer.Option("--format", help="md or html.")] = "md",
    title: Annotated[str | None, typer.Option(help="Report title.")] = None,
    out: Annotated[
        Path | None, typer.Option(dir_okay=False, help="Write here, not stdout.")
    ] = None,
) -> None:
    """Render a metrics file, and optionally failure labels, as Markdown or HTML."""
    from weave_contracts.models import ExperimentMetrics, RunLabels
    from weave_contracts.schemas import validate
    from weave_eval.labels import read_labels
    from weave_eval.report import render_html, render_markdown

    if fmt not in ("md", "html"):
        typer.echo("error: --format must be md or html", err=True)
        raise typer.Exit(2)
    data = json.loads(metrics_file.read_text(encoding="utf-8"))
    validate("experiment-metrics", data)
    result = ExperimentMetrics.model_validate(data)
    labels: dict[str, list[RunLabels]] | None = None
    if runs_dir is not None:
        from weave_core.runstore import RunStore

        store = RunStore(runs_dir)
        labels = {}  # by configuration, as the report groups them
        for run_id in result.runs:
            found = read_labels(runs_dir, run_id)
            # One labeler per run, so double-labeled runs are not counted twice.
            chosen = [x for x in found if x.labeler == labeler] if labeler else found[:1]
            if chosen:
                config = store.load(run_id).manifest.configuration.id
                labels.setdefault(config, []).extend(chosen)
    render = render_html if fmt == "html" else render_markdown
    text = render(result, labels=labels, title=title)
    if out is None:
        typer.echo(text, nl=not text.endswith("\n"))
    else:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {out}", err=True)


label_app = typer.Typer(
    help="Label a stored run: failure causes and true conflicts, before any detector output.",
    no_args_is_help=True,
)
app.add_typer(label_app, name="label")


@label_app.command("show")
def label_show(run_id: str, runs_dir: RunsDir = Path("runs")) -> None:
    """Print the run's timeline and which files each agent changed for every failed check.

    Never shows detector output, so it can be used before labeling true conflicts."""
    from weave_core.runstore import RunStore
    from weave_eval.timeline import (
        PAYMENTS_V1_REQUIREMENT_OWNERS,
        RunReadError,
        check_file_map,
        render_check_files,
        render_timeline,
        timeline,
    )

    store = RunStore(runs_dir)
    typer.echo(render_timeline(timeline(store, run_id)))
    env = store.load(run_id).manifest.environment.id
    owners = PAYMENTS_V1_REQUIREMENT_OWNERS if env == "payments-v1" else {}
    try:
        items = check_file_map(store, run_id, requirement_owners=owners)
    except RunReadError as exc:  # no grade yet: the timeline alone is still useful
        typer.echo(f"(no failed-check map: {exc})")
        return
    typer.echo(render_check_files(items))


@label_app.command("draft")
def label_draft(
    run_id: str,
    labeler: Annotated[str, typer.Option(help="Your labeler id, e.g. aaron.")],
    out: Annotated[Path, typer.Option(dir_okay=False, help="Draft file to edit (JSON or YAML).")],
    runs_dir: RunsDir = Path("runs"),
) -> None:
    """Write a draft with only what the trace shows directly; edit it, then `label write` it."""
    from datetime import UTC, datetime

    import yaml

    from weave_core.runstore import RunStore
    from weave_eval.labels import draft_labels, labels_json

    if out.exists():
        typer.echo(f"error: {out} exists", err=True)
        raise typer.Exit(1)
    draft = labels_json(draft_labels(RunStore(runs_dir), run_id, labeler, now=datetime.now(UTC)))
    if out.suffix in (".yaml", ".yml"):
        out.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")
    else:
        out.write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8")
    typer.echo(f"wrote {out}")


@label_app.command("write")
def label_write(
    labels_file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    runs_dir: RunsDir = Path("runs"),
) -> None:
    """Validate a labels file and store it beside the run. Never overwrites."""
    from weave_core.runstore import RunStore
    from weave_eval.labels import LabelsError, load_labels_file, write_labels

    try:
        path = write_labels(runs_dir, RunStore(runs_dir), load_labels_file(labels_file))
    except (LabelsError, FileExistsError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"wrote {path}")
