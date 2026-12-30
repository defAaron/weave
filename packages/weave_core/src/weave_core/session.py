"""Session orchestration: run N agents for one run (docs/ARCHITECTURE.md § Data flows: Experiment
run, steps 2-5). Used by the experiment runner and the workspace; it never grades.

Flow of :meth:`Session.run`:

1. **Preflight** (nothing is written if it fails; raises :class:`SessionError`): ids, prompt files,
   path overlaps (the work root may not overlap the run directory or a grader-only path; no
   grader-only path may lie inside the environment repo), and the sandbox image exists locally.
2. **Run directory** via :class:`~weave_core.runstore.RunStore` (``outcome: running``) and one
   capability matrix per provider.
3. **Base repository**: the environment's ``repo/`` is materialized into ``runs/<id>/repo.git``
   with a reproducible commit, checked against the manifest's pinned ``repo.commit`` if set.
4. **Per agent**: an independent clone in ``<work_root>/<run_id>/<agent>/repo`` and a staging
   directory ``<work_root>/<run_id>/<agent>/input`` holding a copy of the prompt file only (so no
   sibling of the prompt is ever mounted). The sandbox mounts the clone read-write at
   ``/workspace``, the input directory read-only at ``/weave/input``, and the adapter's support
   files read-only. Its runner forbids the environment's grader-only paths, every other agent's
   clone and input, and the run directory (plus every Docker socket, always).
5. **Launch**: all sandboxes start concurrently, one reader thread per agent. Each stdout line goes
   through :class:`~weave_core.trace.TraceRecorder` (``stdout.log`` and ``trace.jsonl``) and every
   parsed event is charged to the agent's :class:`~weave_core.budget.AgentBudget`, which also
   charges the run's :class:`~weave_core.budget.SharedBudget` total.
6. **Supervision** (the calling thread, which alone issues ``docker kill``/``pause`` and runs git on
   clones): wall-clock checks, kills on budget or timeout violations, periodic snapshots, and
   finalization of each agent as it exits.
7. **Per exited agent**: final snapshot, ``final.patch``, a ``termination`` trace event and the
   termination reason in ``run.json``.
8. **Combination**, and the decision log is stored, if the configuration asks for them (below).
9. :meth:`RunStore.finalize <weave_core.runstore.RunStore.finalize>`, then :meth:`Session.cleanup`.

Policies:

- **Snapshots are harness-owned.** A periodic snapshot pauses the container (``docker pause``) so
  the agent cannot swap files for symlinks mid-read, drops every ``refs/weave/snapshots/*`` ref in
  the clone (the agent may have forged some), takes the snapshot, exports it to the run repository
  (``refs/agents/<id>/snapshots/<n>``), then unpauses. A snapshot is skipped (and an ``error``
  event recorded) if the container cannot be paused while it is still running. The final snapshot
  is taken after the container has exited. ``snapshots.jsonl`` and the run repository are the
  authoritative record; refs inside the clone are never trusted.
- **Combination.** If :attr:`SessionConfig.owned_paths` is set, the agents' final snapshots are
  combined (:mod:`weave_core.integration`) after the last agent stops and before the run becomes
  read-only. The result goes to ``integration/combination.json`` and the manifest's ``integration``
  field. Agents that stopped early are combined like any other. An agent without a final snapshot
  has no revision to combine, so the combination fails. A failed combination is an ordinary outcome
  of a ``completed`` run; a crash of the combining code is an ``environment_failure``.
- **Decision log.** If :attr:`SessionConfig.decision_log` is set, every agent of the run gets the
  same log file (:mod:`weave_core.decision_log`). It is copied into the run directory at the end.
- **Watched service.** If :attr:`SessionConfig.service_probe` is set, the harness checks during the
  run whether a service of the image, such as the agent's database, still accepts connections
  (:mod:`weave_core.service_check`). The result is a label of its own, ``service_check`` in the
  agent's record. Losing the service never changes the termination reason or the run outcome, and
  nothing restarts it.
- **Termination reasons.** A budget or wall-clock violation (``budget_exhausted``/``timeout``) or a
  session stop (``killed``) wins over the exit code. Next comes a stop the provider reported itself
  (its own cost or turn limit, or an API failure). Otherwise exit code 0 is ``completed``, 125
  (``docker run`` itself failed) is ``environment_failure``, anything else is ``error``. A sandbox
  that cannot be started (refused spec, missing credential, Docker failure) is
  ``environment_failure``. ``termination_detail`` names the limit or provider error. Wall-clock
  time is measured from the launch of the session.
- **Startup failure of one agent.** Default ``on_startup_failure="continue"``: the other agents
  run to completion; ``"abort"`` kills them (``killed``). Either way the run outcome is
  ``environment_failure``.
- **Run outcome.** ``environment_failure`` if the base repository could not be prepared or any agent
  ended with ``environment_failure``; ``aborted`` if the harness itself failed or was interrupted
  during supervision; otherwise ``completed`` (agents that errored or ran out of budget are agent
  outcomes, recorded per agent).
- **Harness failure** (best effort). Setup failures after the run directory exists record
  ``environment_failure`` for every agent, finalize the run, and are reported in
  :attr:`SessionResult.error`. An exception or interrupt during supervision kills every running
  sandbox, records ``killed`` for agents not yet terminated (still attempting final snapshots),
  finalizes the run as ``aborted``, and re-raises.
- **Cleanup** is idempotent: running sandboxes are closed, any container or network labelled with
  this run id is removed, and the work directory is deleted unless ``keep_workdirs`` is set.
- A failed final snapshot (for example, the agent destroyed its ``.git``) is recorded as an
  ``error`` event; ``final.patch`` is then absent rather than an empty, misleading patch.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol

from weave_contracts.generated.run_manifest_schema import (
    ApprovalPolicy,
    ExperimentRecord,
    RunBudgets,
    RunConfiguration,
)
from weave_contracts.models import (
    Budget,
    EnvironmentManifest,
    EnvironmentRef,
    GraderRef,
    RunManifest,
)
from weave_core import __version__
from weave_core.adapters.base import (
    INPUT_DIR,
    PROVIDER_STOP,
    WORKSPACE,
    AgentLaunchSpec,
    LaunchCommand,
    ProviderAdapter,
)
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.budget.base import TerminationReason
from weave_core.budget.enforcer import AgentBudget, BudgetLimits, SharedBudget, Violation
from weave_core.capabilities import CapabilityMatrix
from weave_core.decision_log import LOG_ENV, LOG_TARGET, DecisionLog
from weave_core.integration import (
    PROCEDURE,
    AgentRevision,
    CombinationResult,
    combine,
    write_record,
)
from weave_core.layout import AGENT_ID_RE, RUN_ID_RE, AgentLayout, RunLayout, check_id
from weave_core.runstore import FinalOutcome, RunStore, write_json_atomic
from weave_core.sandbox.base import (
    Mount,
    NetworkPolicy,
    Resources,
    SandboxProcess,
    SandboxSpec,
)
from weave_core.sandbox.docker import (
    AGENT_SANDBOX_IMAGE,
    DockerCli,
    DockerSandboxRunner,
    ImageInfo,
    SandboxOptions,
)
from weave_core.service_check import ServiceMonitor, ServiceProbe, unchecked
from weave_core.trace.recorder import TraceRecorder
from weave_core.worktrees.base import AgentCopy, BaseRepo, Snapshot
from weave_core.worktrees.git import GitWorktreeManager, append_snapshot_record

DEFAULT_GRADER_ONLY: tuple[str, ...] = ("hidden", "reference", "mutants")
"""Always forbidden under the environment root, in addition to the manifest's list."""

