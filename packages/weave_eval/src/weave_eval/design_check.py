"""The design check behind ``weave-eval design-check``: agents design an open interface, no code.

Each repeat has two rounds, each an ordinary stored :class:`~weave_core.session.Session`:

1. **draft**: every agent writes its own ``INTERFACE.md`` and sees nobody else's.
2. **final**: new agents with the same roles get all the drafts, word for word, in their prompt and
   write the final versions. There is no further exchange.

Nothing is graded here. A person judges the final versions, which are also copied to
``<runs_dir>/_design/<id>/<repeat>/``. A repeat is *usable* if every agent of both rounds ended by
itself. Others are kept, never judged, and replaced up to ``max_unusable_repeats`` times. The run
directories are the only state, so the same command continues after a stop.

The ceiling is hard: a round starts only if everything spent so far, plus each agent's cap and the
most it can pass that cap by (``overshoot_usd``), still fits.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from weave_contracts.generated.run_manifest_schema import RunBudgets, RunConfiguration
from weave_contracts.models import Budget, EnvironmentRef, SpendApproval
from weave_core.adapters.claude_code import ClaudeCodeAdapter
from weave_core.integration import export_revision
from weave_core.runstore import RunNotFoundError, RunStore, StoredRun
from weave_core.sandbox.base import NetworkPolicy
from weave_core.session import (
    AgentSpec,
    EnvironmentInput,
    SessionAdapter,
    SessionConfig,
    SessionError,
    SessionResult,
    launch_command,
    remove_run_containers,
    run_session,
)
from weave_eval.experiment import ExperimentError
from weave_eval.runner import EPSILON_USD, _lock
from weave_eval.summary import out_of_area_lines, summarize

Round = Literal["draft", "final"]
ROUNDS: Final[tuple[Round, ...]] = ("draft", "final")
COPIES_DIR: Final = "_design"
"""Under the runs directory. A run id cannot start with ``_``."""
MAX_DRAFT_CHARS: Final = 40_000
"""A longer draft is cut when it is shown to the others, and marked as cut."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DesignAgent(_Model):
    prompt: str
    file: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
    """The one file this agent writes, from the repository root."""


class DesignLimits(_Model):
    cost_usd: float = Field(gt=0)
    overshoot_usd: float = Field(gt=0)
    """The most an agent can spend beyond ``cost_usd``: the CLI checks its cap after each call."""
    turns: int = Field(ge=1)
    wall_clock_s: int = Field(ge=1)


