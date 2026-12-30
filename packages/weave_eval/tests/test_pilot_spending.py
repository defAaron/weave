"""The pilot's own files, ``canary.yaml`` and ``pilot.yaml``, without a model and without any cost.

The approval block is replaced, in a temporary copy. Sandboxes and grading are replaced. In
the Docker test each agent is the real pinned CLI, started with the command the runner built, in a
container without a network, against ``fake_messages_api.py``. What it reports as cost is the CLI's
own price list applied to made-up token counts. These are tests of the accounting, never results.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from weave_contracts.models import GradeResult, RunSummary
from weave_core.adapters.claude_code import CLAUDE_CODE_IMAGE, CREDENTIAL_ENV
from weave_core.sandbox.base import SandboxSpec
from weave_core.sandbox.docker import DOCKER_DIR, SandboxOptions
from weave_eval import experiment as experiment_module
from weave_eval.env.manifest import load_manifest
from weave_eval.experiment import ExperimentError, load_experiment
from weave_eval.runner import Collaborators, ExperimentRunner

from .local_session import (
    FakeSetup,
    LocalSessions,
    NoCredentials,
    Output,
    claude_result,
    claude_tool_call,
    make_writable,
)

ROOT = Path(__file__).resolve().parents[3]
PILOT_DIR = ROOT / "experiments" / "payments-v1-pilot-01"
FAKE_API = ROOT / "packages/weave_core/tests/adapters/fake_messages_api.py"
EXAMPLE_GRADE = ROOT / "packages/contracts/examples/valid/grade-result.json"
CEILING = 5.0
APPROVED = {
    "canary": {"approved_ceiling_usd": 5, "approved_by": "Aaron Dutta", "date": "2026-12-21"},
    "pilot": {"approved_ceiling_usd": 5, "approved_by": "Aaron Dutta", "date": "2026-12-27"},
}
TYPES = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_write": "cache_creation_input_tokens",
    "cache_read": "cache_read_input_tokens",
}


class Pilot:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions = LocalSessions()
        for name in ("canary", "pilot"):
            data = yaml.safe_load((PILOT_DIR / f"{name}.yaml").read_text())
            # Exactly what a person approved. Any other change to an approval must fail here.
            assert data["approval"] == APPROVED[name]
            assert data["budget"]["ceiling_usd"] == CEILING
            data["environment"]["path"] = str((PILOT_DIR / data["environment"]["path"]).resolve())
            # The pilot ran on the version its files name and cannot run on a later one. The budget
            # tested here does not depend on the version, so take the one that is checked out.
            manifest = load_manifest(Path(data["environment"]["path"]))
            data["environment"]["version"] = manifest.version
            data["environment"]["grader_version"] = manifest.grading.grader_version
            data["approval"] = {
                "approved_ceiling_usd": CEILING,
                "approved_by": "unit test",
                "date": "2026-01-01",
            }
            (root / f"{name}.yaml").write_text(yaml.safe_dump(data, sort_keys=False))

    def runner(self, name: str) -> ExperimentRunner:
        """A new one each time, as after a restart: it knows only the files."""

        def grader(env_dir: Path, artifact: Path, *, seeds: list[int], run_id: str) -> GradeResult:
            data = json.loads(EXAMPLE_GRADE.read_text()) | {"run_id": run_id}
            return GradeResult.model_validate(data)

        return ExperimentRunner(
            load_experiment(self.root / f"{name}.yaml"),
            self.root / "runs",
            collaborators=Collaborators(
                self.sessions, grader, lambda *_: None, self.sessions.image_info, FakeSetup()
            ),
        )


@pytest.fixture
def pilot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Pilot]:
    monkeypatch.setitem(experiment_module.PROVIDERS, "claude_code", NoCredentials)
    yield Pilot(tmp_path)
    make_writable(tmp_path)


def test_one_ceiling_covers_canary_and_pilot_across_restarts(pilot: Pilot) -> None:
    """Every agent passes its cap by USD 0.03. A new runner for every run."""
    caps = {"canary": 0.10, "baseline-a": 0.75, "baseline-b": 0.25}

    def behavior(spec: SandboxSpec, _: Path) -> Output:
        run_id = spec.labels["run"]
        cap = caps["canary" if "canary" in run_id else run_id.split("-", 5)[-1]]
        stopped: dict[str, Any] = {
            "subtype": "error_max_budget_usd",
            "terminal_reason": "budget_exhausted",
        }
        return [claude_tool_call(), claude_result(cap + 0.03, **stopped)], 1

    pilot.sessions.behavior = behavior
    pilot.runner("canary").run()
    assert pilot.runner("pilot").spent_usd() == pytest.approx(0.39)
    spent = [0.39]
    with pytest.raises(ExperimentError, match="would pass the ceiling") as refused:
        for _ in range(6):
            pilot.runner("pilot").run(max_runs=1)
            spent.append(pilot.runner("pilot").spent_usd())
    # A, B, B, A, A fit. The last B could take the total to 4.41 + 0.75.
    assert spent == pytest.approx([0.39, 1.17, 2.01, 2.85, 3.63, 4.41])
    assert "USD 4.4100 spent" in str(refused.value)
    assert pilot.runner("canary").spent_usd() == pytest.approx(4.41)
    assert max(spent) <= CEILING


@pytest.fixture(scope="module")
def claude_image() -> None:
    for target in ("agent-sandbox", "agent-sandbox-claude"):
        build = subprocess.run(
            [str(DOCKER_DIR / "build.sh"), target], capture_output=True, text=True, timeout=1800
        )
        if build.returncode != 0:
            pytest.fail(f"{target} build failed:\n{(build.stdout + build.stderr)[-1500:]}")


class FakeApiAgents:
    """Plays every agent with the real CLI and keeps what the fake API served to each."""

    def __init__(self, scenario: dict[str, Any]) -> None:
        self.scenario = scenario
        self.requests: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.argv: list[tuple[str, ...]] = []

    def __call__(self, spec: SandboxSpec, _workspace: Path) -> Output:
        options = SandboxOptions()
        env = {**spec.env, CREDENTIAL_ENV: "fake-key-no-network"}
        argv = [
            "docker", "run", "--rm", "--network", "none", "--label", "weave.test=pilot-fake-api",
            "--user", options.user, "-e", f"HOME={options.home}",
            "--tmpfs",
            f"{options.home}:rw,exec,nosuid,nodev,uid={options.uid},gid={options.gid},mode=0700",
            "-v", f"{FAKE_API}:/fake_messages_api.py:ro",
            *(a for m in spec.mounts for a in ("-v", f"{m.source}:{m.target}:ro")),
            *(a for key, value in env.items() for a in ("-e", f"{key}={value}")),
            CLAUDE_CODE_IMAGE,
            "python3", "/fake_messages_api.py", json.dumps(self.scenario), *spec.argv,
        ]  # fmt: skip
        done = subprocess.run(argv, capture_output=True, text=True, timeout=300)
        assert done.returncode == 0, done.stderr[-2000:]
        report = json.loads(done.stdout)
        self.argv.append(tuple(spec.argv))
        self.requests[spec.labels["run"], spec.labels["agent"]] = report["requests"]
        return report["stdout"], report["exit_code"]


def _prices(requests: list[dict[str, Any]], rates: dict[str, float]) -> list[float]:
    return [sum(r["usage"][TYPES[t]] * rates[t] for t in TYPES) / 1e6 for r in requests]


@pytest.mark.docker
def test_real_cli_stops_at_its_cap_and_tokens_match_what_was_served(
    pilot: Pilot, claude_image: None
) -> None:
    # Each answer claims 30,000 output tokens, so a few of them reach a cap.
    agents = FakeApiAgents({"steps": 80, "step_chars": 400, "output_tokens": 30_000})
    pilot.sessions.behavior = agents
    rates = yaml.safe_load((PILOT_DIR / "pilot.yaml").read_text())["agent"]["base_rates"]
    summaries: list[RunSummary] = pilot.runner("canary").run()
    summaries += pilot.runner("pilot").run(max_runs=1)
    summaries += pilot.runner("pilot").run(max_runs=1)[1:]
    assert [s.configuration for s in summaries] == ["baseline-b", "baseline-a", "baseline-b"]

    caps = [0.10, 0.75, 0.25]
    served_total = 0.0
    for summary, cap in zip(summaries, caps, strict=True):
        assert summary.capped and summary.valid
        by_type = dict.fromkeys(TYPES, 0)
        for agent in summary.agents:
            requests = agents.requests[summary.run_id, agent.agent_id]
            served = {t: sum(r["usage"][key] for r in requests) for t, key in TYPES.items()}
            assert agent.tokens.model_dump() == served
            assert min(served.values()) > 0
            for t in TYPES:
                by_type[t] += served[t]

            # It stops after the call that passes the cap, so it overshoots by less than that call.
            prices = _prices(requests, rates)
            assert agent.cost_usd is not None
            assert agent.cost_usd == pytest.approx(sum(prices), rel=1e-6)
            assert agent.termination_detail == "provider:max_budget_usd"
            assert sum(prices[:-1]) < cap <= sum(prices)
            print(
                f"EVIDENCE {summary.run_id} {agent.agent_id}: cap {cap:.2f}, calls {len(prices)}, "
                f"cost {agent.cost_usd:.6f}, over by {agent.cost_usd - cap:.6f}, "
                f"last call {prices[-1]:.6f}, tokens {served}, "
                f"max_tokens {sorted({r['body']['max_tokens'] for r in requests})}"
            )
            served_total += sum(prices)
        assert summary.totals.tokens.model_dump() == by_type

    # What the ceiling counts is everything that was served, canary included.
    assert pilot.runner("pilot").spent_usd() == pytest.approx(served_total, rel=1e-6)
    for argv in agents.argv:
        assert argv[argv.index("--effort") + 1] == "medium"
        assert argv[argv.index("--autocompact") + 1] == "100000"