DOCKER_RUN_FAILED = 125
"""Exit code of ``docker run`` when Docker itself fails to create or start the container."""

RUNS_DIR_LABEL = "runs-dir"
"""Container label (with the ``weave.`` prefix) that says which runs directory a run belongs to."""

PAUSE_FAILURE_EXIT_GRACE_S = 5.0
"""Seconds to let an exiting container finish when ``docker pause`` fails during a snapshot."""

LOG_CHECK_INTERVAL_S = 2.0
"""Seconds between checks of the decision log for rewritten entries."""

PROMPT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

StartupPolicy = Literal["continue", "abort"]


class SessionError(RuntimeError):
    """The session refused to start (nothing was written)."""


# --------------------------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------------------------


class SessionAdapter(ProviderAdapter, Protocol):
    """A provider adapter plus the host files it needs mounted read-only in the sandbox."""

    def support_files(self) -> Mapping[PurePosixPath, Path]: ...


@dataclass(frozen=True)
class EnvironmentInput:
    """The environment as the session needs it. Build it with :meth:`from_manifest` from an
    already-loaded manifest, or directly from a plain repository directory."""

    repo_dir: Path
    ref: EnvironmentRef
    grader_only: tuple[Path, ...] = ()
    """Absolute host paths only the grader may read; never mounted into a sandbox."""
    root: Path | None = None
    """Environment root; ``hidden/``, ``reference/`` and ``mutants/`` under it are always
    forbidden too."""
    expected_commit: str | None = None
    """Pinned base commit (manifest ``repo.commit``); the materialized commit must match."""

    @classmethod
    def from_manifest(
        cls, env_dir: Path, manifest: EnvironmentManifest, *, content_hash: str | None = None
    ) -> EnvironmentInput:
        """``content_hash`` overrides the manifest's (required when the manifest has none, e.g. an
        unfrozen environment whose hash the environment loader computed)."""
        digest = content_hash or manifest.content_hash
        if digest is None:
            raise ValueError(
                f"environment {manifest.id} has no content hash; pass the loader's content_hash"
            )
        return cls(
            repo_dir=env_dir / manifest.repo.path,
            ref=EnvironmentRef(id=manifest.id, version=manifest.version, content_hash=digest),
            grader_only=tuple(env_dir / p for p in manifest.grader_only_paths),
            root=env_dir,
            expected_commit=manifest.repo.commit,
        )

    def forbidden(self) -> tuple[Path, ...]:
        paths = list(self.grader_only)
        if self.root is not None:
            paths += [self.root / name for name in DEFAULT_GRADER_ONLY]
        return tuple(dict.fromkeys(p.absolute() for p in paths))


@dataclass(frozen=True)
class AgentSpec:
    agent_id: str
    role: str
    adapter: SessionAdapter
    model: str
    prompt_file: Path
    """Host file with the agent's instructions (for the scripted provider: its JSON program).
    Only a copy of this file is mounted, at ``/weave/input/<name>``."""
    budget: Budget | None = None
    """Per-agent limits; ``None`` uses the run's ``budgets.per_agent``."""
    max_turns: int | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)
    resources: Resources = field(default_factory=Resources)


def default_approval_policy() -> ApprovalPolicy:
    return ApprovalPolicy(kind="none", description="No interventions.", params={})


