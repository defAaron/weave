"""Experiment definitions: loading, checks that cost nothing, and the approval gate.

An experiment file (``experiment`` schema) holds every value that is a choice: model, limits, run
order, ceiling, and approval. :func:`load_experiment` refuses a file that contradicts itself or its
environment. :func:`check_approval` decides whether its runs may spend money.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Final

import yaml

from weave_contracts.models import AgentLimits, Configuration, EnvironmentManifest, Experiment
from weave_contracts.schemas import ContractValidationError, validate
from weave_core.adapters.claude_code import ClaudeCodeAdapter
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.session import SessionAdapter
from weave_eval.env.manifest import Severity, compute_content_hash, validate_environment

PROVIDERS: Final[Mapping[str, Callable[[], SessionAdapter]]] = {
    ScriptedAdapter.name: ScriptedAdapter,
    ClaudeCodeAdapter.name: ClaudeCodeAdapter,
}
LIMIT_OPTIONS: Final = ("max_budget_usd", "max_turns")
"""Adapter options that come from ``per_agent``, so that a limit is written down only once."""

WHOLE_AGENT: Final = "whole"
"""Agent id and role of the single agent in a configuration with ``agents: whole``."""

NOT_RUN_SETTINGS: Final = ("approval", "runs", "max_invalid_runs", "description")


class ExperimentError(RuntimeError):
    """The experiment cannot start or go on. The message is for the person running it."""


@dataclass(frozen=True)
class AgentPlan:
    """One agent of a configuration."""

    agent_id: str
    role: str
    prompt_file: Path
    """Instructions, or the JSON program of a scripted agent."""
    owns: tuple[str, ...]


@dataclass(frozen=True)
class LoadedExperiment:
    path: Path
    definition: Experiment
    env_dir: Path
    manifest: EnvironmentManifest
    environment_hash: str
    plans: Mapping[str, tuple[AgentPlan, ...]]
    """Agents per configuration id, in the order their work is combined."""
    definition_hash: str

    @property
    def scripted(self) -> bool:
        return self.definition.agent.provider == ScriptedAdapter.name

    def configuration(self, config_id: str) -> Configuration:
        return next(c for c in self.manifest.configurations if c.id == config_id)

    def limits(self, config_id: str) -> AgentLimits:
        return self.definition.configurations[config_id].per_agent

    def run_ids(self) -> list[tuple[str, str]]:
        """``(run id, configuration id)`` in order. Deterministic, so a restart finds its runs."""
        d = self.definition
        return [(f"{d.id}-{i:02d}-{config}", config) for i, config in enumerate(d.runs, start=1)]

    def run_cap_usd(self, config_id: str) -> float | None:
        """The most one run may spend, or None if its agents have no spending cap."""
        cap = self.limits(config_id).cost_usd
        return None if cap is None else cap * len(self.plans[config_id])


def load_experiment(path: Path) -> LoadedExperiment:
    path = path.resolve()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = _plain(data)
        validate("experiment", data)
    except (OSError, yaml.YAMLError, ContractValidationError) as exc:
        raise ExperimentError(f"cannot load experiment {path}: {exc}") from exc
    definition = Experiment.model_validate(data)

    env_dir = (path.parent / definition.environment.path).resolve()
    manifest, issues = validate_environment(env_dir)
    errors = [i for i in issues if i.severity is Severity.ERROR]
    if manifest is None or errors:
        raise ExperimentError(f"invalid environment {env_dir}: " + "; ".join(map(str, errors)))
    for what, wanted, actual in (
        ("environment version", definition.environment.version, manifest.version),
        (
            "grader version",
            definition.environment.grader_version,
            manifest.grading.grader_version,
        ),
        ("success threshold", definition.success_threshold, manifest.grading.success_threshold),
    ):
        if wanted != actual:
            raise ExperimentError(f"{what} is {actual} in {env_dir}, the experiment says {wanted}")

    agent = definition.agent
    if agent.provider not in PROVIDERS:
        raise ExperimentError(f"unknown provider {agent.provider!r}; known: {sorted(PROVIDERS)}")
    misplaced = sorted(set(agent.options) & set(LIMIT_OPTIONS))
    if misplaced:
        raise ExperimentError(f"set {misplaced} in per_agent, not in agent.options")
    unlisted = sorted(set(definition.runs) - set(definition.configurations))
    if unlisted:
        raise ExperimentError(f"runs use configurations without limits: {unlisted}")

    plans = {
        c: _plan(path.parent, env_dir, manifest, definition, c) for c in definition.configurations
    }
    _check_equivalence(definition, plans)
    return LoadedExperiment(
        path=path,
        definition=definition,
        env_dir=env_dir,
        manifest=manifest,
        environment_hash=compute_content_hash(env_dir),
        plans=plans,
        definition_hash=_definition_hash(definition, plans),
    )


def _plain(data: dict[str, Any]) -> dict[str, Any]:
    """YAML reads an unquoted date as a date object; the schema wants the text."""
    approval = data.get("approval")
    if isinstance(approval, dict) and isinstance(approval.get("date"), date):
        return {**data, "approval": {**approval, "date": approval["date"].isoformat()}}
    return data


def _plan(
    base: Path,
    env_dir: Path,
    manifest: EnvironmentManifest,
    definition: Experiment,
    config_id: str,
) -> tuple[AgentPlan, ...]:
    config = next((c for c in manifest.configurations if c.id == config_id), None)
    if config is None:
        raise ExperimentError(f"{manifest.id} has no configuration {config_id!r}")
    toggles = config.toggles
    if (
        toggles.detection != "off"
        or toggles.interventions != "off"
        or toggles.integration_validation
    ):
        raise ExperimentError(
            f"configuration {config_id!r} needs the coordination engine, which does not exist yet "
            "(Stage 8 of docs/ROADMAP.md). Available: configurations without conflict detection, "
            "interventions, or integration validation."
        )
    subtasks = manifest.tasks.subtasks
    if config.agents == "whole":
        whole = manifest.tasks.whole
        owns = tuple(dict.fromkeys(glob for s in subtasks for glob in s.owns))
        agents = [(WHOLE_AGENT, WHOLE_AGENT, whole.instructions, owns)]
    else:
        agents = [(s.id, s.role, s.instructions, tuple(s.owns)) for s in subtasks]

    programs = definition.configurations[config_id].programs
    scripted = definition.agent.provider == ScriptedAdapter.name
    if scripted != (programs is not None):
        raise ExperimentError(
            f"{config_id}: programs are required for the scripted provider and only allowed there"
        )
    ids = [agent_id for agent_id, *_ in agents]
    if programs is not None and sorted(programs) != sorted(ids):
        raise ExperimentError(f"{config_id}: programs are for {sorted(programs)}, agents are {ids}")
    plans = []
    for agent_id, role, instructions, owns in agents:
        if programs is not None:
            prompt = base / programs[agent_id]
        elif config_id in instructions:
            prompt = env_dir / instructions[config_id]
        else:
            raise ExperimentError(f"{manifest.id} has no {config_id} instructions for {agent_id}")
        if not prompt.is_file():
            raise ExperimentError(f"{config_id}: {prompt} not found")
        plans.append(AgentPlan(agent_id, role, prompt, owns))
    return tuple(plans)


def _check_equivalence(definition: Experiment, plans: Mapping[str, tuple[AgentPlan, ...]]) -> None:
    """Every configuration gets the same amount of each limit: per run, or per agent."""
    total = definition.budget.equivalence == "total"
    for name in ("cost_usd", "tool_calls", "max_turns"):
        amounts: dict[str, float | None] = {}
        for config_id, config in definition.configurations.items():
            limit = getattr(config.per_agent, name)
            count = len(plans[config_id]) if total else 1
            amounts[config_id] = None if limit is None else round(limit * count, 9)
        if len(set(amounts.values())) > 1:
            rule = "run" if total else "agent"
            raise ExperimentError(f"{name} differs per {rule} between configurations: {amounts}")
    clocks = {c: v.per_agent.wall_clock_s for c, v in definition.configurations.items()}
    if len(set(clocks.values())) > 1:
        raise ExperimentError(f"wall_clock_s differs between configurations: {clocks}")


def _definition_hash(definition: Experiment, plans: Mapping[str, tuple[AgentPlan, ...]]) -> str:
    data = definition.model_dump(mode="json")
    for key in NOT_RUN_SETTINGS:
        del data[key]
    del data["budget"]["ceiling_usd"], data["budget"]["shares_ceiling_with"]
    # The environment hash covers the prompts, but not the programs of scripted agents.
    data["agents"] = {
        config: [
            [p.agent_id, hashlib.sha256(p.prompt_file.read_bytes()).hexdigest()] for p in agents
        ]
        for config, agents in plans.items()
    }
    text = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_approval(experiment: LoadedExperiment) -> list[str]:
    """Why this experiment may not spend money. Empty: it may, or it is scripted and cannot."""
    if experiment.scripted:
        return []
    d = experiment.definition
    problems: list[str] = []
    ceiling, approval = d.budget.ceiling_usd, d.approval
    if ceiling is None:
        problems.append("budget.ceiling_usd is not set")
    blank = [
        name
        for name in ("approved_ceiling_usd", "approved_by", "date")
        if getattr(approval, name) is None or not str(getattr(approval, name)).strip()
    ]
    if blank:
        problems.append(f"not approved: approval is missing {', '.join(blank)}")
    if approval.date is not None:
        try:
            date.fromisoformat(approval.date)
        except ValueError:
            problems.append(f"approval.date {approval.date!r} is not a date")
    approved = approval.approved_ceiling_usd
    if ceiling is not None and approved is not None and ceiling > approved:
        problems.append(f"the ceiling (USD {ceiling:g}) is above the approved USD {approved:g}")
    for config_id, config in d.configurations.items():
        if config.per_agent.cost_usd is None:
            problems.append(f"{config_id} has no spending cap per agent")
    undecided = sorted(k for k, v in d.agent.options.items() if v is None)
    if undecided:
        problems.append(f"agent.options has undecided values: {', '.join(undecided)}")
    if d.agent.network != "provider_only":
        problems.append("agent.network must be provider_only for a paid provider")
    return problems
