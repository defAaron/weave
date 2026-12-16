"""The ``database_lost`` label in the real payments-v1 sandbox, with scripted agents and no grading.

The agents stop, restart, or delete the PostgreSQL that the image started. The probe is the one in
``experiments/scripted-pipeline/baselines.yaml``. Skipped without Docker or the image, or an error
instead with ``WEAVE_REQUIRE_DOCKER_TESTS=1``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from weave_contracts.models import GradeResult, RunSummary, ServiceCheck
from weave_core.runstore import RunStore
from weave_core.sandbox.docker import DockerCli
from weave_eval.experiment import ExperimentError, load_experiment
from weave_eval.grading import GradingError
from weave_eval.runner import Collaborators, ExperimentRunner

from .local_session import make_writable

pytestmark = pytest.mark.docker

SOURCE = Path(__file__).resolve().parents[3] / "experiments" / "scripted-pipeline"
IMAGE = "weave/payments-v1-agent:0.2.0"
STOP = "pg_ctl --pgdata=/tmp/postgres/data --mode=fast stop"
START = "pg_ctl --pgdata=/tmp/postgres/data --log=/tmp/postgres/server.log start"
WALL_CLOCK_S = 45


def _not_graded(*_: Any, **__: Any) -> GradeResult:
    raise GradingError("not graded in this test")


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    cli = DockerCli()
    if not cli.available() or cli.image_info(IMAGE) is None:
        reason = f"Docker or the image {IMAGE} is not available"
        if os.environ.get("WEAVE_REQUIRE_DOCKER_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    yield tmp_path
    make_writable(tmp_path)


def _run(
    root: Path, config_id: str, commands: Mapping[str, list[str]], wall_clock_s: float
) -> tuple[RunSummary, dict[str, ServiceCheck]]:
    data = yaml.safe_load((SOURCE / "baselines.yaml").read_text())
    data["environment"]["path"] = str((SOURCE / data["environment"]["path"]).resolve())
    config = data["configurations"][config_id]
    config["per_agent"]["wall_clock_s"] = wall_clock_s
    for agent, steps in commands.items():
        config["programs"][agent] = f"{agent}.json"
        program = {"steps": [{"run": command} for command in steps]}
        (root / f"{agent}.json").write_text(json.dumps(program))
    data["configurations"] = {config_id: config}
    data["runs"] = [config_id]
    path = root / "experiment.yaml"
    path.write_text(yaml.safe_dump(data))
    runner = ExperimentRunner(
        load_experiment(path), root / "runs", collaborators=Collaborators(grader=_not_graded)
    )
    with pytest.raises(ExperimentError, match="not graded in this test"):
        runner.run()
    (summary,) = runner.summaries()
    checks = {a.agent_id: a.service_check for a in summary.agents if a.service_check is not None}
    return summary, checks


def test_stopped_server_is_labelled_and_the_run_stays_valid(root: Path) -> None:
    summary, checks = _run(
        root,
        "baseline-b",
        {
            "payment": [STOP, "sleep 10"],
            "inventory": ["sleep 10"],
            "events": [STOP, "sleep 600"],
        },
        WALL_CLOCK_S,
    )
    assert {a: c.status for a, c in checks.items()} == {
        "payment": "lost",
        "inventory": "not_lost",
        "events": "lost",
    }, checks
    assert {a.agent_id: a.termination_reason for a in summary.agents} == {
        "payment": "completed",
        "inventory": "completed",
        "events": "timeout",
    }
    # Valid, and combined like any other: only the grading is left out here.
    assert (summary.valid, summary.outcome) == (True, "ungraded")
    assert summary.combination.status == "combined"
    for agent in ("payment", "events"):
        assert checks[agent].outages == 1
        evidence = checks[agent].evidence or ""
        assert "oom_kill 0" in evidence and "database system is shut down" in evidence
    assert checks["inventory"].evidence is None

    # Nothing reached the agents' event streams: every line is the scripted agent's own JSON.
    layout = RunStore(root / "runs").load(summary.run_id).layout
    for agent in checks:
        events = [json.loads(x) for x in layout.agent(agent).trace.read_text().splitlines()]
        assert not [e for e in events if e["kind"] == "error"]


def test_restarted_server_is_not_lost_but_the_outage_is_recorded(root: Path) -> None:
    summary, checks = _run(
        root, "baseline-a", {"whole": [STOP, "sleep 10", START, "sleep 10"]}, WALL_CLOCK_S
    )
    assert (checks["whole"].status, checks["whole"].outages) == ("not_lost", 1), checks
    assert summary.valid


def test_deleted_data_directory_is_a_lost_server(root: Path) -> None:
    """PostgreSQL notices the missing files within about a minute and shuts itself down."""
    summary, checks = _run(root, "baseline-a", {"whole": ["rm -rf /tmp/*", "sleep 90"]}, 150)
    assert checks["whole"].status == "lost", checks
    assert "No such file" in (checks["whole"].evidence or "")
    assert summary.valid