@dataclass(frozen=True)
class SessionConfig:
    run_id: str
    environment: EnvironmentInput
    agents: Sequence[AgentSpec]
    configuration: RunConfiguration
    budgets: RunBudgets
    runs_dir: Path
    work_root: Path
    """Clones and staged inputs live in ``<work_root>/<run_id>/``; removed by cleanup."""
    image: str = AGENT_SANDBOX_IMAGE
    network: NetworkPolicy = field(default_factory=NetworkPolicy)
    snapshot_interval_s: float | None = 60.0
    """Seconds between periodic snapshots; ``None`` takes only the final snapshot."""
    owned_paths: Mapping[str, Sequence[str]] | None = None
    """Globs each agent may change, by agent id. Set: combine the agents' revisions into one after
    they stop. ``None``: leave the run uncombined."""
    decision_log: bool = False
    """Give all agents of the run one shared log file, with its path in ``WEAVE_DECISION_LOG``."""
    service_probe: ServiceProbe | None = None
    """How to check the service that the image starts for each agent. ``None``: not watched."""
    experiment_id: str | None = None
    experiment: ExperimentRecord | None = None
    """What the experiment file fixed for this run, recorded in the manifest."""
    seeds: Sequence[int] = ()
    approval_policy: ApprovalPolicy = field(default_factory=default_approval_policy)
    grader: GraderRef | None = None
    labels: Mapping[str, str] = field(default_factory=dict)
    """Extra container labels (keys get a ``weave.`` prefix); ``weave.run``,
    ``weave.agent``, and ``weave.runs-dir`` are always set."""
    sandbox_options: SandboxOptions = field(default_factory=SandboxOptions)
    on_startup_failure: StartupPolicy = "continue"
    keep_workdirs: bool = False
    poll_interval_s: float = 0.1
    stop_grace_s: float = 30.0
    """After a kill, how long to wait for the agent's output to end before forcing it."""
    fsync: bool = True


# --------------------------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentResult:
    agent_id: str
    termination_reason: TerminationReason
    exit_code: int | None
    violation: Violation | None
    snapshots: tuple[Snapshot, ...]
    final_patch: Path | None
    """``agents/<id>/final.patch``, or ``None`` if the final snapshot failed."""
    error: str | None = None
    termination_detail: str | None = None


@dataclass(frozen=True)
class SessionResult:
    run_id: str
    layout: RunLayout
    outcome: FinalOutcome
    base_commit: str | None
    agents: Mapping[str, AgentResult]
    error: str | None = None
    combination: CombinationResult | None = None


# --------------------------------------------------------------------------------------------
# Pure construction (unit-tested without Docker)
# --------------------------------------------------------------------------------------------


def _overlaps(a: Path, b: Path) -> bool:
    ra, rb = a.resolve(), b.resolve()
    return ra == rb or ra in rb.parents or rb in ra.parents


def agent_work_dirs(work_root: Path, run_id: str, agent_id: str) -> tuple[Path, Path]:
    """``(clone, input)`` directories for one agent."""
    base = work_root / run_id / agent_id
    return base / "repo", base / "input"


def shared_log_path(work_root: Path, run_id: str) -> Path:
    """The run's decision log on the host. No agent id starts with ``_``, so it cannot collide."""
    return work_root / run_id / "_shared" / LOG_TARGET.name


def forbidden_roots(
    environment: EnvironmentInput, run_root: Path, others: Iterable[Path]
) -> list[Path]:
    """What one agent's runner must refuse to mount: the environment's grader-only paths, the
    other agents' clones and inputs (``others``), and the run directory."""
    return list(dict.fromkeys([*environment.forbidden(), *others, run_root]))


def launch_command(agent: AgentSpec) -> LaunchCommand:
    """The agent's command. The sandbox runs it and the run manifest records its ``settings``."""
    return agent.adapter.build_command(
        AgentLaunchSpec(
            agent_id=agent.agent_id,
            role=agent.role,
            model=agent.model,
            prompt_file=INPUT_DIR / agent.prompt_file.name,
            workdir=WORKSPACE,
            max_turns=agent.max_turns,
            extra=agent.extra,
        )
    )


def build_sandbox_spec(
    agent: AgentSpec,
    *,
    run_id: str,
    clone: Path,
    input_dir: Path,
    image: str,
    network: NetworkPolicy,
    labels: Mapping[str, str] | None = None,
    decision_log: Path | None = None,
) -> SandboxSpec:
    """The agent's sandbox: own clone rw at /workspace, staged prompt ro at /weave/input, adapter
    support files ro, and the run's shared decision log (if any) rw.
    Credentials and the egress allowlist come from the adapter's command."""
    command = launch_command(agent)
    mounts = [
        Mount(clone, WORKSPACE, read_only=False),
        Mount(input_dir, INPUT_DIR, read_only=True),
        *(
            Mount(host, target, read_only=True)
            for target, host in sorted(agent.adapter.support_files().items())
        ),
    ]
    env = dict(command.env)
    if decision_log is not None:
        mounts.append(Mount(decision_log, LOG_TARGET, read_only=False))
        env[LOG_ENV] = str(LOG_TARGET)
    if network.mode == "provider_only":
        hosts = tuple(dict.fromkeys([*network.allowed_hosts, *command.allowed_hosts]))
        network = NetworkPolicy("provider_only", hosts)
    return SandboxSpec(
        name=agent.agent_id[:41],
        image=image,
        argv=list(command.argv),
        workdir=WORKSPACE,
        mounts=mounts,
        env=env,
        credential_env=list(command.credential_env),
        network=network,
        resources=agent.resources,
        labels={**(labels or {}), "run": run_id, "agent": agent.agent_id},
    )


def base_commit_message(ref: EnvironmentRef) -> str:
    """Commit message of the materialized base commit. The commit hash depends on it, so anything
    that pins ``repo.commit`` in a manifest must materialize with this message."""
    return f"{ref.id} {ref.version} initial repository"


def combine_agents(
    run_repo: Path,
    base_commit: str,
    finals: Mapping[str, str | None],
    owned_paths: Mapping[str, Sequence[str]],
) -> tuple[CombinationResult | None, str | None]:
    """Combine final snapshots, in the order of ``finals`` (agent id to commit). Returns the result
    and why it failed. Without every commit there is nothing to apply, and so no result."""
    missing = [agent_id for agent_id, commit in finals.items() if commit is None]
    if missing:
        return None, f"no final snapshot of: {', '.join(missing)}"
    revisions = [
        AgentRevision(agent_id, tuple(owned_paths[agent_id]), commit)
        for agent_id, commit in finals.items()
        if commit is not None
    ]
    result = combine(run_repo, base_commit, revisions)
    if result.status == "combined":
        return result, None
    shown = [
        f"{p.kind} {p.path} ({', '.join(p.agent_ids)}): {p.detail}" for p in result.problems[:5]
    ]
    if len(result.problems) > len(shown):
        shown.append(f"and {len(result.problems) - len(shown)} more")
    # Paths are bytes to git; the manifest is UTF-8.
    return result, "; ".join(shown).encode("utf-8", "backslashreplace").decode("utf-8")


