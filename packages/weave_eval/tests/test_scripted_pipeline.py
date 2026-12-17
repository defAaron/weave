"""``weave-eval run`` end to end with scripted agents: real sandboxes, real payments-v1 grader.

Uses the experiment files in ``experiments/scripted-pipeline``. No model and no cost. Their grades
show that the pipeline works and are never results.

The grader waits out many time limits on such weak services (over 20 minutes per run on a laptop),
so the tests with real grades also need ``WEAVE_PIPELINE_TEST=1``. CI does not set it.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.models import GradeResult
from weave_eval.experiment import ExperimentError, load_experiment
from weave_eval.grading import GradingError
from weave_eval.runner import Collaborators, ExperimentRunner

from .local_session import FakeSetup, make_writable

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS = ROOT / "experiments" / "scripted-pipeline"


@pytest.fixture
def runs_dir(tmp_path: Path, payments_image: str) -> Iterator[Path]:
    yield tmp_path / "runs"
    make_writable(tmp_path)


def test_out_of_bounds_edit(runs_dir: Path) -> None:
    """Up to the diagnostic grade, which is replaced by a look at what would be graded."""
    seen: list[bool] = []

    def look(env_dir: Path, artifact: Path, **_: Any) -> GradeResult:
        seen.append((artifact / "services/inventory-service/NOTES.md").exists())
        raise GradingError("not graded in this test")

    experiment = load_experiment(EXPERIMENTS / "out-of-bounds.yaml")
    runner = ExperimentRunner(
        experiment, runs_dir, collaborators=Collaborators(grader=look, setup=FakeSetup())
    )
    with pytest.raises(ExperimentError, match="not graded in this test"):
        runner.run()
    assert seen == [False]
    (summary,) = runner.summaries()
    assert (summary.outcome, summary.valid, summary.success) == ("combination_failed", True, False)
    assert summary.synthetic is True
    assert "services/inventory-service/NOTES.md" in str(summary.combination.reason)
    assert not (runs_dir / summary.run_id / "grade.json").exists()
    assert [(e.agent_id, e.path) for e in summary.out_of_area_edits or []] == [
        ("payment", "services/inventory-service/NOTES.md")
    ]


@pytest.mark.skipif(
    os.environ.get("WEAVE_PIPELINE_TEST") != "1", reason="slow: set WEAVE_PIPELINE_TEST=1"
)
def test_diagnostic_grade_of_an_out_of_bounds_edit(runs_dir: Path) -> None:
    runner = ExperimentRunner(load_experiment(EXPERIMENTS / "out-of-bounds.yaml"), runs_dir)
    (s,) = runner.run()
    assert (s.outcome, s.valid, s.success, s.composite) == ("combination_failed", True, False, None)
    assert s.diagnostic_grade is not None
    assert not {"build-failure", "tampering"} & set(s.diagnostic_grade.hard_fails)
    assert not (runs_dir / s.run_id / "grade.json").exists()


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

    # One agent and three agents made the same edits, so the combined trees are the same.
    # Grading the same tree three times must give the same result.
    grades = [json.loads((runs_dir / s.run_id / "grade.json").read_text()) for s in summaries]
    assert len({g["artifact_hash"] for g in grades}) == 1
    outcomes = [{c["id"]: c["outcome"] for c in g["checks"]} for g in grades]
    assert outcomes[0] == outcomes[1] == outcomes[2]
