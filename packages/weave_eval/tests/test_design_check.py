"""The design check without Docker, a model, or any cost (see ``local_session``)."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from weave_core.adapters.claude_code import CREDENTIAL_ENV
from weave_core.sandbox.base import SandboxSpec
from weave_eval import cli as cli_module
from weave_eval.cli import app
from weave_eval.design_check import Collaborators, DesignCheckRunner, final_prompt, load_check
from weave_eval.experiment import ExperimentError

from .local_session import LocalSessions, NoCredentials, Output, claude_result, make_writable

ROOT = Path(__file__).resolve().parents[3]
CHECK_DIR = ROOT / "experiments" / "payments-v2-design-check"
FILES = {
    "payment": "services/payment-service/INTERFACE.md",
    "inventory": "services/inventory-service/INTERFACE.md",
    "events": "services/event-delivery/INTERFACE.md",
}
STOPPED: dict[str, Any] = {"subtype": "error_max_budget_usd", "terminal_reason": "budget_exhausted"}


class Lab:
    def __init__(self, root: Path) -> None:
        self.dir = root / "check"
        shutil.copytree(CHECK_DIR, self.dir)
        self.file = self.dir / "design-check.yaml"
        self.runs = root / "runs"
        self.sessions = LocalSessions(behavior=self.behave)
        self.cost: float | None = 0.01
        self.prompts: dict[tuple[str, str], str] = {}
        self.capped: set[str] = set()
        self.silent: set[tuple[str, str]] = set()
        self.link: Path | None = None
        self.removed: list[str] = []
        # Two repeats, because a session takes over a second here, all of it git.
        self.edit(
            repeats=2,
            approval={"approved_ceiling_usd": 1, "approved_by": "test", "date": "2026-01-01"},
        )

    def edit(self, **changes: Any) -> None:
        data = yaml.safe_load(self.file.read_text()) | changes
        self.file.write_text(yaml.safe_dump(data, sort_keys=False))

    def behave(self, spec: SandboxSpec, workspace: Path) -> Output:
        run, agent = spec.labels["run"], spec.labels["agent"]
        source = next(m.source for m in spec.mounts if str(m.target) == "/weave/input")
        self.prompts[run, agent] = (source / "prompt.md").read_text()
        target = workspace / FILES[agent]
        if (run, agent) not in self.silent:
            target.parent.mkdir(parents=True)
            if self.link is not None:
                target.symlink_to(self.link)
            else:
                target.write_text(f"{run} by {agent}\n")
        if run in self.capped:
            return [claude_result(self.cost, **STOPPED)], 1
        return [claude_result(self.cost)], 0

    def remove_containers(self, run_id: str, runs_dir: Path) -> None:
        assert runs_dir == self.runs.resolve()
        self.removed.append(run_id)

    def runner(self) -> DesignCheckRunner:
        return DesignCheckRunner(
            load_check(self.file),
            self.runs,
            collaborators=Collaborators(self.sessions, NoCredentials, self.remove_containers),
        )


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    yield Lab(tmp_path)
    make_writable(tmp_path)


def _id(repeat: int, step: str) -> str:
    return f"payments-v2-design-check-02-r{repeat:02d}-{step}"


def test_the_committed_settings_are_as_planned() -> None:
    d = load_check(CHECK_DIR / "design-check.yaml").definition
    assert d.id == "payments-v2-design-check-02"
    assert (d.model, d.effort, d.repeats) == ("claude-haiku-5-5", "medium", 5)
    assert (d.per_agent.cost_usd, d.ceiling_usd) == (0.05, 0.90)
    assert d.ceiling_usd + 0.0894 <= 1  # what -01 spent, within the approved USD 1


def test_the_command_starts_nothing_without_approval(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a copy with a blank approval, whatever the committed file says, and with fake agents."""
    monkeypatch.delenv(CREDENTIAL_ENV, raising=False)
    fake = Collaborators(lab.sessions, NoCredentials, lab.remove_containers)
    monkeypatch.setattr(
        cli_module, "DesignCheckRunner", partial(DesignCheckRunner, collaborators=fake)
    )
    command = ["design-check", str(lab.file), "--runs-dir", str(lab.runs), "--max-repeats", "1"]
    lab.edit(approval={"approved_ceiling_usd": None, "approved_by": None, "date": None})
    refused = CliRunner().invoke(app, command)
    assert refused.exit_code == 1 and "approval.approved_by is blank" in refused.output
    assert lab.sessions.configs == [] and not lab.runs.exists()