def termination_for_exit(exit_code: int | None) -> TerminationReason:
    if exit_code == 0:
        return "completed"
    if exit_code == DOCKER_RUN_FAILED:
        return "environment_failure"
    return "error"


# --------------------------------------------------------------------------------------------
# Runtime protocols
# --------------------------------------------------------------------------------------------


class SessionProcess(SandboxProcess, Protocol):
    def pause(self) -> bool: ...

    def unpause(self) -> None: ...

    def run_inside(self, argv: Sequence[str], timeout: float) -> str | None: ...

    def close(self) -> None: ...


class SessionRunner(Protocol):
    def start(self, spec: SandboxSpec, *, audit_log: Path, stderr_log: Path) -> SessionProcess: ...


RunnerFactory = Callable[[Sequence[Path]], SessionRunner]


# --------------------------------------------------------------------------------------------
# Session
# --------------------------------------------------------------------------------------------


@dataclass
class _Agent:
    spec: AgentSpec
    layout: AgentLayout
    clone: Path
    input_dir: Path
    capabilities: CapabilityMatrix
    copy: AgentCopy | None = None
    sandbox: SandboxSpec | None = None
    runner: SessionRunner | None = None
    recorder: TraceRecorder | None = None
    budget: AgentBudget | None = None
    thread: threading.Thread | None = None
    proc: SessionProcess | None = None
    start_error: str | None = None
    reader_error: str | None = None
    exit_code: int | None = None
    stop_request: TerminationReason | None = None
    stop_reason: TerminationReason | None = None
    kill_sent_at: float | None = None
    forced: bool = False
    provider_stop: Mapping[str, Any] | None = None
    monitor: ServiceMonitor | None = None
    next_snapshot_at: float = 0.0
    snapshots: list[Snapshot] = field(default_factory=list)
    final_patch: Path | None = None
    final_commit: str | None = None
    errors: list[str] = field(default_factory=list)
    result: AgentResult | None = None


def _rmtree(path: Path) -> None:
    def onerror(func: Callable[..., Any], target: str, _exc: Any) -> None:
        parent = os.path.dirname(target)
        for p in (parent, target):
            if not os.path.islink(p):
                os.chmod(p, stat.S_IRWXU)
        func(target)

    if path.exists() or path.is_symlink():
        shutil.rmtree(path, onerror=onerror)


