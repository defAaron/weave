"""``weave-eval``: run environments, experiments, grader QA, and reports headlessly.

The CLI runs without the workspace UI or any database (docs/ARCHITECTURE.md). Commands that
belong to later roadmap stages exit with status 2 and say which stage implements them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from weave_eval import __version__
from weave_eval.env.manifest import Severity, compute_content_hash, validate_environment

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
def run() -> None:
    """Execute a configured run or experiment (Stage 5)."""
    _not_implemented("run", "Stage 5")


@app.command()
def grade() -> None:
    """Grade a final artifact with the environment's hidden grader (Stage 2)."""
    _not_implemented("grade", "Stage 2")


@app.command("grader-qa")
def grader_qa() -> None:
    """Score the grader QA corpus and measure flakiness (Stage 4)."""
    _not_implemented("grader-qa", "Stage 4")


@app.command()
def report() -> None:
    """Generate a report from stored run directories (Stage 6)."""
    _not_implemented("report", "Stage 6")
