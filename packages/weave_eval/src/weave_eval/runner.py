"""Experiment runner behind ``weave-eval run`` (docs/WORKFLOW.md §3, steps 5 and 6).

Runs go one at a time in the order of the file. Each is a :class:`~weave_core.session.Session` that
also combines the agents' work, followed by hidden grading of the combined revision. The run
directories are the only state. Starting again therefore skips finished runs, grades the ones whose
grading did not finish, and works out the spend so far. A failure of the grading setup is never a
score (:mod:`weave_eval.grader_setup`): the run stays ungraded until a later try succeeds. If a
combination failed only because of edits outside the agents' areas, the rest is graded too, but that
diagnostic grade is stored apart and never makes the run a success. Nothing stored is overwritten or
deleted: a run that crashed stays, invalid, and to replace it one appends to ``runs``.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from weave_contracts.generated.run_manifest_schema import (
    ExperimentRecord,
    RunBudgets,
    RunConfiguration,
)
from weave_contracts.models import Budget, GradeResult, GraderRef, RunSummary
from weave_core.adapters.claude_code import ClaudeCodeAdapter
from weave_core.integration import ExportError, export_revision, read_record
from weave_core.runstore import RunNotFoundError, RunStore, StoredRun
from weave_core.sandbox.base import NetworkPolicy
from weave_core.sandbox.docker import DockerCli, ImageInfo
from weave_core.service_check import ServiceProbe
from weave_core.session import (
    AgentSpec,
    EnvironmentInput,
    SessionConfig,
    SessionError,
    SessionResult,
    launch_command,
    remove_run_containers,
    run_session,
)
from weave_eval.experiment import PROVIDERS, ExperimentError, LoadedExperiment, check_approval
from weave_eval.grader_setup import DockerSetup, GraderSetup, guarded_grade
from weave_eval.grading import GradingError, grade, grader_hash
from weave_eval.summary import spend_for_ceiling, summarize

EPSILON_USD = 1e-9


class RunsDirBusyError(ExperimentError):
    """Another process is running experiments there, so its unfinished run is not a crash."""


class Grader(Protocol):
    def __call__(
        self, env_dir: Path, artifact: Path, *, seeds: list[int], run_id: str
    ) -> GradeResult: ...


@dataclass(frozen=True)
class Collaborators:
    """What a test replaces."""

    session: Callable[[SessionConfig], SessionResult] = run_session
    grader: Grader = grade
    remove_containers: Callable[[str, Path], None] = remove_run_containers
    image_info: Callable[[str], ImageInfo | None] = field(
        default_factory=lambda: DockerCli().image_info
    )
    setup: GraderSetup = field(default_factory=DockerSetup)


def session_config(
    experiment: LoadedExperiment, run_id: str, config_id: str, runs_dir: Path, work_root: Path
) -> SessionConfig:
    """Everything one run needs, from the experiment file and the environment manifest."""
    d = experiment.definition
    config = experiment.configuration(config_id)
    limits = experiment.limits(config_id)
    options: dict[str, Any] = {k: v for k, v in d.agent.options.items() if v is not None}
    if d.agent.provider == ClaudeCodeAdapter.name and limits.cost_usd is not None:
        # The harness learns the cost only at the end, so the CLI has to enforce the cap.
        options["max_budget_usd"] = limits.cost_usd
    agents = [
        AgentSpec(
            agent_id=plan.agent_id,
            role=plan.role,
            adapter=PROVIDERS[d.agent.provider](),
            model=d.agent.model,
            prompt_file=plan.prompt_file,
            max_turns=limits.max_turns,
            extra=options,
        )
        for plan in experiment.plans[config_id]
    ]
    probe: ServiceProbe | None = None
    if (watched := d.agent.service_check) is not None:
        evidence = watched.evidence_command
        probe = ServiceProbe(
            watched.name, tuple(watched.command), tuple(evidence) if evidence else None
        )
    return SessionConfig(
        run_id=run_id,
        environment=EnvironmentInput.from_manifest(
            experiment.env_dir, experiment.manifest, content_hash=experiment.environment_hash
        ),
        agents=agents,
        configuration=RunConfiguration.model_validate(
            {
                "id": config.id,
                "agents": config.agents,
                "toggles": config.toggles.model_dump(mode="json"),
            }
        ),
        budgets=RunBudgets(
            per_agent=Budget(
                cost_usd=limits.cost_usd,
                tool_calls=limits.tool_calls,
                wall_clock_s=limits.wall_clock_s,
            ),
            # No total cost here: each agent's cap already bounds it. Enforced as a total, the small
            # overshoot of one agent would mark another, which stayed under its cap, as capped.
            total=Budget(wall_clock_s=limits.wall_clock_s),
            equivalence=d.budget.equivalence,
        ),
        runs_dir=runs_dir,
        work_root=work_root,
        image=d.agent.image,
        network=NetworkPolicy(d.agent.network),
        owned_paths={plan.agent_id: plan.owns for plan in experiment.plans[config_id]},
        decision_log=config.toggles.shared_context,
        service_probe=probe,
        experiment_id=d.id,
        experiment=ExperimentRecord(
            definition_hash=experiment.definition_hash,
            success_threshold=d.success_threshold,
            approval=d.approval,
            base_rates=d.agent.base_rates,
        ),
        seeds=d.grading_seeds,
        grader=GraderRef(
            version=experiment.manifest.grading.grader_version,
            hash=grader_hash(experiment.env_dir, experiment.manifest),
        ),
        labels={"experiment": d.id},
    )


class ExperimentRunner:
    def __init__(
        self,
        experiment: LoadedExperiment,
        runs_dir: Path,
        *,
        collaborators: Collaborators | None = None,
        log: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.experiment = experiment
        self.runs_dir = runs_dir.resolve()
        self.store = RunStore(self.runs_dir)
        self._do = collaborators or Collaborators()
        self._log = log

    # -- public -------------------------------------------------------------------------------

    def run(self, max_runs: int | None = None) -> list[RunSummary]:
        """Do what is left of the experiment, at most ``max_runs`` new runs. Returns a summary of
        every stored run. Raises :class:`ExperimentError` when it may not go on."""
        problems = check_approval(self.experiment)
        if problems:
            raise ExperimentError("this experiment may not start paid runs: " + "; ".join(problems))
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        with _lock(self.runs_dir):
            self._check_stored()
            self._finish_stored()
            started = 0
            for run_id, config_id in self.experiment.run_ids():
                if self._stored(run_id) is not None or self._dir(run_id).exists():
                    continue
                if max_runs is not None and started >= max_runs:
                    self._log(f"stopping after {started} new run(s), as asked")
                    break
                self._may_start(run_id, config_id)
                self._execute(run_id, config_id)
                started += 1
            return self.summaries()

    def summaries(self) -> list[RunSummary]:
        runs = [self._stored(run_id) for run_id, _ in self.experiment.run_ids()]
        return [summarize(run) for run in runs if run is not None]

    def spent_usd(self) -> float:
        """Spend so far, from the stored runs, valid or not, of every experiment that shares the
        ceiling."""
        budget = self.experiment.definition.budget
        ids = {self.experiment.definition.id, *(budget.shares_ceiling_with or [])}
        runs = [self.store.load(run_id) for run_id in self.store.list_runs()]
        try:
            return sum(spend_for_ceiling(r) for r in runs if r.manifest.experiment_id in ids)
        except ValueError as exc:
            raise ExperimentError(str(exc)) from exc

    # -- stored runs --------------------------------------------------------------------------

    def _dir(self, run_id: str) -> Path:
        return self.runs_dir / run_id

    def _stored(self, run_id: str) -> StoredRun | None:
        try:
            return self.store.load(run_id)
        except RunNotFoundError:
            return None

    def _check_stored(self) -> None:
        """Runs made under other settings must not be mixed with these."""
        e = self.experiment
        slots = {run_id for run_id, _ in e.run_ids()}
        for run_id in self.store.list_runs():
            manifest = self.store.load(run_id).manifest
            if manifest.experiment_id != e.definition.id:
                if run_id in slots:
                    raise ExperimentError(f"{run_id} exists and is not from this experiment")
                continue
            if run_id not in slots:
                raise ExperimentError(
                    f"stored run {run_id} is not in this file's run list. Append to the list, "
                    "never change it"
                )
            recorded = manifest.experiment.definition_hash if manifest.experiment else None
            if recorded != e.definition_hash:
                raise ExperimentError(
                    f"the settings changed since {run_id}. Restore them, or use a new experiment id"
                )
            grader = manifest.grader.hash if manifest.grader else None
            if manifest.environment.content_hash != e.environment_hash or grader != grader_hash(
                e.env_dir, e.manifest
            ):
                raise ExperimentError(
                    f"the environment or its grader changed since {run_id}. Restore it, or use a "
                    "new experiment id"
                )

    def _finish_stored(self) -> None:
        for run_id, _ in self.experiment.run_ids():
            run = self._stored(run_id)
            if run is None:
                if self._dir(run_id).exists():
                    self._log(f"{run_id}: no run.json, so it stopped before any agent started")
                continue
            if not run.finalized:
                # We hold the lock, so its harness is gone. Its agents may still be working.
                self._do.remove_containers(run_id, self.runs_dir)
                self._log(f"{run_id}: invalid, its harness stopped before the end")
            elif self._needs_grade(run):
                error = self._grade(run)
                if error is not None:
                    self._log(f"{run_id}: still ungraded: {error}")

    # -- new runs -----------------------------------------------------------------------------

    def _may_start(self, run_id: str, config_id: str) -> None:
        e = self.experiment
        invalid = [
            run_id
            for run_id, _ in e.run_ids()
            if self._dir(run_id).exists()
            and ((run := self._stored(run_id)) is None or not summarize(run).valid)
        ]
        if len(invalid) > e.definition.max_invalid_runs:
            raise ExperimentError(
                f"not starting {run_id}: {len(invalid)} invalid run(s) ({', '.join(invalid)}), "
                f"the limit is {e.definition.max_invalid_runs}"
            )
        self._check_image(run_id)
        try:
            self._do.setup.images(e.env_dir)
        except GradingError as exc:  # do not pay for a run that could not be graded
            raise ExperimentError(f"not starting {run_id}: {exc}") from exc
        ceiling = e.definition.budget.ceiling_usd
        if ceiling is not None:
            cap = e.run_cap_usd(config_id)
            if cap is None:
                raise ExperimentError(f"not starting {run_id}: {config_id} has no spending cap")
            spent = self.spent_usd()
            if spent + cap > ceiling + EPSILON_USD:
                raise ExperimentError(
                    f"not starting {run_id}: USD {spent:.4f} spent (unknown costs count as the "
                    f"full cap) plus its cap of USD {cap:.4f} would pass the ceiling of "
                    f"USD {ceiling:.4f}"
                )
        if not e.scripted:
            agent = session_config(e, run_id, config_id, self.runs_dir, self.runs_dir).agents[0]
            missing = [n for n in launch_command(agent).credential_env if not os.environ.get(n)]
            if missing:
                raise ExperimentError(f"not starting {run_id}: {', '.join(missing)} is not set")

    def _check_image(self, next_run: str) -> None:
        """All runs of an experiment use the same image. A tag can be rebuilt between two runs."""
        name = self.experiment.definition.agent.image
        used = {
            image.digest: run_id
            for run_id, _ in self.experiment.run_ids()
            if (run := self._stored(run_id)) is not None
            for image in run.manifest.container_images
            if image.name == name
        }
        if not used:
            return
        try:
            info = self._do.image_info(name)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ExperimentError(f"cannot inspect image {name}: {exc}") from exc
        if info is None:
            raise ExperimentError(f"not starting {next_run}: image {name} not found locally")
        for digest, run_id in used.items():
            if digest != info.id:
                raise ExperimentError(
                    f"not starting {next_run}: the image {name} is now {info.id}, but {run_id} "
                    f"used {digest}. Restore that image, or use a new experiment id"
                )

    def _execute(self, run_id: str, config_id: str) -> None:
        self._log(f"{run_id}: starting {config_id}")
        with tempfile.TemporaryDirectory(prefix="weave-run-", ignore_cleanup_errors=True) as tmp:
            # A new directory per run. Docker Desktop can fail to see one that was deleted and made
            # again at the same path.
            work_root = Path(tmp).resolve() / "work"
            config = session_config(self.experiment, run_id, config_id, self.runs_dir, work_root)
            try:
                result = self._do.session(config)
            except SessionError as exc:
                raise ExperimentError(f"{run_id} cannot start: {exc}") from exc
            except Exception as exc:
                raise ExperimentError(
                    f"{run_id} stopped on a harness error; it is kept as invalid: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
        if result.error is not None:
            self._log(f"{run_id}: {result.error}")
        run = self.store.load(run_id)
        self._log(f"{run_id}: agents done ({run.manifest.outcome})")
        if self._needs_grade(run):
            error = self._grade(run)
            if error is not None:
                # Do not spend more while the grader does not work.
                raise ExperimentError(
                    f"{run_id} is stored but could not be graded: {error}. "
                    "Run the same command again to retry its grading and go on"
                )

    # -- grading ------------------------------------------------------------------------------

    def _needs_grade(self, run: StoredRun) -> bool:
        return (
            run.finalized
            and not run.graded
            and not run.diagnosed
            and run.manifest.outcome == "completed"
            and gradable_revision(run) is not None
        )

    def _grade(self, run: StoredRun) -> str | None:
        """Grade the run's revision and store the result. Returns why it could not."""
        run_id = run.manifest.run_id
        diagnostic = run.manifest.integration.status == "combination_failed"
        kind = "diagnostic" if diagnostic else "result"
        self._log(f"{run_id}: grading" + (" without the out-of-area edits" if diagnostic else ""))
        record: dict[str, Any] = {"kind": kind, "started_at": datetime.now(UTC).isoformat()}
        env_dir = self.experiment.env_dir
        error: str | None = None
        try:
            result = guarded_grade(
                env_dir,
                lambda: grade_stored(env_dir, run, self._do.grader),
                self._do.setup,
                record,
            )
        except (GradingError, ExportError, OSError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        self.store.add_grading_attempt(
            run.layout, {**record, "ended_at": datetime.now(UTC).isoformat(), "error": error}
        )
        if error is None:
            self.store.write_grade(run.layout, result, diagnostic=diagnostic)
        return error


def gradable_revision(run: StoredRun) -> tuple[Literal["result", "diagnostic"], str] | None:
    """What to grade: the combined revision or, if the only problem was edits outside the agents'
    areas, the revision without them."""
    integration = run.manifest.integration
    if integration.revision is not None:
        return "result", integration.revision
    if integration.status != "combination_failed":
        return None
    revision = (read_record(run.layout.integration) or {}).get("diagnostic_revision")
    return None if revision is None else ("diagnostic", revision)


def grade_stored(env_dir: Path, run: StoredRun, grader: Grader = grade) -> GradeResult:
    """Grade a stored run's :func:`gradable_revision` with its recorded seeds. Writes nothing."""
    found = gradable_revision(run)
    if found is None:
        raise GradingError(f"run {run.manifest.run_id} has no revision to grade")
    _, revision = found
    with tempfile.TemporaryDirectory(prefix="weave-artifact-") as tmp:
        artifact = Path(tmp) / "artifact"
        export_revision(run.layout.repo, revision, artifact)
        return grader(env_dir, artifact, seeds=list(run.manifest.seeds), run_id=run.manifest.run_id)


@contextmanager
def _lock(runs_dir: Path) -> Iterator[None]:
    """One runner per runs directory, so that two cannot both spend the same remaining budget."""
    with (runs_dir / ".weave-eval.lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunsDirBusyError(f"another weave-eval run is using {runs_dir}") from None
        yield