class DesignCheck(_Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str
    version: str
    repo: str
    agents: dict[str, DesignAgent] = Field(min_length=2)
    rounds: dict[Round, str]
    model: str
    effort: str
    autocompact_tokens: int
    image: str
    per_agent: DesignLimits
    repeats: int = Field(ge=1)
    max_unusable_repeats: int = Field(ge=0)
    ceiling_usd: float = Field(gt=0)
    approval: SpendApproval


@dataclass(frozen=True)
class LoadedCheck:
    definition: DesignCheck
    base: Path
    content_hash: str
    """Over the repository, the prompts, and every setting that affects a run."""

    def text(self, relative: str) -> str:
        return (self.base / relative).read_text(encoding="utf-8")

    def run_id(self, repeat: int, step: Round) -> str:
        return f"{self.definition.id}-r{repeat:02d}-{step}"


@dataclass(frozen=True)
class Repeat:
    number: int
    problem: str | None
    """Why it cannot be judged. None: it can."""
    copies: Path
    missing: tuple[str, ...] = ()
    """Agents that ended normally without writing their final file."""


@dataclass(frozen=True)
class Collaborators:
    """What a test replaces."""

    session: Callable[[SessionConfig], SessionResult] = run_session
    adapter: Callable[[], SessionAdapter] = ClaudeCodeAdapter
    remove_containers: Callable[[str, Path], None] = remove_run_containers
    network: NetworkPolicy = field(default_factory=lambda: NetworkPolicy("provider_only"))


def load_check(path: Path) -> LoadedCheck:
    path = path.resolve()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        approval = data.get("approval") if isinstance(data, dict) else None
        if isinstance(approval, dict) and isinstance(approval.get("date"), date):
            approval["date"] = approval["date"].isoformat()
        d = DesignCheck.model_validate(data)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise ExperimentError(f"cannot load design check {path}: {exc}") from exc
    base = path.parent
    if set(d.rounds) != set(ROUNDS):
        raise ExperimentError(f"rounds must be exactly {list(ROUNDS)}")
    repo = base / d.repo
    if not repo.is_dir():
        raise ExperimentError(f"{repo} not found")
    texts = [*(a.prompt for a in d.agents.values()), *d.rounds.values()]
    for name in texts:
        if not (base / name).is_file():
            raise ExperimentError(f"{base / name} not found")
    settings = d.model_dump(
        mode="json",
        exclude={"approval", "ceiling_usd", "description", "repeats", "max_unusable_repeats"},
    )
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode())
    files = sorted(p for p in repo.rglob("*") if p.is_file())
    for file in [*files, *(base / name for name in texts)]:
        digest.update(file.relative_to(base).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return LoadedCheck(d, base, f"sha256:{digest.hexdigest()}")


def approval_problems(d: DesignCheck) -> list[str]:
    a = d.approval
    problems = [
        f"approval.{name} is blank"
        for name in ("approved_ceiling_usd", "approved_by", "date")
        if getattr(a, name) is None or not str(getattr(a, name)).strip()
    ]
    if a.approved_ceiling_usd is not None and d.ceiling_usd > a.approved_ceiling_usd:
        problems.append(
            f"the ceiling (USD {d.ceiling_usd:g}) is above the approved "
            f"USD {a.approved_ceiling_usd:g}"
        )
    return problems


def final_prompt(
    role_prompt: str, round_text: str, drafts: Mapping[str, tuple[str, str | None]]
) -> str:
    """The second round's instructions. ``drafts``: file and text (None: not written) by agent."""
    parts = [role_prompt.rstrip(), round_text.strip()]
    for agent_id, (file, text) in drafts.items():
        head = f"===== DRAFT of the {agent_id} role ({file}) ====="
        if text is None:
            body = "(this role wrote no draft)"
        elif len(text) > MAX_DRAFT_CHARS:
            body = text[:MAX_DRAFT_CHARS] + "\n(cut here: the draft was too long)"
        else:
            body = text.rstrip()
        parts.append(f"{head}\n\n{body}\n\n===== END of the {agent_id} draft =====")
    return "\n\n".join(parts) + "\n"


def read_files(run: StoredRun, files: Mapping[str, str]) -> dict[str, str | None]:
    """Each agent's own file from its own last snapshot, or None if it is not a regular file."""
    found: dict[str, str | None] = {}
    for agent_id, file in files.items():
        found[agent_id] = None
        log = run.layout.agent(agent_id).snapshots
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        if not lines:
            continue
        with tempfile.TemporaryDirectory(prefix="weave-design-") as tmp:
            tree = Path(tmp).resolve() / "tree"
            export_revision(run.layout.repo, json.loads(lines[-1])["commit"], tree)
            target = tree / file
            # An agent can commit a link to anywhere. Never follow one.
            if target.is_file() and target.resolve() == target:
                text = target.read_text(encoding="utf-8", errors="replace")
                found[agent_id] = text if text.strip() else None
    return found


class DesignCheckRunner:
    def __init__(
        self,
        check: LoadedCheck,
        runs_dir: Path,
        *,
        collaborators: Collaborators | None = None,
        log: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.check = check
        self.runs_dir = runs_dir.resolve()
        self.store = RunStore(self.runs_dir)
        self._do = collaborators or Collaborators()
        self._log = log
        self._files = {a: v.file for a, v in check.definition.agents.items()}

    def run(self, max_repeats: int | None = None) -> list[Repeat]:
        """Do what is left, at most ``max_repeats`` repeats now. Returns every repeat so far."""
        d = self.check.definition
        if problems := approval_problems(d):
            raise ExperimentError("this check may not start paid runs: " + "; ".join(problems))
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        with _lock(self.runs_dir):
            self._check_stored()
            repeats: list[Repeat] = []
            started = 0
            for number in range(1, d.repeats + d.max_unusable_repeats + 1):
                if sum(r.problem is None for r in repeats) == d.repeats:
                    break
                if self._pending(number):
                    if max_repeats is not None and started >= max_repeats:
                        break
                    started += 1
                    self._execute(number)
                repeats.append(self._result(number))
                if repeats[-1].problem is not None:
                    self._log(f"repeat {number} cannot be judged: {repeats[-1].problem}")
            return repeats

    def spent_usd(self) -> float:
        """Reported cost of every stored round. An unknown cost counts as the most possible."""
        limits = self.check.definition.per_agent
        most = limits.cost_usd + limits.overshoot_usd
        return sum(
            most if agent.cost_usd is None else agent.cost_usd
            for run in self._stored_runs()
            for agent in summarize(run).agents
        )

    def out_of_area(self) -> list[str]:
        """Which agents changed anything besides their own file."""
        return out_of_area_lines([summarize(run) for run in self._stored_runs()])

    # -- stored rounds ------------------------------------------------------------------------

    def _load(self, repeat: int, step: Round) -> StoredRun | None:
        try:
            return self.store.load(self.check.run_id(repeat, step))
        except RunNotFoundError:
            return None

    def _exists(self, repeat: int, step: Round) -> bool:
        return (self.runs_dir / self.check.run_id(repeat, step)).exists()

    def _stored_runs(self) -> list[StoredRun]:
        runs = [self.store.load(run_id) for run_id in self.store.list_runs()]
        return [r for r in runs if r.manifest.experiment_id == self.check.definition.id]

    def _check_stored(self) -> None:
        for run in self._stored_runs():
            if run.manifest.environment.content_hash != self.check.content_hash:
                raise ExperimentError(
                    f"the contract, a prompt, or a setting changed since {run.manifest.run_id}. "
                    "Restore it, or use a new id"
                )
            if not run.finalized:  # we hold the lock, so its harness is gone
                self._do.remove_containers(run.manifest.run_id, self.runs_dir)

    def _problem(self, repeat: int, step: Round) -> str | None:
        run = self._load(repeat, step)
        if run is None or not run.finalized:
            return f"the {step} round never finished"
        if run.manifest.outcome != "completed":
            return f"the {step} round ended as {run.manifest.outcome}"
        stopped = [
            f"{a.agent_id} ({a.termination_detail or a.termination_reason})"
            for a in run.manifest.agents
            if a.termination_reason != "completed"
        ]
        return f"stopped in the {step} round: {', '.join(stopped)}" if stopped else None

    def _pending(self, repeat: int) -> bool:
        """There is a round left to start. A round that failed ends its repeat."""
        if not self._exists(repeat, "draft"):
            return True
        return not self._exists(repeat, "final") and self._problem(repeat, "draft") is None

    def _result(self, repeat: int) -> Repeat:
        folder = self.runs_dir / COPIES_DIR / self.check.definition.id / f"r{repeat:02d}"
        problem = self._problem(repeat, "draft") or self._problem(repeat, "final")
        if problem is not None:
            return Repeat(repeat, problem, folder)
        missing: tuple[str, ...] = ()
        for step in ROUNDS:
            run = self._load(repeat, step)
            assert run is not None
            texts = read_files(run, self._files)
            (folder / step).mkdir(parents=True, exist_ok=True)
            for agent_id, text in texts.items():
                if text is not None:
                    (folder / step / f"{agent_id}.md").write_text(text, encoding="utf-8")
            missing = tuple(a for a, text in texts.items() if text is None)
        return Repeat(repeat, None, folder, missing)

    # -- new rounds ---------------------------------------------------------------------------

    def _execute(self, repeat: int) -> None:
        if not self._exists(repeat, "draft"):
            self._round(repeat, "draft")
        if self._problem(repeat, "draft") is None:
            self._round(repeat, "final")

    def _prompts(self, repeat: int, step: Round) -> dict[str, str]:
        d = self.check.definition
        roles = {a: self.check.text(v.prompt) for a, v in d.agents.items()}
        text = self.check.text(d.rounds[step])
        if step == "draft":
            return {a: f"{role.rstrip()}\n\n{text.strip()}\n" for a, role in roles.items()}
        run = self._load(repeat, "draft")
        assert run is not None
        drafts = {a: (self._files[a], t) for a, t in read_files(run, self._files).items()}
        return {a: final_prompt(role, text, drafts) for a, role in roles.items()}

    def _round(self, repeat: int, step: Round) -> None:
        d = self.check.definition
        run_id = self.check.run_id(repeat, step)
        most = len(d.agents) * (d.per_agent.cost_usd + d.per_agent.overshoot_usd)
        spent = self.spent_usd()
        if spent + most > d.ceiling_usd + EPSILON_USD:
            raise ExperimentError(
                f"not starting {run_id}: USD {spent:.4f} spent, and this round could cost up to "
                f"USD {most:.4f}, which would pass the ceiling of USD {d.ceiling_usd:g}"
            )
        with tempfile.TemporaryDirectory(prefix="weave-design-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve()
            prompts = {}
            for agent_id, text in self._prompts(repeat, step).items():
                prompts[agent_id] = root / "prompts" / agent_id / "prompt.md"
                prompts[agent_id].parent.mkdir(parents=True)
                prompts[agent_id].write_text(text, encoding="utf-8")
            config = self._config(run_id, step, prompts, root / "work")
            missing = [
                name
                for name in launch_command(config.agents[0]).credential_env
                if not os.environ.get(name)
            ]
            if missing:
                raise ExperimentError(f"not starting {run_id}: {', '.join(missing)} is not set")
            self._log(f"{run_id}: starting (USD {spent:.4f} spent so far)")
            try:
                self._do.session(config)
            except SessionError as exc:
                raise ExperimentError(f"{run_id} cannot start: {exc}") from exc

    def _config(
        self, run_id: str, step: Round, prompts: Mapping[str, Path], work_root: Path
    ) -> SessionConfig:
        d = self.check.definition
        limits = d.per_agent
        options: dict[str, Any] = {
            "effort": d.effort,
            "autocompact_tokens": d.autocompact_tokens,
            "max_budget_usd": limits.cost_usd,
        }
        agents: Sequence[AgentSpec] = [
            AgentSpec(
                agent_id=agent_id,
                role=agent_id,
                adapter=self._do.adapter(),
                model=d.model,
                prompt_file=prompts[agent_id],
                max_turns=limits.turns,
                extra=options,
            )
            for agent_id in d.agents
        ]
        return SessionConfig(
            run_id=run_id,
            environment=EnvironmentInput(
                repo_dir=self.check.base / d.repo,
                ref=EnvironmentRef(
                    id=d.id, version=d.version, content_hash=self.check.content_hash
                ),
            ),
            agents=agents,
            configuration=RunConfiguration.model_validate(
                {
                    "id": f"design-{step}",
                    "agents": "subtasks",
                    "toggles": {
                        "shared_context": False,
                        "detection": "off",
                        "interventions": "off",
                        "integration_validation": False,
                    },
                }
            ),
            budgets=RunBudgets(
                per_agent=Budget(cost_usd=limits.cost_usd, wall_clock_s=limits.wall_clock_s),
                total=Budget(wall_clock_s=limits.wall_clock_s),
                equivalence="per_agent",
            ),
            runs_dir=self.runs_dir,
            work_root=work_root,
            image=d.image,
            network=self._do.network,
            snapshot_interval_s=None,
            owned_paths={a: (v.file,) for a, v in d.agents.items()},
            experiment_id=d.id,
            labels={"experiment": d.id},
        )
