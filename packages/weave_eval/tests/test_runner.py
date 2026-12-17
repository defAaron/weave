"""The experiment runner, without Docker, a model, or any cost (see ``local_session``)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from weave_contracts.models import GradeResult, RunSummary
from weave_core import service_check
from weave_core.adapters.base import AgentLaunchSpec, LaunchCommand
from weave_core.adapters.claude_code import ClaudeCodeAdapter
from weave_core.decision_log import LOG_ENV, LOG_TARGET
from weave_core.runstore import RunStore
from weave_core.sandbox.base import SandboxSpec
from weave_core.session import SessionConfig, SessionResult
from weave_eval import experiment as experiment_module
from weave_eval.cli import app
from weave_eval.experiment import ExperimentError, load_experiment
from weave_eval.grading import GradingError, grade
from weave_eval.runner import Collaborators, ExperimentRunner, RunsDirBusyError, _lock, grade_stored
from weave_eval.summary import out_of_area_lines, spend_for_ceiling

from .local_session import (
    IMAGE_ID,
    FakeSetup,
    LocalSessions,
    Output,
    claude_result,
    claude_tool_call,
    make_writable,
    scripted,
    write,
)

APPROVED = {"approved_ceiling_usd": 5.0, "approved_by": "unit test", "date": "2026-01-01"}
BLANK = {"approved_ceiling_usd": None, "approved_by": None, "date": None}
LOG_STEP = {"run": f'[ -z "${LOG_ENV}" ] || echo "## entry" >> "${LOG_ENV}"'}
PRODUCER = [write("producer/value.txt"), LOG_STEP]
CONSUMER = [write("consumer/value.txt"), LOG_STEP]


class _NoCredentials(ClaudeCodeAdapter):
    """The Claude adapter for canned output: it asks for no API key."""

    def build_command(self, spec: AgentLaunchSpec) -> LaunchCommand:
        command = super().build_command(spec)
        return LaunchCommand(argv=command.argv, env=command.env, settings=command.settings)


class Lab:
    """One experiment on a copy of the fixture environment, with a Baseline C added."""

    def __init__(self, root: Path, env_dir: Path) -> None:
        self.root = root
        self.env_dir = env_dir
        self.runs_dir = root / "runs"
        self.sessions = LocalSessions()
        self.image_info = self.sessions.image_info
        self.setup = FakeSetup()
        self.grader: Any = grade
        self.graded: list[str] = []
        self.removed: list[str] = []
        self.logs: list[str] = []
        path = env_dir / "manifest.yaml"
        data = yaml.safe_load(path.read_text())
        b = data["configurations"][1]
        data["configurations"] += [
            {**b, "id": "baseline-c", "toggles": {**b["toggles"], "shared_context": True}},
            {**b, "id": "coordinated", "toggles": {**b["toggles"], "detection": "deterministic"}},
        ]
        for subtask in data["tasks"]["subtasks"]:
            prompt = subtask["instructions"]["baseline-b"]
            subtask["instructions"] |= {"baseline-c": prompt, "coordinated": prompt}
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        for name, steps in (
            ("whole", [*PRODUCER, *CONSUMER]),
            ("producer", PRODUCER),
            ("consumer", CONSUMER),
        ):
            self.program(name, steps)
        team = {"producer": "producer.json", "consumer": "consumer.json"}
        self.data: dict[str, Any] = {
            "schema_version": "1",
            "id": "exp",
            "description": "unit test",
            "environment": {
                "path": os.path.relpath(env_dir, root),
                "version": "0.1.0",
                "grader_version": "0.1.0",
            },
            "agent": {
                "provider": "scripted",
                "model": "scripted",
                "image": "unused",
                "service_check": None,
                "network": "none",
                "options": {},
                "base_rates": None,
            },
            "configurations": {
                "baseline-a": {
                    "per_agent": self.limits(1.0, 20),
                    "programs": {"whole": "whole.json"},
                },
                "baseline-b": {"per_agent": self.limits(0.5, 10), "programs": team},
                "baseline-c": {"per_agent": self.limits(0.5, 10), "programs": team},
            },
            "grading_seeds": [1, 2, 3],
            "success_threshold": 0.8,
            "budget": {"equivalence": "total", "ceiling_usd": None},
            "max_invalid_runs": 1,
            "runs": ["baseline-a", "baseline-b", "baseline-c"],
            "approval": dict(BLANK),
        }

    @staticmethod
    def limits(cost: float, calls: int) -> dict[str, Any]:
        return {"cost_usd": cost, "tool_calls": calls, "max_turns": calls, "wall_clock_s": 60}

    def program(self, name: str, steps: list[Any]) -> None:
        (self.root / f"{name}.json").write_text(json.dumps({"steps": steps}))

    def paid(self, *costs: float | None, approval: dict[str, Any] | None = None) -> None:
        """Switch to the Claude provider. Agents write their files and report a cost.

        ``costs`` are for the first turn of whole, producer, and consumer, in that order. By name,
        because the agents of a run start in parallel. Every other turn costs 0.1."""
        self.data["agent"] |= {
            "provider": "claude_code",
            "model": "claude-test",
            "network": "provider_only",
            "options": {"effort": "low", "autocompact_tokens": 100000},
        }
        for config in self.data["configurations"].values():
            config["programs"] = None
        self.data["approval"] = dict(APPROVED if approval is None else approval)
        self.data["budget"]["ceiling_usd"] = 5.0
        first = dict(zip(("whole", "producer", "consumer"), costs, strict=False))

        def behavior(spec: SandboxSpec, workspace: Path) -> Output:
            agent = spec.labels["agent"]
            for name in ("producer", "consumer") if agent == "whole" else (agent,):
                (workspace / name).mkdir()
                (workspace / name / "value.txt").write_text("42\n")
            cost = first.pop(agent, 0.1)
            if cost is None:  # worked, then was killed before it reported any usage
                return [claude_tool_call()], 137
            return [claude_tool_call(), claude_result(cost)], 0

        self.sessions.behavior = behavior

    def file(self) -> Path:
        path = self.root / "exp.yaml"
        path.write_text(yaml.safe_dump(self.data, sort_keys=False))
        return path

    def runner(self) -> ExperimentRunner:
        def count(env_dir: Path, artifact: Path, *, seeds: list[int], run_id: str) -> GradeResult:
            self.graded.append(run_id)
            result: GradeResult = self.grader(env_dir, artifact, seeds=seeds, run_id=run_id)
            return result

        return ExperimentRunner(
            load_experiment(self.file()),
            self.runs_dir,
            collaborators=Collaborators(
                self.sessions, count, self.removed.append, self.image_info, self.setup
            ),
            log=self.logs.append,
        )

    def run(self, max_runs: int | None = None) -> list[RunSummary]:
        return self.runner().run(max_runs)

    def files(self) -> dict[str, tuple[bytes, int]]:
        return {
            str(p.relative_to(self.runs_dir)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(self.runs_dir.rglob("*"))
            if p.is_file() and not p.name.endswith(".lock")
        }


@pytest.fixture
def lab(tmp_path: Path, env_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lab]:
    monkeypatch.setitem(experiment_module.PROVIDERS, "claude_code", _NoCredentials)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    yield Lab(tmp_path, env_dir)
    if (tmp_path / "runs").exists():
        make_writable(tmp_path / "runs")


# -- A, B, and C --------------------------------------------------------------------------------


def test_three_baselines_go_from_file_to_stored_grade(lab: Lab) -> None:
    summaries = lab.run()
    assert [s.run_id for s in summaries] == [
        "exp-01-baseline-a",
        "exp-02-baseline-b",
        "exp-03-baseline-c",
    ]
    for s in summaries:
        assert (s.outcome, s.success, s.composite, s.hard_fails) == ("graded", True, 1.0, [])
        assert s.synthetic is True and s.valid
        assert (lab.runs_dir / s.run_id / "grade.json").is_file()
    assert [[a.agent_id for a in s.agents] for s in summaries] == [
        ["whole"],
        ["producer", "consumer"],
        ["producer", "consumer"],
    ]
    manifest = json.loads((lab.runs_dir / "exp-01-baseline-a" / "run.json").read_text())
    assert manifest["synthetic"] is True and manifest["experiment_id"] == "exp"
    a, b, c = lab.sessions.configs
    assert a.owned_paths == {"whole": ("producer/**", "consumer/**")}
    assert b.owned_paths == {"producer": ("producer/**",), "consumer": ("consumer/**",)}
    assert [x.budgets.per_agent.tool_calls for x in (a, b, c)] == [20, 10, 10]


def test_decision_log_exists_only_in_c(lab: Lab) -> None:
    lab.run()
    logs = {p.parent.name: p.read_text() for p in lab.runs_dir.glob("*/decision-log.md")}
    assert logs == {"exp-03-baseline-c": "## entry\n## entry\n"}
    for spec in lab.sessions.specs:
        shared = spec.labels["run"] == "exp-03-baseline-c"
        assert (LOG_ENV in spec.env) is shared
        assert any(m.target == LOG_TARGET for m in spec.mounts) is shared


def test_out_of_bounds_edit_is_a_valid_unsuccessful_run_without_a_grade(lab: Lab) -> None:
    lab.data["runs"] = ["baseline-b"]
    lab.program("producer", [write("producer/value.txt"), write("consumer/other.txt")])
    (s,) = lab.run()
    assert (s.outcome, s.valid, s.success) == ("combination_failed", True, False)
    assert s.composite is None and s.criteria is None and s.hard_fails is None
    assert "consumer/other.txt" in str(s.combination.reason)
    assert not (lab.runs_dir / s.run_id / "grade.json").exists()
    assert s.out_of_area_edits is not None
    (edit,) = s.out_of_area_edits
    assert (edit.agent_id, edit.path) == ("producer", "consumer/other.txt")
    # The rest is a full solution. Its grade is kept apart and changes nothing above.
    assert s.diagnostic_grade is not None and s.diagnostic_grade.composite == 1.0
    assert (lab.runs_dir / s.run_id / "diagnostic-grade.json").is_file()
    assert lab.graded == [s.run_id]
    assert lab.run() == [s]  # finished: nothing to retry
    assert lab.graded == [s.run_id]


def test_overlapping_edits_get_no_diagnostic_grade(lab: Lab) -> None:
    path = lab.env_dir / "manifest.yaml"
    data = yaml.safe_load(path.read_text())
    for subtask in data["tasks"]["subtasks"]:
        subtask["owns"] = ["producer/**", "consumer/**"]
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    lab.data["runs"] = ["baseline-b"]
    lab.program("producer", [write("producer/value.txt"), write("stray.txt")])
    lab.program("consumer", [write("producer/value.txt", "43\n")])
    (s,) = lab.run()
    assert (s.outcome, s.valid, s.success) == ("combination_failed", True, False)
    assert [e.path for e in s.out_of_area_edits or []] == ["stray.txt"]
    assert s.diagnostic_grade is None and lab.graded == []


def test_out_of_area_edits_are_reported_per_configuration(lab: Lab) -> None:
    lab.data["runs"] = ["baseline-a", "baseline-b", "baseline-b"]
    lab.program("producer", [write("producer/value.txt"), write("notes.md")])
    assert out_of_area_lines(lab.run()) == [
        "baseline-a: out-of-area edits in 0 of 1 valid run(s)",
        "baseline-b: out-of-area edits in 2 of 2 valid run(s): producer: notes.md (x2)",
    ]


# -- a broken grading setup is never a score ----------------------------------------------------


def _failing_build(lab: Lab, times: int = 99) -> None:
    """The grader reports a build failure the first ``times`` times."""
    left = [times]

    def grader(env_dir: Path, artifact: Path, **kwargs: Any) -> GradeResult:
        if left[0] > 0:
            left[0] -= 1
            (artifact / "HARDFAIL").touch()  # the example grader's build failure
        return grade(env_dir, artifact, **kwargs)

    lab.grader = grader


def _attempts(lab: Lab, run_id: str) -> list[dict[str, Any]]:
    path = lab.runs_dir / run_id / "grading-attempts.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_build_failure_counts_only_if_the_starting_repo_builds(lab: Lab) -> None:
    lab.data["runs"] = ["baseline-a"]
    _failing_build(lab)
    (s,) = lab.run()
    assert (s.outcome, s.success, s.reward) == ("graded", False, 0.0)
    assert s.hard_fails == ["build-failure"] and lab.setup.builds == 1
    (attempt,) = _attempts(lab, s.run_id)
    assert attempt["images"] == {"base": ["sha256:1"]}
    assert attempt["starting_repo_problem"] is None and attempt["build_failure_repeated"] is True


def test_setup_failure_leaves_the_run_ungraded_until_it_is_fixed(lab: Lab) -> None:
    _failing_build(lab, times=1)
    lab.setup.problem = "build: cannot reach the registry"
    with pytest.raises(ExperimentError, match="setup is at fault"):
        lab.run()
    (s,) = lab.runner().summaries()
    assert (s.outcome, s.valid, s.success, s.reward) == ("ungraded", True, None, None)
    assert "cannot reach the registry" in str(s.grading_error)
    assert len(lab.sessions.configs) == 1  # nothing more was started

    lab.setup.problem = None
    first, *_ = lab.run()
    assert (first.outcome, first.success, first.grading_error) == ("graded", True, None)
    assert [a["error"] is None for a in _attempts(lab, s.run_id)] == [False, True]
    assert len(lab.sessions.configs) == 3  # the first run's agents were not run again


def test_build_failure_that_does_not_repeat_is_not_counted(lab: Lab) -> None:
    lab.data["runs"] = ["baseline-a"]
    _failing_build(lab, times=1)
    (s,) = lab.run()
    assert (s.outcome, s.success, s.hard_fails) == ("graded", True, [])
    assert _attempts(lab, s.run_id)[0]["build_failure_repeated"] is False


def test_missing_base_image_stops_the_experiment_before_any_agent(lab: Lab) -> None:
    lab.setup.missing = True
    with pytest.raises(ExperimentError, match=r"not starting .* not available locally"):
        lab.run()
    assert lab.sessions.configs == []


def test_base_image_that_changes_during_grading_gives_no_grade(lab: Lab) -> None:
    def grader(*args: Any, **kwargs: Any) -> GradeResult:
        lab.setup.base = {"base": ["sha256:2"]}
        return grade(*args, **kwargs)

    lab.grader = grader
    with pytest.raises(ExperimentError, match="images changed while"):
        lab.run()


def test_protected_edits_fail_the_combination_in_every_configuration(lab: Lab) -> None:
    for name in ("whole", "producer"):
        lab.program(name, [write("tests/visible.txt", "changed\n")])
    assert {s.outcome for s in lab.run()} == {"combination_failed"}


def test_grading_a_stored_run_again_gives_the_same_result(lab: Lab) -> None:
    lab.run()
    store = RunStore(lab.runs_dir)
    for run_id in store.list_runs():
        stored = store.load(run_id)
        first = json.loads(stored.layout.grade.read_text())
        again = grade_stored(lab.env_dir, stored).model_dump(mode="json")
        for key in ("started_at", "finished_at", "duration_s"):
            del first[key], again[key]
        assert again == first


# -- approval and ceiling -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(approval=dict(BLANK)), "approval is missing"),
        (lambda d: d["approval"].update(approved_by=None), "missing approved_by"),
        (lambda d: d["approval"].update(approved_by=" "), "missing approved_by"),
        (lambda d: d["approval"].update(date=None), "missing date"),
        (lambda d: d["approval"].update(date="2026-13-40"), "is not a date"),
        (lambda d: d["approval"].update(approved_ceiling_usd=4.99), "above the approved"),
        (lambda d: d["budget"].update(ceiling_usd=None), "ceiling_usd is not set"),
        (lambda d: d["agent"]["options"].update(effort=None), "undecided values: effort"),
        (lambda d: d["agent"].update(network="none"), "provider_only"),
        (
            lambda d: [c["per_agent"].update(cost_usd=None) for c in d["configurations"].values()],
            "no spending cap",
        ),
    ],
)
def test_paid_run_is_refused_before_anything_starts(
    lab: Lab, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    lab.paid()
    change(lab.data)
    with pytest.raises(ExperimentError, match=message):
        lab.run()
    assert lab.sessions.configs == [] and not lab.runs_dir.exists()


def test_approved_paid_run_passes_the_caps_to_the_provider(lab: Lab) -> None:
    lab.paid()
    summaries = lab.run()
    assert [s.outcome for s in summaries] == ["graded"] * 3
    assert all(s.synthetic is False for s in summaries)
    agent = json.loads((lab.runs_dir / "exp-02-baseline-b" / "run.json").read_text())["agents"][0]
    assert agent["provider_settings"] == {
        "effort": "low",
        "autocompact_tokens": 100000,
        "max_turns": 10,
        "max_budget_usd": 0.5,
    }


def test_missing_credential_stops_before_a_run_is_created(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(experiment_module.PROVIDERS, "claude_code", ClaudeCodeAdapter)
    lab.paid()
    with pytest.raises(ExperimentError, match="ANTHROPIC_API_KEY is not set"):
        lab.run()
    assert lab.sessions.configs == []


def test_image_that_does_not_exist_stops_before_a_run_is_created(lab: Lab) -> None:
    lab.sessions.image_id = None
    with pytest.raises(ExperimentError, match="image unused not found locally"):
        lab.run()
    assert lab.sessions.specs == []
    assert RunStore(lab.runs_dir).list_runs() == []


def test_the_files_image_is_used_and_its_id_recorded_for_every_run(lab: Lab) -> None:
    lab.run()
    assert {spec.image for spec in lab.sessions.specs} == {"unused"}
    for run_id in RunStore(lab.runs_dir).list_runs():
        (image,) = RunStore(lab.runs_dir).load(run_id).manifest.container_images
        assert (image.name, image.digest) == ("unused", IMAGE_ID)


def test_rebuilt_image_is_not_mixed_into_the_experiment(lab: Lab) -> None:
    def crash(*_: Any, **__: Any) -> GradeResult:
        raise GradingError("down")

    lab.grader = crash
    with pytest.raises(ExperimentError, match="could not be graded"):
        lab.run()
    launched = len(lab.sessions.configs)

    lab.grader = grade
    lab.sessions.image_id = rebuilt = "sha256:" + "ef" * 32
    with pytest.raises(ExperimentError) as refusal:
        lab.run()
    assert "not starting exp-02-baseline-b: the image unused" in str(refusal.value)
    assert IMAGE_ID in str(refusal.value) and rebuilt in str(refusal.value)
    assert len(lab.sessions.configs) == launched
    assert RunStore(lab.runs_dir).list_runs() == ["exp-01-baseline-a"]
    # The stored run stays valid, and its missing grade was made up for.
    (summary,) = lab.runner().summaries()
    assert (summary.valid, summary.outcome) == (True, "graded")

    lab.sessions.image_id = IMAGE_ID
    assert len(lab.run()) == 3


def test_finished_experiment_does_not_need_its_image(lab: Lab) -> None:
    lab.run()
    lab.sessions.image_id = "sha256:" + "ef" * 32
    assert len(lab.run()) == 3


# -- watched service ----------------------------------------------------------------------------


def _watched(lab: Lab, monkeypatch: pytest.MonkeyPatch, answer: str | None) -> RunSummary:
    """A run whose agent works, then hangs until the wall clock kills it."""
    monkeypatch.setattr(service_check, "INTERVAL_S", 0.02)
    monkeypatch.setattr(service_check, "CONFIRM_S", 0.02)

    def behavior(spec: SandboxSpec, workspace: Path) -> Output:
        lines, _ = scripted(spec, workspace)
        return lines, None

    lab.sessions.behavior = behavior
    lab.sessions.inside = lambda argv: "server log" if argv[-1] == "log" else answer
    lab.data["agent"]["service_check"] = {
        "name": "database",
        "command": ["ready?"],
        "evidence_command": ["log"],
    }
    for config in lab.data["configurations"].values():
        config["per_agent"]["wall_clock_s"] = 2
    lab.data["runs"] = ["baseline-a"]
    (summary,) = lab.run()
    return summary


@pytest.mark.parametrize(
    ("answer", "status", "evidence"),
    [
        (f"{service_check.ANSWER}2", "lost", "server log"),
        (f"{service_check.ANSWER}0", "not_lost", None),
        (None, "unavailable", None),
    ],
)
def test_service_label_is_separate_from_outcome_and_termination(
    lab: Lab,
    monkeypatch: pytest.MonkeyPatch,
    answer: str | None,
    status: str,
    evidence: str | None,
) -> None:
    summary = _watched(lab, monkeypatch, answer)
    (agent,) = summary.agents
    assert agent.service_check is not None
    assert (agent.service_check.status, agent.service_check.evidence) == (status, evidence)
    assert (summary.valid, summary.outcome, summary.success) == (True, "graded", True)
    assert (agent.termination_reason, agent.capped) == ("timeout", False)
    run = RunStore(lab.runs_dir).load(summary.run_id)
    assert run.manifest.agents[0].service_check == agent.service_check
    text = CliRunner().invoke(app, ["run", str(lab.file()), "--runs-dir", str(lab.runs_dir)]).stdout
    assert f"database_lost={'whole' if status == 'lost' else 'none'}" in text
    assert ("database_unchecked=whole" in text) == (status == "unavailable")


def test_unwatched_service_has_no_label(lab: Lab) -> None:
    assert all(a.service_check is None for s in lab.run() for a in s.agents)


def test_agent_that_never_started_has_an_unavailable_label(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.sessions.refuse = {"whole"}
    summary = _watched(lab, monkeypatch, f"{service_check.ANSWER}0")
    assert summary.valid is False
    check = summary.agents[0].service_check
    assert check is not None and check.status == "unavailable"


def test_ceiling_refuses_the_run_that_could_pass_it(lab: Lab) -> None:
    lab.paid(0.4, 0.3, 0.3)
    lab.data["budget"]["ceiling_usd"] = 1.9
    # 0.4 + 1.0 fits; 0.4 + 0.6 + 1.0 does not.
    with pytest.raises(ExperimentError, match="would pass the ceiling"):
        lab.run()
    assert len(lab.sessions.configs) == 2
    lab.data["budget"]["ceiling_usd"] = 2.0  # exactly enough, and a higher ceiling is allowed
    assert len(lab.run()) == 3


def test_unknown_cost_counts_as_the_full_cap_but_is_reported_unavailable(lab: Lab) -> None:
    lab.paid(0.4, None, 0.3)
    lab.data["runs"] = ["baseline-a", "baseline-b"]
    _, b = lab.run()
    assert [a.cost_usd for a in b.agents] == [None, 0.3]
    assert b.totals.cost_usd is None and b.totals.tokens.input is None
    assert "cost_usd" in b.totals.unavailable
    # A fresh runner works it out from the stored files alone.
    assert lab.runner().spent_usd() == pytest.approx(0.4 + 0.5 + 0.3)


def test_invalid_runs_count_as_spend_and_are_limited(lab: Lab) -> None:
    lab.paid()
    lab.data["max_invalid_runs"] = 0
    lab.sessions.refuse = {"whole"}
    with pytest.raises(ExperimentError, match=r"1 invalid run\(s\)"):
        lab.run()
    (s,) = lab.runner().summaries()
    assert (s.outcome, s.valid, s.success) == ("invalid", False, None)
    assert "environment_failure" in str(s.invalid_reason)
    assert lab.runner().spent_usd() == 1.0
    assert lab.graded == []


def test_ceiling_can_be_shared_between_experiments(lab: Lab) -> None:
    lab.paid(0.9)
    lab.data |= {"id": "canary", "runs": ["baseline-a"]}
    lab.run()
    lab.data |= {"id": "exp"}
    lab.data["budget"] |= {"ceiling_usd": 1.5, "shares_ceiling_with": ["canary"]}
    with pytest.raises(ExperimentError, match=r"USD 0\.9000 spent"):
        lab.run()


# -- run summary --------------------------------------------------------------------------------

RATES = {"input": 1.0, "output": 5.0, "cache_write": 1.25, "cache_read": 0.1}


def _claude_run(lab: Lab, outputs: dict[str, Output], **limits: Any) -> RunSummary:
    """One Baseline B run in which each agent prints the given stream and changes nothing."""
    lab.paid()
    lab.data["runs"] = ["baseline-b"]
    lab.data["agent"]["base_rates"] = RATES
    for config in lab.data["configurations"].values():
        config["per_agent"] |= limits
    lab.sessions.behavior = lambda spec, _: outputs[spec.labels["agent"]]
    (summary,) = lab.run()
    return summary


def test_tokens_are_summed_by_type_and_never_together(lab: Lab) -> None:
    lines = [claude_tool_call(), claude_result(0.25, (1, 2, 3, 4))]
    boundary = json.dumps({"type": "system", "subtype": "compact_boundary"})
    s = _claude_run(lab, {"producer": ([boundary, *lines], 0), "consumer": (lines, 0)})
    assert s.totals.tokens.model_dump() == {
        "input": 2,
        "output": 4,
        "cache_write": 6,
        "cache_read": 8,
    }
    assert s.totals.cost_usd == 0.5 and s.totals.tool_calls == 2
    assert [a.compactions for a in s.agents] == [1, 0] and s.totals.compactions == 1
    assert s.totals.unavailable == [] and not s.capped
    clocks = [a.wall_clock_s or 0.0 for a in s.agents]
    assert s.totals.wall_clock_s == max(clocks) > 0


def test_one_missing_value_makes_only_that_total_unavailable(lab: Lab) -> None:
    full = claude_result(0.25, (1, 2, 3, 4))
    partial = json.loads(full)
    for usage in ("modelUsage", "model_usage_since_last_result"):
        del partial[usage]["claude-test"]["cacheReadInputTokens"]
    s = _claude_run(lab, {"producer": ([full], 0), "consumer": ([json.dumps(partial)], 0)})
    assert s.agents[1].unavailable == ["tokens.cache_read"]
    assert s.totals.unavailable == ["tokens.cache_read"]
    assert s.totals.tokens.cache_read is None and s.totals.tokens.input == 2
    assert s.totals.cost_usd == 0.5


def test_usage_reported_before_an_agent_worked_on_is_not_its_total(lab: Lab) -> None:
    killed = ([claude_result(0.1), claude_tool_call()], None)  # hangs until the time limit
    s = _claude_run(
        lab, {"producer": killed, "consumer": ([claude_result(0.1)], 0)}, wall_clock_s=1
    )
    producer = s.agents[0]
    assert (producer.termination_reason, producer.termination_detail) == (
        "timeout",
        "agent:wall_clock_s",
    )
    assert producer.cost_usd is None and producer.tokens.output is None
    assert producer.tool_calls == 1
    assert not s.capped  # a timeout is reported, but is not a spending cap
    assert s.valid and s.outcome == "graded"


@pytest.mark.parametrize(
    ("fields", "reason", "detail", "capped"),
    [
        (
            {"subtype": "error_max_budget_usd", "terminal_reason": "budget_exhausted"},
            "budget_exhausted",
            "provider:max_budget_usd",
            True,
        ),
        (
            {"subtype": "error_max_turns", "terminal_reason": "max_turns"},
            "budget_exhausted",
            "provider:max_turns",
            True,
        ),
        (
            {"subtype": "success", "terminal_reason": "rapid_refill_breaker"},
            "error",
            "provider:rapid_refill_breaker",
            False,
        ),
    ],
)
def test_agents_stopped_by_the_provider_are_graded_and_marked(
    lab: Lab, fields: dict[str, Any], reason: str, detail: str, capped: bool
) -> None:
    # Over the harness's own cap of 0.5 as well, as after an overshoot, when the CLI hit its cap.
    stopped = claude_result(0.51 if capped else 0.1, is_error=True, **fields)
    s = _claude_run(lab, {"producer": ([stopped], 1), "consumer": ([claude_result(0.1)], 0)})
    producer = s.agents[0]
    assert (producer.termination_reason, producer.termination_detail) == (reason, detail)
    assert s.capped is producer.capped is capped and not s.agents[1].capped
    assert s.valid and s.outcome == "graded" and s.success is False


def test_provider_outage_is_an_invalid_run(lab: Lab) -> None:
    outage = claude_result(0.0, (0, 0, 0, 0), is_error=True, terminal_reason="api_error")
    s = _claude_run(lab, {"producer": ([outage], 1), "consumer": ([claude_result(0.1)], 0)})
    assert s.outcome == "invalid" and "provider:api_error" in str(s.invalid_reason)
    assert s.totals.cost_usd == 0.1  # still spent


def test_price_step_check(lab: Lab) -> None:
    tokens = (1_000_000, 100_000, 400_000, 2_000_000)
    base = 1.0 + 0.5 + 0.5 + 0.2
    outputs: dict[str, Output] = {
        "producer": ([claude_result(base, tokens)], 0),
        "consumer": ([claude_result(base * 1.5, tokens)], 0),
    }
    s = _claude_run(lab, outputs)
    assert [a.price_step for a in s.agents] == ["not_crossed", "mismatch"]


def test_price_step_is_unavailable_without_rates_or_with_another_model(lab: Lab) -> None:
    other = claude_result(0.1, model="claude-other")
    s = _claude_run(lab, {"producer": ([other], 0), "consumer": ([claude_tool_call()], 0)})
    assert [a.price_step for a in s.agents] == [None, None]


def test_scripted_runs_have_no_cost_and_no_invented_usage(lab: Lab) -> None:
    lab.program("whole", [{"usage": {"input_tokens": 7, "output_tokens": 3}}, *PRODUCER])
    s = lab.run(max_runs=1)[0]
    tokens = s.totals.tokens
    assert (tokens.input, tokens.output, tokens.cache_read) == (7, 3, None)
    assert s.totals.cost_usd is None and s.totals.compactions is None


# -- restart ------------------------------------------------------------------------------------


def test_restart_skips_finished_runs_and_changes_nothing(lab: Lab) -> None:
    first = lab.run(max_runs=2)
    before = lab.files()
    assert len(first) == 2
    assert len(lab.run()) == 3
    after = lab.files()
    assert {k: after[k] for k in before} == before
    assert len(lab.sessions.configs) == 3
    lab.run()
    assert len(lab.sessions.configs) == 3 and len(lab.graded) == 3


def test_grader_crash_leaves_the_run_ungraded_and_retryable(lab: Lab) -> None:
    def crash(*_: Any, **__: Any) -> GradeResult:
        raise GradingError("grader produced no output")

    lab.grader = crash
    with pytest.raises(ExperimentError, match="could not be graded"):
        lab.run()
    (s,) = lab.runner().summaries()
    assert (s.outcome, s.valid, s.success, s.composite) == ("ungraded", True, None, None)
    assert len(lab.sessions.configs) == 1  # no more spending while the grader is broken
    lab.grader = grade
    assert [s.outcome for s in lab.run()] == ["graded"] * 3
    assert lab.graded[:2] == ["exp-01-baseline-a"] * 2 and len(lab.sessions.configs) == 3


def test_run_that_cannot_be_graded_does_not_block_the_others(lab: Lab) -> None:
    def crash_on_first(*args: Any, run_id: str, **kwargs: Any) -> GradeResult:
        if run_id == "exp-01-baseline-a":
            raise GradingError("always")
        return grade(*args, run_id=run_id, **kwargs)

    lab.grader = crash_on_first
    with pytest.raises(ExperimentError):
        lab.run()
    assert [s.outcome for s in lab.run()] == ["ungraded", "graded", "graded"]


def test_crashed_run_is_kept_as_invalid_and_its_containers_are_removed(lab: Lab) -> None:
    class Died(BaseException):
        pass

    real = lab.sessions

    def die(config: SessionConfig) -> SessionResult:
        """Like SIGKILL: run.json exists, nothing was finalized."""
        real(config)
        root = lab.runs_dir / config.run_id
        make_writable(root)
        (root / "FINALIZED").unlink()
        data = json.loads((root / "run.json").read_text())
        data |= {"outcome": "running", "ended_at": None}
        for agent in data["agents"]:
            agent["termination_reason"] = None
        (root / "run.json").write_text(json.dumps(data))
        raise Died

    lab.sessions = die  # type: ignore[assignment]
    with pytest.raises(Died):
        lab.run()
    lab.sessions = real
    before = lab.files()
    crashed, *rest = lab.run()
    assert (crashed.outcome, crashed.valid, crashed.success) == ("invalid", False, None)
    assert "never finished" in str(crashed.invalid_reason)
    assert [s.outcome for s in rest] == ["graded", "graded"]
    assert lab.removed == ["exp-01-baseline-a"]
    after = lab.files()
    assert {k: after[k] for k in before} == before


def test_harness_error_stops_the_experiment_and_keeps_the_run(lab: Lab) -> None:
    def broken(spec: SandboxSpec, workspace: Path) -> Output:
        raise RuntimeError("boom")

    lab.sessions.behavior = broken  # becomes a failed start of the agent
    lab.data["max_invalid_runs"] = 0
    with pytest.raises(ExperimentError, match="invalid run"):
        lab.run()
    assert RunStore(lab.runs_dir).list_runs() == ["exp-01-baseline-a"]


@pytest.mark.parametrize("what", ["settings", "program", "environment", "order"])
def test_changed_experiment_is_not_mixed_with_stored_runs(lab: Lab, what: str) -> None:
    lab.run(max_runs=1)
    if what == "settings":
        lab.data["agent"]["model"] = "other"
    elif what == "program":
        lab.program("producer", [{"message": "different"}])
    elif what == "environment":
        (lab.env_dir / "repo" / "README.md").write_text("changed\n")
    else:
        lab.data["runs"] = ["baseline-b"]
    with pytest.raises(ExperimentError, match=r"changed since|not in this file's run list"):
        lab.run()
    assert len(lab.sessions.configs) == 1


def test_appending_runs_and_raising_the_ceiling_is_allowed(lab: Lab) -> None:
    lab.data["runs"] = ["baseline-a"]
    lab.run()
    lab.data["runs"] += ["baseline-a"]
    lab.data["description"] = "one more"
    assert [s.run_id for s in lab.run()] == ["exp-01-baseline-a", "exp-02-baseline-a"]


def test_one_runner_per_runs_directory(lab: Lab) -> None:
    lab.runs_dir.mkdir()
    with _lock(lab.runs_dir), pytest.raises(RunsDirBusyError):
        lab.run()
    assert lab.sessions.configs == []


# -- file checks --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d["configurations"].update(coordinated=d["configurations"]["baseline-b"]),
            "Stage 8",
        ),
        (lambda d: d["runs"].append("baseline-z"), "without limits"),
        (
            lambda d: d["configurations"]["baseline-a"]["per_agent"].update(cost_usd=0.5),
            "cost_usd differs per run",
        ),
        (
            lambda d: d["configurations"]["baseline-a"]["per_agent"].update(wall_clock_s=61),
            "wall_clock_s differs",
        ),
        (lambda d: d["budget"].update(equivalence="per_agent"), "differs per agent"),
        (lambda d: d.update(success_threshold=0.7), "success threshold"),
        (lambda d: d["environment"].update(version="9.9.9"), "environment version"),
        (lambda d: d["agent"].update(provider="nobody"), "unknown provider"),
        (lambda d: d["agent"]["options"].update(max_budget_usd=9), "set .* in per_agent"),
        (lambda d: d["configurations"]["baseline-b"].update(programs=None), "programs"),
        (lambda d: d.pop("approval"), "approval"),
        (lambda d: d["agent"].pop("image"), "'image' is a required property"),
        (lambda d: d["agent"].pop("service_check"), "'service_check' is a required property"),
    ],
)
def test_contradicting_files_are_refused(
    lab: Lab, change: Callable[[dict[str, Any]], Any], message: str
) -> None:
    change(lab.data)
    with pytest.raises(ExperimentError, match=message):
        load_experiment(lab.file())


def test_spend_of_an_uncapped_agent_with_unknown_cost_is_an_error(lab: Lab) -> None:
    lab.paid(None)
    lab.data["runs"] = ["baseline-a"]
    lab.run()
    run = RunStore(lab.runs_dir).load("exp-01-baseline-a")
    run.manifest.agents[0].budget.cost_usd = None
    with pytest.raises(ValueError, match="ceiling cannot be checked"):
        spend_for_ceiling(run)


# -- command ------------------------------------------------------------------------------------


def test_run_command_refuses_unapproved_paid_file(lab: Lab) -> None:
    lab.paid(approval=BLANK)
    args = ["run", str(lab.file()), "--runs-dir", str(lab.runs_dir)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1
    assert "not approved" in result.output
    assert not lab.runs_dir.exists()


def test_run_command_prints_stored_runs_marked_synthetic(lab: Lab) -> None:
    lab.run()
    args = ["run", str(lab.file()), "--runs-dir", str(lab.runs_dir)]
    text = CliRunner().invoke(app, args)
    assert text.exit_code == 0, text.output
    assert text.stdout.count("SYNTHETIC graded success=true") == 3
    assert "not results" in text.stdout
    data = json.loads(CliRunner().invoke(app, [*args, "--json"]).stdout)
    assert [RunSummary.model_validate(s).run_id for s in data] == [
        s.run_id for s in lab.runner().summaries()
    ]