def test_five_repeats_with_one_exchange_each(lab: Lab) -> None:
    lab.edit(repeats=5)
    repeats = lab.runner().run()
    assert [r.problem for r in repeats] == [None] * 5
    assert len(lab.sessions.configs) == 10
    for number in range(1, 6):
        for agent in FILES:
            draft, final = (lab.prompts[_id(number, step), agent] for step in ("draft", "final"))
            assert "DRAFT of" not in draft
            # Every agent sees all three drafts of its own repeat, and nothing of another repeat.
            for other in FILES:
                assert f"{_id(number, 'draft')} by {other}" in final
            assert final.count(" by ") - draft.count(" by ") == 3
            copy = repeats[number - 1].copies / "final" / f"{agent}.md"
            assert copy.read_text() == f"{_id(number, 'final')} by {agent}\n"
    assert lab.runner().spent_usd() == pytest.approx(0.3)


def test_agents_get_the_contract_and_their_prompt_only(lab: Lab) -> None:
    seen: list[set[str]] = []

    def behave(spec: SandboxSpec, workspace: Path) -> Output:
        assert {str(m.target) for m in spec.mounts} == {"/workspace", "/weave/input"}
        source = next(m.source for m in spec.mounts if str(m.target) == "/weave/input")
        assert [p.name for p in source.iterdir()] == ["prompt.md"]
        seen.append({p.name for p in workspace.iterdir()} - {".git"})
        return lab.behave(spec, workspace)

    lab.sessions.behavior = behave
    lab.runner().run(max_repeats=1)
    assert seen == [{"CONTRACTS.md", "README.md"}] * 6


def test_continues_after_a_stop(lab: Lab) -> None:
    lab.runner().run(max_repeats=1)
    assert len(lab.sessions.configs) == 2
    repeats = lab.runner().run()
    assert len(repeats) == 2 and len(lab.sessions.configs) == 4
    lab.runner().run()
    assert len(lab.sessions.configs) == 4


def test_a_stopped_agent_makes_the_repeat_unusable_and_one_is_replaced(lab: Lab) -> None:
    lab.capped = {_id(1, "draft")}
    repeats = lab.runner().run()
    assert [r.problem is None for r in repeats] == [False, True, True]
    assert "max_budget_usd" in str(repeats[0].problem)
    assert not (lab.runs / _id(1, "final")).exists()


def test_only_one_unusable_repeat_is_replaced(lab: Lab) -> None:
    lab.capped = {_id(1, "draft"), _id(2, "draft")}
    assert [r.problem is None for r in lab.runner().run()] == [False, False, True]


def test_a_missing_file_is_judged_not_replaced(lab: Lab) -> None:
    lab.silent = {(_id(1, "draft"), "events"), (_id(1, "final"), "payment")}
    first = lab.runner().run(max_repeats=1)[0]
    assert first.problem is None and first.missing == ("payment",)
    assert "(this role wrote no draft)" in lab.prompts[_id(1, "final"), "inventory"]


def test_a_link_is_never_followed(lab: Lab, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("host secret")
    lab.link = secret
    first = lab.runner().run(max_repeats=1)[0]
    assert first.missing == tuple(FILES)
    assert all("host secret" not in prompt for prompt in lab.prompts.values())


@pytest.mark.parametrize("cost", [0.12, None])
def test_the_ceiling_holds_even_if_every_agent_passes_its_cap(lab: Lab, cost: float | None) -> None:
    """USD 0.12 is close to the cap of 0.05 plus the most it can be passed by, 0.08."""
    lab.cost = cost
    lab.edit(repeats=5)
    with pytest.raises(ExperimentError, match=r"would pass the ceiling of USD 0\.9$"):
        lab.runner().run()
    assert 0.6 < lab.runner().spent_usd() <= 0.9


def test_changed_inputs_need_a_new_id(lab: Lab) -> None:
    lab.runner().run(max_repeats=1)
    lab.edit(repeats=5)  # not something a run depends on
    lab.runner().run(max_repeats=0)
    contract = lab.dir / "repo" / "CONTRACTS.md"
    contract.write_text(contract.read_text() + "\nmore\n")
    with pytest.raises(ExperimentError, match="changed since"):
        lab.runner().run()


def test_a_crashed_round_ends_its_repeat(lab: Lab) -> None:
    lab.runner().run(max_repeats=1)
    marker = lab.runs / _id(1, "final") / "FINALIZED"
    os.chmod(marker.parent, 0o755)
    marker.unlink()
    repeats = lab.runner().run(max_repeats=0)
    assert repeats[0].problem == "the final round never finished"
    assert lab.removed == [_id(1, "final")]


def test_a_long_draft_is_cut_and_says_so() -> None:
    text = final_prompt("role", "round", {"a": ("a.md", "x" * 50_000), "b": ("b.md", "short")})
    assert text.count("x") == 40_000 and "(cut here" in text and "short" in text