class Session:
    """Runs one :class:`SessionConfig`. Use :meth:`run` once; :meth:`stop` may be called from any
    thread; :meth:`cleanup` is idempotent (``run`` calls it)."""

    def __init__(
        self,
        config: SessionConfig,
        *,
        store: RunStore | None = None,
        worktrees: GitWorktreeManager | None = None,
        runner_factory: RunnerFactory | None = None,
        image_info: Callable[[str], ImageInfo | None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.store = store or RunStore(config.runs_dir)
        self.worktrees = worktrees or GitWorktreeManager()
        self._cli = DockerCli()
        self._runner_factory: RunnerFactory = runner_factory or self._docker_runner
        self._image_info = image_info or self._cli.image_info
        self._clock = clock or (lambda: datetime.now(UTC))
        try:
            self.layout = RunLayout.for_run(config.runs_dir, config.run_id)
        except ValueError as exc:
            raise SessionError(str(exc)) from exc
        self.work_dir = config.work_root / config.run_id
        self.base: BaseRepo | None = None
        self._log: DecisionLog | None = None
        self._log_checked_at = 0.0
        self._combination: CombinationResult | None = None
        self._agents: dict[str, _Agent] = {}
        self._stop_all: TerminationReason | None = None
        self._stop_lock = threading.Lock()
        self._started = False
        self._cleaned = False
        self._owns_work_dir = False
        self._owns_work_root = False

    def _docker_runner(self, forbidden: Sequence[Path]) -> SessionRunner:
        return DockerSandboxRunner(forbidden, options=self.config.sandbox_options)

    # -- public ---------------------------------------------------------------------------

    def stop(self, reason: TerminationReason = "killed") -> None:
        """Ask the session to stop every agent (handled by the supervising thread)."""
        with self._stop_lock:
            if self._stop_all is None:
                self._stop_all = reason

    def run(self) -> SessionResult:
        if self._started:
            raise SessionError("a session runs once")
        self._started = True
        manifest = self._preflight()
        try:
            return self._run(manifest)
        finally:
            self.cleanup()

    def cleanup(self) -> None:
        """Close sandboxes, remove leftover labelled Docker resources and the work directory."""
        for agent in self._agents.values():
            if agent.proc is not None:
                try:
                    agent.proc.close()
                except Exception as exc:
                    agent.errors.append(f"close failed: {exc}")
        if self._owns_work_dir and not self._cleaned:
            self._sweep_docker()
        if self._owns_work_dir and not self.config.keep_workdirs:
            _rmtree(self.work_dir)
            root = self.config.work_root
            if self._owns_work_root and root.is_dir() and not any(root.iterdir()):
                root.rmdir()
        self._cleaned = True

    # -- preflight ------------------------------------------------------------------------

    def _preflight(self) -> RunManifest:
        cfg = self.config
        try:
            check_id(cfg.run_id, RUN_ID_RE, "run id")
            for a in cfg.agents:
                check_id(a.agent_id, AGENT_ID_RE, "agent id")
                if not ROLE_RE.match(a.role):
                    raise ValueError(f"invalid role {a.role!r}")
        except ValueError as exc:
            raise SessionError(str(exc)) from exc
        ids = [a.agent_id for a in cfg.agents]
        if not ids:
            raise SessionError("a session needs at least one agent")
        if len(set(ids)) != len(ids):
            raise SessionError(f"duplicate agent ids: {ids}")
        if cfg.owned_paths is not None and set(cfg.owned_paths) != set(ids):
            raise SessionError(
                f"owned_paths is for {sorted(cfg.owned_paths)}, the agents are {sorted(ids)}"
            )
        if cfg.snapshot_interval_s is not None and cfg.snapshot_interval_s <= 0:
            raise SessionError("snapshot_interval_s must be > 0 or None")
        for a in cfg.agents:
            if not a.prompt_file.is_file():
                raise SessionError(f"prompt file for {a.agent_id} not found: {a.prompt_file}")
            if not PROMPT_NAME_RE.match(a.prompt_file.name):
                raise SessionError(f"unsupported prompt file name {a.prompt_file.name!r}")
        env = cfg.environment
        if not env.repo_dir.is_dir():
            raise SessionError(f"environment repo not found: {env.repo_dir}")
        for hidden in env.forbidden():
            if _overlaps(hidden, env.repo_dir):
                raise SessionError(f"grader-only path {hidden} overlaps the repo {env.repo_dir}")
        if self.layout.root.exists():
            raise SessionError(f"run directory already exists: {self.layout.root}")
        if self.work_dir.exists():
            raise SessionError(f"work directory already exists: {self.work_dir}")
        for root in (self.layout.root, *env.forbidden()):
            if _overlaps(cfg.work_root, root):
                raise SessionError(f"work_root {cfg.work_root} overlaps {root}")
        if _overlaps(cfg.work_root, env.repo_dir):
            raise SessionError(f"work_root {cfg.work_root} overlaps the environment repo")

        matrices: dict[str, CapabilityMatrix] = {}
        for a in cfg.agents:
            caps = a.adapter.capabilities()
            if caps.provider != a.adapter.name:
                raise SessionError(f"adapter {a.adapter.name} reports provider {caps.provider}")
            if matrices.setdefault(caps.provider, caps) != caps:
                raise SessionError(f"adapters named {caps.provider} disagree on capabilities")

        try:
            settings = {a.agent_id: launch_command(a).settings for a in cfg.agents}
        except ValueError as exc:
            raise SessionError(f"invalid agent options: {exc}") from exc

        images = [cfg.image]
        if cfg.network.mode == "provider_only":
            images.append(cfg.sandbox_options.proxy_image)
        container_images: list[dict[str, str]] = []
        for image in images:
            try:
                info = self._image_info(image)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise SessionError(f"cannot inspect image {image}: {exc}") from exc
            if info is None:
                raise SessionError(f"image {image} not found locally; build it first")
            # Locally built images have no registry digest: record the local image id.
            container_images.append({"name": image, "digest": info.id})

        per_agent = cfg.budgets.per_agent
        try:
            return RunManifest.model_validate(
                {
                    "schema_version": "1",
                    "run_id": cfg.run_id,
                    "experiment_id": cfg.experiment_id,
                    "experiment": (
                        cfg.experiment.model_dump(mode="json") if cfg.experiment else None
                    ),
                    "synthetic": any(a.adapter.name == ScriptedAdapter.name for a in cfg.agents),
                    "configuration": cfg.configuration.model_dump(mode="json"),
                    "environment": env.ref.model_dump(mode="json"),
                    "grader": cfg.grader.model_dump(mode="json") if cfg.grader else None,
                    "seeds": list(cfg.seeds),
                    "agents": [
                        {
                            "agent_id": a.agent_id,
                            "role": a.role,
                            "provider": a.adapter.name,
                            "model": a.model,
                            "harness_version": __version__,
                            "provider_settings": dict(settings[a.agent_id]),
                            "budget": (a.budget or per_agent).model_dump(mode="json"),
                            "termination_reason": None,
                            "service_check": (
                                unchecked(cfg.service_probe).model_dump(mode="json")
                                if cfg.service_probe
                                else None
                            ),
                        }
                        for a in cfg.agents
                    ],
                    "container_images": container_images,
                    "budgets": cfg.budgets.model_dump(mode="json"),
                    "approval_policy": cfg.approval_policy.model_dump(mode="json"),
                    "started_at": self._clock(),
                    "ended_at": None,
                    "outcome": "running",
                    "integration": {
                        "procedure": "not yet run",
                        "status": "not_run",
                        "revision": None,
                    },
                }
            )
        except ValueError as exc:
            raise SessionError(f"invalid run manifest: {exc}") from exc

    # -- setup ----------------------------------------------------------------------------

    def _run(self, manifest: RunManifest) -> SessionResult:
        cfg = self.config
        self.store.create(manifest)
        # Only directories this session created are ever deleted by cleanup.
        self._owns_work_root = not cfg.work_root.exists()
        self.work_dir.mkdir(parents=True)
        self._owns_work_dir = True
        for a in cfg.agents:
            clone, input_dir = agent_work_dirs(cfg.work_root, cfg.run_id, a.agent_id)
            caps = a.adapter.capabilities()
            self.store.write_capabilities(self.layout, caps)
            self._agents[a.agent_id] = _Agent(
                spec=a,
                layout=self.layout.agent(a.agent_id),
                clone=clone,
                input_dir=input_dir,
                capabilities=caps,
            )
        try:
            self._prepare()
        except Exception as exc:
            return self._fail_before_launch(f"{type(exc).__name__}: {exc}")
        try:
            self._launch()
            self._supervise()
        except BaseException as exc:
            self._abort(exc)
            raise
        return self._finalize_run()

    def _prepare(self) -> None:
        cfg = self.config
        env = cfg.environment
        self.base = self.worktrees.materialize(
            env.repo_dir, self.layout.repo, message=base_commit_message(env.ref)
        )
        if env.expected_commit is not None and self.base.commit != env.expected_commit:
            raise SessionError(
                f"base commit {self.base.commit} does not match pinned {env.expected_commit}"
            )
        if cfg.decision_log:
            self._log = DecisionLog(shared_log_path(cfg.work_root, cfg.run_id))
        for agent in self._agents.values():
            agent.input_dir.mkdir(parents=True)
            shutil.copyfile(agent.spec.prompt_file, agent.input_dir / agent.spec.prompt_file.name)
            agent.copy = self.worktrees.create_agent_copy(
                self.base, agent.spec.agent_id, agent.clone
            )
        for agent in self._agents.values():
            others: list[Path] = []
            for other in self._agents.values():
                if other is not agent:
                    others += [other.clone, other.input_dir]
            forbidden = forbidden_roots(env, self.layout.root, others)
            agent.sandbox = build_sandbox_spec(
                agent.spec,
                run_id=cfg.run_id,
                clone=agent.clone,
                input_dir=agent.input_dir,
                image=cfg.image,
                network=cfg.network,
                labels={**cfg.labels, RUNS_DIR_LABEL: runs_dir_id(cfg.runs_dir)},
                decision_log=self._log.path if self._log else None,
            )
            agent.runner = self._runner_factory(forbidden)

    def _open_recorder(self, agent: _Agent) -> TraceRecorder:
        if agent.recorder is None:
            agent.recorder = TraceRecorder.open(
                agent.layout,
                run_id=self.config.run_id,
                agent_id=agent.spec.agent_id,
                adapter=agent.spec.adapter,
                capabilities=agent.capabilities,
                fsync=self.config.fsync,
            )
        return agent.recorder

    def _fail_before_launch(self, error: str) -> SessionResult:
        for agent in self._agents.values():
            try:
                recorder = self._open_recorder(agent)
                recorder.record_harness("error", {"error": "setup_failed", "detail": error})
                recorder.record_termination("environment_failure", None)
                recorder.close()
            except Exception as exc:
                agent.errors.append(f"trace failed: {exc}")
            self.store.record_termination(self.layout, agent.spec.agent_id, "environment_failure")
            agent.result = AgentResult(
                agent_id=agent.spec.agent_id,
                termination_reason="environment_failure",
                exit_code=None,
                violation=None,
                snapshots=(),
                final_patch=None,
                error=error,
            )
        self.store.finalize(self.layout, "environment_failure", self._clock())
        return self._result("environment_failure", error)

    # -- launch and reading ---------------------------------------------------------------

    def _launch(self) -> None:
        cfg = self.config
        start = time.monotonic()
        shared = SharedBudget(BudgetLimits.from_contract(cfg.budgets.total), start)
        for agent in self._agents.values():
            limits = BudgetLimits.from_contract(agent.spec.budget or cfg.budgets.per_agent)
            agent.budget = AgentBudget(
                limits, agent.capabilities, start, shared=shared, agent_id=agent.spec.agent_id
            )
            recorder = self._open_recorder(agent)
            recorder.record_instruction(
                agent.input_dir / agent.spec.prompt_file.name,
                recorded_path=INPUT_DIR / agent.spec.prompt_file.name,
            )
            recorder.record_harness(
                "message",
                {
                    "notice": "session_start",
                    "base_commit": agent.copy.base_commit if agent.copy else None,
                    "budget": agent.budget.snapshot(start),
                    "snapshot_interval_s": cfg.snapshot_interval_s,
                    "network": cfg.network.mode,
                },
            )
        for agent in self._agents.values():
            agent.thread = threading.Thread(
                target=self._read, args=(agent,), name=f"weave-{agent.spec.agent_id}", daemon=True
            )
            agent.thread.start()

    def _read(self, agent: _Agent) -> None:
        """Reader thread: start the sandbox, stream stdout into the trace and the budget."""
        assert agent.runner is not None and agent.sandbox is not None
        assert agent.recorder is not None and agent.budget is not None
        try:
            proc = agent.runner.start(
                agent.sandbox, audit_log=agent.layout.audit, stderr_log=agent.layout.stderr
            )
        except Exception as exc:
            agent.start_error = f"{type(exc).__name__}: {exc}"
            return
        interval = self.config.snapshot_interval_s
        agent.next_snapshot_at = time.monotonic() + (interval or 0.0)
        agent.proc = proc
        monitor: ServiceMonitor | None = None
        if self.config.service_probe is not None:
            monitor = ServiceMonitor(
                self.config.service_probe,
                proc.run_inside,
                notify=partial(agent.recorder.record_harness, "message"),
            )
            monitor.start()
            agent.monitor = monitor
        try:
            for line in proc.stdout_lines():
                if monitor is not None:
                    monitor.agent_started()
                for recorded in agent.recorder.record_line(line):
                    if PROVIDER_STOP in recorded.parsed.payload:
                        agent.provider_stop = recorded.parsed.payload[PROVIDER_STOP]
                    try:
                        reason = agent.budget.observe(recorded.parsed)
                    except ValueError as exc:
                        agent.recorder.record_harness(
                            "error", {"error": "budget_accounting", "detail": str(exc)}
                        )
                        continue
                    if reason is not None and agent.stop_request is None:
                        agent.stop_request = reason
            agent.exit_code = proc.wait()
        except Exception as exc:
            agent.reader_error = f"{type(exc).__name__}: {exc}"
        finally:
            if monitor is not None:
                monitor.end()

    # -- supervision ----------------------------------------------------------------------

    def _supervise(self) -> None:
        cfg = self.config
        while True:
            pending = [a for a in self._agents.values() if a.result is None]
            if not pending:
                return
            if self._log and time.monotonic() - self._log_checked_at >= LOG_CHECK_INTERVAL_S:
                self._log.check()
                self._log_checked_at = time.monotonic()
            for agent in pending:
                now = time.monotonic()
                assert agent.thread is not None and agent.budget is not None
                if not agent.thread.is_alive():
                    self._finish_agent(agent)
                    continue
                proc = agent.proc
                if proc is None:
                    continue  # still starting
                if agent.kill_sent_at is None:
                    reason = agent.stop_request or agent.budget.check_time(now) or self._stop_all
                    if reason is not None:
                        self._kill(agent, reason)
                    elif cfg.snapshot_interval_s is not None and now >= agent.next_snapshot_at:
                        self._snapshot(agent, final=False)
                        agent.next_snapshot_at = time.monotonic() + cfg.snapshot_interval_s
                elif now - agent.kill_sent_at > cfg.stop_grace_s and not agent.forced:
                    agent.forced = True
                    proc.close()
                elif now - agent.kill_sent_at > 2 * cfg.stop_grace_s:
                    agent.reader_error = "agent output did not end after kill"
                    self._finish_agent(agent)
            time.sleep(cfg.poll_interval_s)

    def _kill(self, agent: _Agent, reason: TerminationReason) -> None:
        assert agent.proc is not None and agent.budget is not None
        agent.stop_reason = reason
        agent.kill_sent_at = time.monotonic()
        violation = agent.budget.last_violation
        detail: str = reason
        if violation is not None and reason != "killed":
            detail = (
                f"{reason}: {violation.scope} {violation.dimension} "
                f"{violation.used:g} > {violation.limit:g}"
            )
        if agent.monitor is not None:
            agent.monitor.end()  # the kill stops the service too, which is not a loss
        agent.proc.kill(detail)

    def _snapshot(self, agent: _Agent, *, final: bool) -> Snapshot | None:
        assert agent.copy is not None and agent.recorder is not None
        seq = len(agent.snapshots)
        paused = False
        proc = agent.proc
        if not final and proc is not None:
            paused = proc.pause()
            # A pause also fails while an exiting container is being removed (--rm) but the
            # `docker run` client has not returned yet. Give it a moment to finish; only a
            # container that is still running after that is a real skipped snapshot. An exited
            # agent is captured by its final snapshot instead.
            if not paused and proc.wait(PAUSE_FAILURE_EXIT_GRACE_S) is None:
                agent.recorder.record_harness(
                    "error", {"error": "snapshot_skipped", "seq": seq, "detail": "pause failed"}
                )
                return None
        try:
            self.worktrees.drop_snapshot_refs(agent.copy)
            snap = self.worktrees.snapshot(agent.copy, seq)
            self.worktrees.export(agent.copy, self.layout.repo)
        except Exception as exc:
            agent.recorder.record_harness(
                "error",
                {
                    "error": "snapshot_failed",
                    "seq": seq,
                    "final": final,
                    "detail": f"{type(exc).__name__}: {exc}"[:2000],
                },
            )
            agent.errors.append(f"snapshot {seq} failed: {exc}")
            return None
        finally:
            if paused and proc is not None:
                proc.unpause()
        append_snapshot_record(agent.layout.snapshots, snap)
        agent.recorder.record_harness(
            "snapshot",
            {
                "seq": snap.seq,
                "commit": snap.commit,
                "files_changed": list(snap.paths),
                "final": final,
            },
        )
        agent.snapshots.append(snap)
        return snap

    def _finish_agent(self, agent: _Agent, forced_reason: TerminationReason | None = None) -> None:
        """Final snapshot, final.patch, termination. Runs once per agent, after it stopped."""
        assert agent.recorder is not None and agent.budget is not None
        proc = agent.proc
        if proc is not None and proc.wait(0) is None:
            # Reader failed or timed out while the container still runs.
            try:
                proc.kill(forced_reason or "error")
                proc.close()
            except Exception as exc:
                agent.errors.append(f"kill failed: {exc}")
        if proc is not None and agent.exit_code is None:
            agent.exit_code = proc.wait(0)
        if agent.start_error is not None:
            agent.recorder.record_harness(
                "error", {"error": "sandbox_start_failed", "detail": agent.start_error[:2000]}
            )
        if agent.reader_error is not None:
            agent.recorder.record_harness(
                "error", {"error": "harness_reader_failed", "detail": agent.reader_error[:2000]}
            )

        reason = self._termination_reason(agent, forced_reason)
        final = self._snapshot(agent, final=True) if agent.copy is not None else None
        if final is not None:
            assert agent.copy is not None
            patch = self.worktrees.final_patch(agent.copy, final)
            agent.layout.final_patch.write_text(patch, encoding="utf-8", errors="surrogateescape")
            agent.final_patch = agent.layout.final_patch
            agent.final_commit = final.commit

        now = time.monotonic()
        service = agent.monitor.result() if agent.monitor is not None else None
        violation = agent.budget.last_violation
        detail = self._termination_detail(agent, reason)
        payload: dict[str, Any] = {
            "reason": reason,
            "detail": detail,
            "violation": violation.as_dict() if violation else None,
            "budget": agent.budget.snapshot(now),
            "snapshots": len(agent.snapshots),
        }
        unavailable: list[str] = []
        if agent.exit_code is None:
            unavailable.append("exit_code")
        else:
            payload["exit_code"] = agent.exit_code
        agent.recorder.record_harness("termination", payload, unavailable)
        agent.recorder.close()
        self.store.record_termination(self.layout, agent.spec.agent_id, reason, detail, service)
        error = (
            agent.start_error or agent.reader_error or (agent.errors[0] if agent.errors else None)
        )
        agent.result = AgentResult(
            agent_id=agent.spec.agent_id,
            termination_reason=reason,
            exit_code=agent.exit_code,
            violation=violation,
            snapshots=tuple(agent.snapshots),
            final_patch=agent.final_patch,
            error=error,
            termination_detail=detail,
        )
        if (
            agent.start_error is not None
            and self.config.on_startup_failure == "abort"
            and forced_reason is None
        ):
            self.stop("killed")

    def _termination_reason(
        self, agent: _Agent, forced_reason: TerminationReason | None
    ) -> TerminationReason:
        assert agent.budget is not None
        if agent.start_error is not None:
            return "environment_failure"
        if agent.stop_reason is not None:
            return agent.stop_reason
        if forced_reason is not None:
            return forced_reason
        violation = agent.budget.last_violation
        if violation is not None:
            return violation.reason  # exceeded on its last events, exited before the kill
        if agent.reader_error is not None:
            return "error"
        if agent.provider_stop is not None:
            provider_reason: TerminationReason = agent.provider_stop["reason"]
            return provider_reason
        return termination_for_exit(agent.exit_code)

    @staticmethod
    def _termination_detail(agent: _Agent, reason: TerminationReason) -> str | None:
        """Which limit or provider error ``reason`` stands for. The provider's own limit is named
        first: its last report can also push the same total over the harness's limit."""
        stop = agent.provider_stop
        if stop is not None and stop["reason"] == reason:
            return f"provider:{stop['detail']}"
        violation = agent.budget.last_violation if agent.budget else None
        if violation is not None and violation.reason == reason:
            return f"{violation.scope}:{violation.dimension}"
        return None

    # -- finalization ---------------------------------------------------------------------

    def _abort(self, exc: BaseException) -> None:
        """Best effort after a harness failure or interrupt during supervision."""
        self.stop("killed")
        for agent in self._agents.values():
            if agent.result is not None:
                continue
            try:
                if agent.proc is not None and agent.kill_sent_at is None:
                    self._kill(agent, "killed")
                if agent.thread is not None:
                    agent.thread.join(self.config.stop_grace_s)
                if agent.reader_error is None and agent.thread and agent.thread.is_alive():
                    agent.reader_error = "aborted while reading"
                agent.errors.append(f"aborted: {type(exc).__name__}: {exc}")
                self._finish_agent(agent, forced_reason="killed")
            except Exception as inner:
                agent.errors.append(f"abort cleanup failed: {inner}")
                with contextlib.suppress(Exception):
                    self.store.record_termination(self.layout, agent.spec.agent_id, "killed")
        with contextlib.suppress(Exception):
            self._store_log()
        with contextlib.suppress(Exception):
            self.store.finalize(self.layout, "aborted", self._clock())

    def _finalize_run(self) -> SessionResult:
        reasons = [a.result.termination_reason for a in self._agents.values() if a.result]
        outcome: FinalOutcome = (
            "environment_failure" if "environment_failure" in reasons else "completed"
        )
        error: str | None = None
        try:
            self._store_log()
            if self.config.owned_paths is not None:
                self._combine(self.config.owned_paths, skip=outcome != "completed")
        except Exception as exc:  # the harness failed, not the agents
            outcome, error = "environment_failure", f"{type(exc).__name__}: {exc}"
            self._record_integration("not_run", None, f"harness error: {error}"[:2000])
        self.store.finalize(self.layout, outcome, self._clock())
        return self._result(outcome, error)

    def _store_log(self) -> None:
        if self._log is not None:
            record = self._log.store(self.layout.decision_log)
            write_json_atomic(self.layout.decision_log_record, record)

    def _combine(self, owned_paths: Mapping[str, Sequence[str]], *, skip: bool) -> None:
        if skip:
            self._record_integration("not_run", None, "the run ended in an environment failure")
            return
        assert self.base is not None
        finals = {agent_id: agent.final_commit for agent_id, agent in self._agents.items()}
        result, reason = combine_agents(self.layout.repo, self.base.commit, finals, owned_paths)
        if result is not None:
            write_record(self.layout.integration, result)
            self._combination = result
        status = result.status if result is not None else "combination_failed"
        self._record_integration(status, result.revision if result else None, reason)

    def _record_integration(self, status: str, revision: str | None, reason: str | None) -> None:
        integration = {
            "procedure": PROCEDURE,
            "status": status,
            "revision": revision,
            "reason": reason,
        }
        self.store.update_manifest(self.layout, integration=integration)

    def _result(self, outcome: FinalOutcome, error: str | None) -> SessionResult:
        return SessionResult(
            run_id=self.config.run_id,
            layout=self.layout,
            outcome=outcome,
            base_commit=self.base.commit if self.base else None,
            agents={k: a.result for k, a in self._agents.items() if a.result is not None},
            error=error,
            combination=self._combination,
        )

    def _sweep_docker(self) -> None:
        remove_run_containers(self.config.run_id, self.config.runs_dir, self._cli)


def runs_dir_id(runs_dir: Path) -> str:
    """Container label value for a runs directory. The same directory always gives the same value,
    so a later process can find what a dead one left behind."""
    return hashlib.sha256(str(runs_dir.resolve()).encode()).hexdigest()[:16]


def remove_run_containers(run_id: str, runs_dir: Path, cli: DockerCli | None = None) -> None:
    """Remove the containers and networks of this run. Also for a run whose harness process died:
    its agents may still be working, and spending.

    A run id alone does not identify a run: a test or another checkout can use the same id with its
    own runs directory. So both labels must match (Docker requires every ``--filter label``)."""
    cli = cli or DockerCli()
    owned = (
        "--filter", f"label=weave.run={run_id}",
        "--filter", f"label=weave.{RUNS_DIR_LABEL}={runs_dir_id(runs_dir)}",
    )  # fmt: skip
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        ids = cli.run("ps", "-aq", *owned, check=False).stdout.split()
        if ids:
            cli.run("rm", "-f", *ids, check=False)
        nets = cli.run("network", "ls", "-q", *owned, check=False)
        for net in nets.stdout.split():
            cli.run("network", "rm", net, check=False)


def run_session(config: SessionConfig, **kwargs: Any) -> SessionResult:
    """Run a session with default collaborators (``Session(config, **kwargs).run()``)."""
    return Session(config, **kwargs).run()
