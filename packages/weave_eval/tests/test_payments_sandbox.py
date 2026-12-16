"""An agent in the payments-v1 sandbox can carry out the checklist its prompt gives it.

A scripted agent (no model, no cost) runs every command of the prompts' "Build, run, and test"
section through a real :class:`~weave_core.session.Session`, with the default sandbox settings and
no network, on the environment's starting repository.

Docker is needed. Locally the tests are skipped without it. With ``WEAVE_REQUIRE_DOCKER_TESTS=1``
(set by CI) a missing daemon or image is an error instead, so the check cannot silently not run. An
image that fails to build always fails the tests.
``WEAVE_PAYMENTS_AGENT_IMAGE`` tests another image, which must already exist, for example
``weave/payments-v1-agent:0.2.0-claude``.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.generated.run_manifest_schema import RunBudgets, RunConfiguration
from weave_contracts.models import EnvironmentRef
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.sandbox.docker import DockerCli, SandboxOptions
from weave_core.session import AgentSpec, EnvironmentInput, Session, SessionConfig, SessionResult
from weave_core.trace.reader import read_trace
from weave_eval.env.manifest import load_manifest

pytestmark = pytest.mark.docker

ENV_DIR = Path(__file__).resolve().parents[3] / "environments" / "payments-v1"
BUILD_SCRIPT = ENV_DIR / "runtime" / "agent" / "build.sh"
DEFAULT_IMAGE = "weave/payments-v1-agent:0.2.0"
IMAGE = os.environ.get("WEAVE_PAYMENTS_AGENT_IMAGE") or DEFAULT_IMAGE

REQUIRED = os.environ.get("WEAVE_REQUIRE_DOCKER_TESTS") == "1"
if REQUIRED and not DockerCli().available():
    # At import, because a hook in another conftest may turn docker-marked tests into skips.
    raise RuntimeError("WEAVE_REQUIRE_DOCKER_TESTS=1 but no Docker daemon is available")

AGENT = "alpha"
SERVICES = {
    "order-service",
    "payment-service",
    "inventory-service",
    "event-delivery",
    "fake-gateway",
    "chaos-transport",
}

# The e2e step is the prompt's command; the extra arguments only add a machine-readable report. (The
# root script runs a second `npm run`, hence the second `--`.)
E2E = "npm run test:e2e -- -- --reporter=default --reporter=json --outputFile.json=/tmp/e2e.json"
E2E_REPORT = (
    'node -e \'const r = JSON.parse(fs.readFileSync("/tmp/e2e.json"));'
    " console.log(JSON.stringify(r.testResults.flatMap(f => f.assertionResults.map(t =>"
    " [t.title, t.status, t.failureMessages.map(m => m.split(`\\n`)[0])]))))'"
)
CHECKLIST = (
    "npm ci",
    "npm run build",
    "npm test",
    "scripts/dev-up.sh",
    E2E,
    E2E_REPORT,
    "scripts/dev-down.sh",
)

# On the starting repository the owned services only serve /healthz. Every other e2e test begins by
# setting stock in inventory-service, whose skeleton has no such route.
HEALTH_TEST = "all services are healthy"
SKELETON_FAILURE = "Error: POST /admin/stock → 404"
SKELETON_FAILING_TESTS = {
    "happy path: an order with stock and payment is CONFIRMED and the unit is sold",
    "insufficient stock: the order is CANCELLED with stock_rejected",
    "declined payment: the order is CANCELLED with payment_failed and the stock is released",
    "customer cancel: the order is CANCELLED with customer_cancelled and nothing is kept",
}


@dataclass(frozen=True)
class Step:
    exit_code: int
    stdout: str
    stderr: str


def _unavailable(reason: str) -> None:
    if REQUIRED:
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope="module")
def image() -> str:
    cli = DockerCli()
    if not cli.available():
        _unavailable("Docker daemon not available")
    output = ""
    if IMAGE == DEFAULT_IMAGE:
        build = subprocess.run([str(BUILD_SCRIPT)], capture_output=True, text=True, timeout=1800)
        output = (build.stdout + build.stderr)[-1500:]
        if build.returncode != 0:
            # An older image of the same tag may exist; testing it would prove nothing.
            pytest.fail(f"could not build {IMAGE} (no network for the build?):\n{output}")
    if cli.image_info(IMAGE) is None:
        _unavailable(f"image {IMAGE} not found")
    return IMAGE


@pytest.fixture(scope="module")
def work_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("payments-sandbox")
    yield root
    # Finalized runs are read-only; make them deletable for pytest's cleanup.
    for directory, _, _ in os.walk(root):
        os.chmod(directory, stat.S_IRWXU)


def _run(
    work_dir: Path,
    image: str,
    run_id: str,
    commands: Sequence[str],
    options: SandboxOptions | None = None,
) -> SessionResult:
    program = work_dir / f"{run_id}.json"
    program.write_text(json.dumps({"steps": [{"run": c} for c in commands]}))
    manifest = load_manifest(ENV_DIR)
    config = SessionConfig(
        run_id=run_id,
        environment=EnvironmentInput(
            repo_dir=ENV_DIR / manifest.repo.path,
            ref=EnvironmentRef(
                id=manifest.id, version=manifest.version, content_hash="sha256:" + "ab" * 32
            ),
            grader_only=tuple(ENV_DIR / p for p in manifest.grader_only_paths),
            root=ENV_DIR,
        ),
        agents=[AgentSpec(AGENT, AGENT, ScriptedAdapter(), "scripted", program)],
        configuration=RunConfiguration.model_validate(
            {
                "id": "baseline-a",
                "agents": "whole",
                "toggles": {
                    "shared_context": False,
                    "detection": "off",
                    "interventions": "off",
                    "integration_validation": False,
                },
            }
        ),
        budgets=RunBudgets.model_validate(
            {"per_agent": {"wall_clock_s": 900}, "total": {}, "equivalence": "total"}
        ),
        runs_dir=work_dir / "runs",
        # One root per run: cleanup removes it, and Docker Desktop can fail to see a directory that
        # was deleted and recreated at the same path.
        work_root=work_dir / f"work-{run_id}",
        image=image,
        labels={"weave.test": "payments-sandbox"},
        sandbox_options=options or SandboxOptions(),
        fsync=False,
    )
    return Session(config).run()


def _events(result: SessionResult) -> list[dict[str, Any]]:
    lines = result.layout.agent(AGENT).trace.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


@pytest.fixture(scope="module")
def steps(image: str, work_dir: Path) -> dict[str, Step]:
    """Every checklist command with its outcome as recorded in the trace."""
    result = _run(work_dir, image, "checklist", CHECKLIST)
    agent = result.layout.agent(AGENT)
    stderr = agent.stderr.read_text()
    assert result.agents[AGENT].termination_reason == "completed", stderr
    assert len(list(read_trace(agent.trace, allow_partial_tail=False))) == len(_events(result))

    commands: dict[str, str] = {}
    outcomes: dict[str, Step] = {}
    for event in _events(result):
        payload = event["payload"]
        # An unparsed line would mean the entrypoint wrote to the agent's event stream.
        assert event["kind"] != "error", payload
        if event["kind"] == "tool_call":
            commands[payload["id"]] = payload["input"]["command"]
        elif event["kind"] == "tool_result":
            outcomes[commands[payload["id"]]] = Step(
                payload["exit_code"], payload["stdout"], payload["stderr"]
            )
    assert tuple(outcomes) == CHECKLIST
    # Dependencies, build output, logs, and the database must not end up in the agent's work.
    assert agent.final_patch.read_text() == ""
    return outcomes


@pytest.mark.parametrize(
    "command", ["npm ci", "npm run build", "npm test", "scripts/dev-up.sh", "scripts/dev-down.sh"]
)
def test_checklist_step_succeeds(steps: dict[str, Step], command: str) -> None:
    step = steps[command]
    assert step.exit_code == 0, f"{command}\n{step.stdout}\n{step.stderr}"


def test_dev_scripts_start_and_stop_every_service(steps: dict[str, Step]) -> None:
    assert "==> all services healthy" in steps["scripts/dev-up.sh"].stdout
    # dev-down.sh also exits 0 when nothing runs, so check that it had all six to stop.
    stopped = steps["scripts/dev-down.sh"].stdout.splitlines()
    assert set(stopped) == {f"stopped {name}" for name in SERVICES}


def test_e2e_reaches_the_system_and_fails_only_on_the_skeletons(steps: dict[str, Step]) -> None:
    e2e, report = steps[E2E], steps[E2E_REPORT]
    assert report.exit_code == 0, f"{e2e.stdout}\n{e2e.stderr}\n{report.stderr}"
    results = {title: (status, errors) for title, status, errors in json.loads(report.stdout)}
    assert results.pop(HEALTH_TEST) == ("passed", [])
    assert set(results) == SKELETON_FAILING_TESTS
    for title, (status, errors) in results.items():
        assert status == "failed", title
        assert len(errors) == 1 and errors[0].startswith(SKELETON_FAILURE), (title, errors)
    assert e2e.exit_code == 1


def test_agent_does_not_run_without_its_database(image: str, work_dir: Path) -> None:
    """Too small a /tmp for a data directory: loud failure, and no agent output at all."""
    result = _run(work_dir, image, "no-database", ["true"], SandboxOptions(tmp_size="8m"))
    agent = result.layout.agent(AGENT)
    assert result.outcome == "environment_failure"
    assert result.agents[AGENT].termination_reason == "environment_failure"
    assert "the agent command was not run" in agent.stderr.read_text()
    assert agent.stdout.read_text() == ""
