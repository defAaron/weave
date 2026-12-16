"""``weave-eval run`` end to end with scripted agents: real sandboxes, real payments-v1 grader.

Uses the experiment files in ``experiments/scripted-pipeline``. No model and no cost. Their grades
show that the pipeline works and are never results.

Skipped without Docker or the image (``environments/payments-v1/runtime/agent/build.sh``), or an
error instead with ``WEAVE_REQUIRE_DOCKER_TESTS=1``. Three graded runs take many minutes, so that
test also needs ``WEAVE_PIPELINE_TEST=1``, which CI sets.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from weave_core.runstore import RunStore
from weave_core.sandbox.docker import DockerCli
from weave_eval.experiment import load_experiment
from weave_eval.runner import ExperimentRunner, grade_stored

from .local_session import make_writable

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS = ROOT / "experiments" / "scripted-pipeline"
ENV_DIR = ROOT / "environments" / "payments-v1"
IMAGE = "weave/payments-v1-agent:0.2.0"


@pytest.fixture
def runs_dir(tmp_path: Path) -> Iterator[Path]:
    cli = DockerCli()
    if not cli.available() or cli.image_info(IMAGE) is None:
        reason = f"Docker or the image {IMAGE} is not available"
        if os.environ.get("WEAVE_REQUIRE_DOCKER_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    yield tmp_path / "runs"
    make_writable(tmp_path)


def test_out_of_bounds_edit(runs_dir: Path) -> None:
    runner = ExperimentRunner(load_experiment(EXPERIMENTS / "out-of-bounds.yaml"), runs_dir)
    (summary,) = runner.run()
    assert (summary.outcome, summary.valid, summary.success) == ("combination_failed", True, False)
    assert summary.synthetic is True
    assert "services/inventory-service/NOTES.md" in str(summary.combination.reason)
    assert not (runs_dir / summary.run_id / "grade.json").exists()


@pytest.mark.skipif(
    os.environ.get("WEAVE_PIPELINE_TEST") != "1", reason="slow: set WEAVE_PIPELINE_TEST=1"
)
def test_baselines_a_b_and_c(runs_dir: Path) -> None:
    runner = ExperimentRunner(load_experiment(EXPERIMENTS / "baselines.yaml"), runs_dir)
    summaries = runner.run()
    assert [s.configuration for s in summaries] == ["baseline-a", "baseline-b", "baseline-c"]
    for s in summaries:
        run_dir = runs_dir / s.run_id
        assert (s.synthetic, s.valid, s.outcome) == (True, True, "graded"), s
        assert [a.termination_reason for a in s.agents] == ["completed"] * len(s.agents)
        assert (run_dir / "grade.json").is_file()
        # The edits reached the grader and compiled, and nothing looked like tampering.
        assert s.hard_fails is not None
        assert not {"build-failure", "tampering"} & set(s.hard_fails)
        assert s.totals.cost_usd is None
        count = len(s.agents)
        assert s.totals.tokens.model_dump() == {
            "input": count,
            "output": 2 * count,
            "cache_write": 3 * count,
            "cache_read": 4 * count,
        }
        assert (run_dir / "decision-log.md").exists() == (s.configuration == "baseline-c")
    log = (runs_dir / summaries[2].run_id / "decision-log.md").read_text()
    assert sorted(line.split()[-1] for line in log.splitlines() if line.startswith("## ")) == [
        "events",
        "inventory",
        "payment",
    ]

    # The same edits were made by one agent and by three, and grading again changes nothing.
    stored = RunStore(runs_dir).load(summaries[0].run_id)
    first = json.loads(stored.layout.grade.read_text())
    again = grade_stored(ENV_DIR, stored)
    assert {c["id"]: c["outcome"] for c in first["checks"]} == {
        c.id: c.outcome for c in again.checks
    }
    assert (again.composite, again.artifact_hash) == (first["composite"], first["artifact_hash"])
