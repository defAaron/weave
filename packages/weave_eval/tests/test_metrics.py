"""weave_eval.metrics on hand-made synthetic runs (tests/fixtures/metrics). Not results."""

from __future__ import annotations

import copy
import json
import os
import stat
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.models import (
    BootstrapSettings,
    ConflictReport,
    Estimate,
    ExperimentMetrics,
    RunLabels,
    RunManifest,
    RunSummary,
)
from weave_contracts.schemas import schema_dir, validate
from weave_core.layout import label_file
from weave_core.runstore import RunStore, write_json_atomic
from weave_eval.metrics import RunInput, compute_metrics, load_runs, metrics_from_runs

FIXTURES = Path(__file__).parent / "fixtures" / "metrics"
EXAMPLES = schema_dir().parent / "examples" / "valid"
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
SETTINGS = BootstrapSettings(resamples=500, seed=11, confidence=0.95, method="percentile")
TOKEN_KEYS = ("input", "output", "cache_write", "cache_read")


# -- building inputs from the compact fixtures ---------------------------------------------------


def _agent(agent_id: str, lost: bool) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "role": agent_id,
        "provider": "scripted",
        "model": "scripted",
        "termination_reason": "completed",
        "termination_detail": None,
        "service_check": (
            {
                "name": "database",
                "status": "lost" if lost else "not_lost",
                "outages": int(lost),
                "checks": 10,
                "last_check_age_s": 1.0,
                "evidence": "synthetic",
            }
        ),
        "capped": False,
        "price_step": None,
        "tokens": dict.fromkeys(TOKEN_KEYS),
        "cost_usd": None,
        "tool_calls": None,
        "compactions": None,
        "wall_clock_s": None,
        "unavailable": [],
    }


def summary(spec: dict[str, Any], experiment_id: str) -> RunSummary:
    outcome = spec["outcome"]
    tokens = dict(zip(TOKEN_KEYS, spec.get("tokens", [None] * 4), strict=True))
    totals = {
        "tokens": tokens,
        "cost_usd": spec.get("cost_usd"),
        "tool_calls": spec.get("tool_calls"),
        "compactions": 0,
        "wall_clock_s": spec.get("wall_clock_s"),
    }
    totals["unavailable"] = [
        *(f"tokens.{k}" for k, v in tokens.items() if v is None),
        *(k for k in ("cost_usd", "tool_calls", "wall_clock_s") if totals[k] is None),
    ]
    data = {
        "schema_version": "1",
        "run_id": spec["run_id"],
        "experiment_id": spec.get("experiment_id", experiment_id),
        "configuration": spec["configuration"],
        "synthetic": True,
        "valid": outcome != "invalid",
        "invalid_reason": spec.get("invalid_reason"),
        "outcome": outcome,
        "success": spec.get("success"),
        "success_threshold": 0.8,
        "composite": spec.get("composite"),
        "reward": spec.get("reward"),
        "criteria": spec.get("criteria"),
        "hard_fails": spec.get("hard_fails"),
        "grading_error": None,
        "out_of_area_edits": spec.get("out_of_area", []),
        "diagnostic_grade": spec.get("diagnostic"),
        "combination": {
            "status": "combination_failed" if outcome == "combination_failed" else "combined",
            "reason": "out-of-area edit" if outcome == "combination_failed" else None,
        },
        "capped": spec.get("capped", False),
        "agents": [_agent(a, spec.get("lost_database") == a) for a in spec["agents"]],
        "totals": totals,
    }
    validate("run-summary", data)
    return RunSummary.model_validate(data)


def main_runs() -> list[RunInput]:
    fixture = json.loads((FIXTURES / "runs.json").read_text())
    return [
        RunInput(
            summary=summary(spec, fixture["experiment_id"]),
            seeds=tuple(spec["seeds"]),
            reports=(),
            labels=(),
            env_failure=spec.get("env_failure", False),
        )
        for spec in fixture["runs"]
    ]


def _labels(run_id: str, spec: dict[str, Any]) -> RunLabels:
    data = {
        "schema_version": "1",
        "run_id": run_id,
        "labeler": spec["labeler"],
        "labeled_at": "2026-12-02T00:00:00Z",
        "detector_output_present": True,
        "detector_output_seen": spec["seen"],
        "failure_labels": [],
        "true_conflicts": [
            {
                "id": c["id"],
                "changes": [{"agent_id": a, "path": p, "symbol": None} for a, p in c["changes"]],
                "basis": "incompatible_assumption",
                "failed_checks": [],
                "evidence": "synthetic",
                "both_sides_visible_at": c["visible"],
            }
            for c in spec["conflicts"]
        ],
        "notes": None,
    }
    validate("run-labels", data)
    return RunLabels.model_validate(data)


def _report(run_id: str, spec: dict[str, Any]) -> ConflictReport:
    data = {
        "schema_version": "1",
        "id": spec["id"],
        "run_id": run_id,
        "created_at": spec["created_at"],
        "revisions": [
            {"agent_id": a, "worktree": f".worktrees/{a}", "commit": "a" * 40}
            for a in spec["agents"]
        ],
        "conflict_type": "interface_mismatch",
        "origin": "deterministic",
        "confidence": 0.9,
        "summary": "synthetic",
        "evidence": [{"agent_id": a, "file": f} for a, f in spec["files"]],
        "proposed_instructions": [],
        "status": "open",
        "llm_usage": None,
    }
    validate("conflict-report", data)
    return ConflictReport.model_validate(data)


def coordination_runs() -> list[RunInput]:
    fixture = json.loads((FIXTURES / "coordination.json").read_text())
    runs = []
    for i, spec in enumerate(fixture["runs"]):
        base = {
            "run_id": spec["run_id"],
            "configuration": "coordinated",
            "agents": fixture["agents"],
            "tokens": [1, 1, 1, 1],
            "cost_usd": 1.0,
            "tool_calls": 1,
            "wall_clock_s": 1.0,
        }
        if spec["valid"]:
            base |= {"outcome": "graded", "success": True, "composite": 1.0, "reward": 1.0}
            base |= {"criteria": {"functional": 1.0}, "hard_fails": []}
        else:
            base |= {"outcome": "invalid", "invalid_reason": "aborted (no reason recorded)"}
        runs.append(
            RunInput(
                summary=summary(base, fixture["experiment_id"]),
                seeds=(i,),
                reports=tuple(_report(spec["run_id"], r) for r in spec["reports"]),
                labels=tuple(_labels(spec["run_id"], lb) for lb in spec["labels"]),
                env_failure=False,
            )
        )
    return runs


def compute(runs: list[RunInput], experiment: str = "exp-m", **kw: Any) -> ExperimentMetrics:
    kw.setdefault("settings", SETTINGS)
    kw.setdefault("reference", None)
    metrics = metrics_from_runs(runs, experiment_ids=[experiment], now=NOW, **kw)
    validate("experiment-metrics", metrics.model_dump(mode="json"))
    return metrics


def value(estimate: Estimate) -> float:
    assert estimate.value is not None, estimate.unavailable_reason
    return estimate.value


@pytest.fixture(scope="module")
def metrics() -> ExperimentMetrics:
    return compute(main_runs())


# -- scope -----------------------------------------------------------------------------------------


def test_scope_and_order(metrics: ExperimentMetrics) -> None:
    assert metrics.runs == [f"exp-m-a{i}" for i in range(1, 5)] + [
        f"exp-m-b{i}" for i in range(1, 5)
    ]  # the run of experiment "other" is left out
    assert list(metrics.configurations) == ["baseline-a", "baseline-b"]
    assert metrics.synthetic is True
    assert metrics.generated_at == NOW


def test_input_order_does_not_matter(metrics: ExperimentMetrics) -> None:
    assert compute(main_runs()[::-1]) == metrics


# -- correctness ---------------------------------------------------------------------------------


def test_run_counts_and_invalid_reasons(metrics: ExperimentMetrics) -> None:
    a = metrics.configurations["baseline-a"]
    assert (a.runs_total, a.runs_valid, a.runs_invalid, a.runs_ungraded) == (4, 3, 1, 0)
    assert a.invalid_reasons == {"environment_failure": 1}
    assert value(a.environment_failure_rate) == 0.25
    assert a.environment_failure_rate.n == 4
    b = metrics.configurations["baseline-b"]
    assert (b.runs_total, b.runs_valid, b.runs_invalid, b.runs_ungraded) == (4, 4, 0, 1)
    assert b.invalid_reasons == {}
    assert value(b.environment_failure_rate) == 0.0


def test_success_rate_excludes_invalid_and_ungraded(metrics: ExperimentMetrics) -> None:
    a = metrics.configurations["baseline-a"].success_rate
    assert value(a) == pytest.approx(2 / 3)  # a1, a3 of a1..a3; a4 invalid
    assert a.n == 3
    assert a.ci_low is not None and a.ci_high is not None
    assert a.ci_low <= 2 / 3 <= a.ci_high
    b = metrics.configurations["baseline-b"].success_rate
    assert value(b) == pytest.approx(1 / 3)  # b1 of b1..b3; b4 ungraded, b2 failed combination
    assert b.n == 3


def test_reward_counts_failed_combination_as_zero_and_ignores_diagnostic(
    metrics: ExperimentMetrics,
) -> None:
    a = metrics.configurations["baseline-a"]
    assert value(a.reward) == pytest.approx((0.9 + 0.0 + 0.8) / 3)  # hard fail = 0
    assert a.reward_sd == pytest.approx(0.4932882862316247)
    b = metrics.configurations["baseline-b"]
    # b2's diagnostic composite of 1.0 would make this 2.5 / 3.
    assert value(b.reward) == pytest.approx((1.0 + 0.0 + 0.5) / 3)
    assert b.reward.n == 3
    assert value(b.criteria["functional"]) == pytest.approx(0.75)  # b1, b3 only
    assert b.criteria["functional"].n == 2
    assert value(a.criteria["integration"]) == pytest.approx((0.8 + 0.6 + 0.8) / 3)
    assert (a.hard_fail_runs, b.hard_fail_runs) == (1, 0)
    assert b.combination_failed_runs == 1
    assert b.out_of_area_runs == 1
    assert b.lost_database_runs == 1
    assert a.lost_database_runs == 0


def test_diagnostic_grade_never_changes_any_number(metrics: ExperimentMetrics) -> None:
    runs = main_runs()
    altered = []
    for run in runs:
        s = run.summary
        if s.diagnostic_grade is not None:
            grade = s.diagnostic_grade.model_copy(update={"composite": 0.0, "criteria": {}})
            s = s.model_copy(update={"diagnostic_grade": grade})
        altered.append(RunInput(s, run.seeds, run.reports, run.labels, run.env_failure))
    assert compute(altered) == metrics


# -- tokens and cost ----------------------------------------------------------------------------


def test_tokens_by_type_with_missing_not_zero(metrics: ExperimentMetrics) -> None:
    a = metrics.configurations["baseline-a"].tokens
    assert (value(a.input), a.input.n, a.input.missing) == (150.0, 2, 1)  # a3 input unknown
    assert (value(a.output), a.output.n, a.output.missing) == (20.0, 3, 0)
    assert value(a.cache_write) == 40.0
    assert value(a.cache_read) == 400.0
    b = metrics.configurations["baseline-b"].tokens
    assert value(b.input) == 325.0  # all four valid runs, the ungraded one included
    assert value(b.output) == 32.5


def test_no_combined_token_total_anywhere(metrics: ExperimentMetrics) -> None:
    text = json.dumps(metrics.model_dump(mode="json"))
    assert "total_tokens" not in text
    assert set(metrics.configurations["baseline-a"].tokens.model_dump()) == set(TOKEN_KEYS)


def test_cost(metrics: ExperimentMetrics) -> None:
    a = metrics.configurations["baseline-a"]
    assert value(a.cost_per_run_usd) == 2.0
    assert a.cost_total_usd == 6.5  # the invalid run's 0.5 is spend
    assert a.cost_per_successful_run_usd.model_dump() == {
        "value": 3.0,  # (1 + 2 + 3) / 2, the failure's cost included
        "total_cost_usd": 6.0,
        "successful_runs": 2,
        "unavailable_reason": None,
    }
    assert a.capped_runs == 1
    assert value(a.tool_calls) == 20.0
    assert value(a.wall_clock_s) == 200.0
    b = metrics.configurations["baseline-b"]
    assert value(b.cost_per_run_usd) == pytest.approx(10 / 3)
    assert b.cost_per_run_usd.missing == 1
    assert b.cost_total_usd is None
    assert b.cost_per_successful_run_usd.model_dump() == {
        "value": None,
        "total_cost_usd": None,
        "successful_runs": 1,
        # b4 is valid but ungraded: its success is unknown, so the denominator is too.
        "unavailable_reason": "unavailable: 1 valid runs not graded yet",
    }


def test_per_run_rows_copy_each_run_summary(metrics: ExperimentMetrics) -> None:
    rows = metrics.per_run
    assert rows is not None
    runs = {r.summary.run_id: r.summary for r in main_runs()}
    assert [r.run_id for r in rows] == metrics.runs  # invalid and ungraded runs included
    assert any(not r.valid for r in rows)
    for r in rows:
        s = runs[r.run_id]
        assert (r.configuration, r.valid, r.success, r.capped) == (
            s.configuration,
            s.valid,
            s.success,
            s.capped,
        )
        assert r.cost_usd == s.totals.cost_usd
        assert r.agent_wall_clock_s == s.totals.wall_clock_s
        got = [getattr(r, f"{k}_tokens") for k in TOKEN_KEYS]
        assert got == [getattr(s.totals.tokens, k) for k in TOKEN_KEYS]
    assert any(r.cost_usd is None for r in rows)  # unavailable stays null, never estimated


def test_cost_per_successful_run_undefined_without_success() -> None:
    runs = [r for r in main_runs() if r.summary.run_id in ("exp-m-a2", "exp-m-b2")]
    out = compute(runs)
    for config, total in (("baseline-a", 2.0), ("baseline-b", 5.0)):
        cps = out.configurations[config].cost_per_successful_run_usd
        assert cps.value is None
        assert cps.total_cost_usd == total
        assert cps.unavailable_reason == "undefined: no successful run"
    # One run each: no interval.
    est = out.configurations["baseline-a"].cost_per_run_usd
    assert (est.n, est.ci_low, est.ci_high) == (1, None, None)


def test_token_ratios_against_baseline_a(metrics: ExperimentMetrics) -> None:
    (ratio,) = metrics.token_ratios
    assert (ratio.numerator, ratio.denominator) == ("baseline-b", "baseline-a")
    assert value(ratio.input) == pytest.approx(325 / 150)
    assert value(ratio.output) == pytest.approx(32.5 / 20)
    assert ratio.input.ci_low is not None


def test_token_ratio_zero_denominator() -> None:
    runs = main_runs()
    zeroed = []
    for run in runs:
        s = run.summary
        if s.configuration == "baseline-a":
            tokens = s.totals.tokens.model_copy(update={"cache_write": 0})
            s = s.model_copy(update={"totals": s.totals.model_copy(update={"tokens": tokens})})
        zeroed.append(RunInput(s, run.seeds, run.reports, run.labels, run.env_failure))
    (ratio,) = compute(zeroed).token_ratios
    assert ratio.cache_write.value is None
    assert ratio.cache_write.unavailable_reason == "undefined: reference mean is 0"


def test_no_token_ratios_without_reference() -> None:
    runs = [r for r in main_runs() if r.summary.configuration == "baseline-b"]
    assert compute(runs).token_ratios == []
    with pytest.raises(ValueError, match="reference"):
        compute(runs, reference="baseline-z")


# -- comparisons and determinism ---------------------------------------------------------------


def test_comparisons_paired_and_unpaired(metrics: ExperimentMetrics) -> None:
    by_metric = {c.metric: c for c in metrics.comparisons}
    assert len(metrics.comparisons) == 3
    success = by_metric["success_rate"]
    assert (success.a, success.b, success.paired_by_seed) == ("baseline-a", "baseline-b", True)
    assert value(success.difference) == pytest.approx(-1 / 3)  # seeds 1..3: 0, 0, -1
    assert success.difference.n == 3
    reward = by_metric["reward"]
    assert reward.paired_by_seed is True
    assert value(reward.difference) == pytest.approx((0.1 + 0.0 - 0.3) / 3)
    cost = by_metric["cost_per_run_usd"]
    # a has costs for seeds 1, 2, 3; b for seeds 1, 2, 4 (3 unknown): not pairable.
    assert cost.paired_by_seed is False
    assert value(cost.difference) == pytest.approx(10 / 3 - 2.0)
    assert (cost.difference.n, cost.difference.missing) == (6, 1)


def test_duplicate_seed_is_not_paired() -> None:
    runs = main_runs()
    dup = [
        RunInput(r.summary, (1,), r.reports, r.labels, r.env_failure)
        if r.summary.run_id == "exp-m-b3"
        else r
        for r in runs
    ]
    by_metric = {c.metric: c for c in compute(dup).comparisons}
    assert by_metric["success_rate"].paired_by_seed is False
    assert value(by_metric["success_rate"].difference) == pytest.approx(1 / 3 - 2 / 3)


def test_deterministic_for_a_seed(metrics: ExperimentMetrics) -> None:
    again = compute(main_runs())
    assert again.model_dump(mode="json") == metrics.model_dump(mode="json")
    other = compute(main_runs(), settings=SETTINGS.model_copy(update={"seed": 12}))
    assert other.configurations["baseline-a"].reward.value == pytest.approx(
        metrics.configurations["baseline-a"].reward.value
    )
    intervals = [(c.difference.ci_low, c.difference.ci_high) for c in metrics.comparisons] + [
        (e.ci_low, e.ci_high) for e in (metrics.configurations["baseline-b"].tokens.input,)
    ]
    other_intervals = [(c.difference.ci_low, c.difference.ci_high) for c in other.comparisons] + [
        (e.ci_low, e.ci_high) for e in (other.configurations["baseline-b"].tokens.input,)
    ]
    assert intervals != other_intervals


# -- coordination --------------------------------------------------------------------------------


def test_no_coordination_block_without_reports_or_labels(metrics: ExperimentMetrics) -> None:
    assert metrics.configurations["baseline-a"].coordination is None
    assert metrics.configurations["baseline-b"].coordination is None


def test_detection_precision_recall_latency() -> None:
    out = compute(coordination_runs(), experiment="exp-c")
    coord = out.configurations["coordinated"].coordination
    assert coord is not None
    # exp-c-3 labels were made after seeing detector output; exp-c-4 is invalid.
    assert coord.runs_labeled == 2
    assert (coord.reports, coord.true_conflicts) == (5, 4)
    assert value(coord.precision) == pytest.approx(4 / 5)  # r1, r2, r4, r5 match
    assert value(coord.recall) == pytest.approx(3 / 4)  # t1, t3, t4 matched; t2 not
    assert coord.precision.n == 2
    latency = coord.detection_latency_s
    assert value(latency) == pytest.approx((30 + 120) / 2)  # t1 earliest r1; t3 r4
    assert (latency.n, latency.missing) == (2, 1)  # t4 has no visibility time
    assert coord.overhead is None


def test_kappa_between_primary_and_second_labeler() -> None:
    coord = compute(coordination_runs(), experiment="exp-c").configurations["coordinated"]
    assert coord.coordination is not None
    kappa = coord.coordination.kappa
    # Units (ledger,pay), (ledger,refunds), (pay,refunds) in exp-c-1 and exp-c-2:
    # alice Y Y N | N Y Y, bob Y N N | N Y N: po = 4/6, pe = 4/9, kappa = 0.4.
    assert value(kappa) == pytest.approx(0.4)
    assert kappa.n == 6


def test_kappa_null_without_double_labels() -> None:
    runs = [
        RunInput(r.summary, r.seeds, r.reports, r.labels[:1], r.env_failure)
        for r in coordination_runs()
    ]
    coord = compute(runs, experiment="exp-c").configurations["coordinated"].coordination
    assert coord is not None
    assert coord.kappa.value is None
    assert coord.kappa.unavailable_reason == "no double-labeled runs"


# -- loading from a run store ---------------------------------------------------------------------


def _restore_writable(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames, "."]:
            p = Path(dirpath) / name
            if not p.is_symlink():
                os.chmod(p, stat.S_IMODE(p.stat().st_mode) | stat.S_IWUSR)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    runs = tmp_path / "runs"
    yield RunStore(runs)
    if runs.exists():
        _restore_writable(runs)


def _store_run(
    store: RunStore,
    run_id: str,
    experiment: str,
    configuration: str,
    *,
    env_failure: bool,
    clocks: Mapping[str, float] | None = None,
) -> None:
    data = json.loads((EXAMPLES / "run-manifest.json").read_text())
    template = data["agents"][0]
    data |= {"run_id": run_id, "experiment_id": experiment, "synthetic": True, "seeds": [7]}
    data["configuration"] = copy.deepcopy(data["configuration"]) | {"id": configuration}
    data["agents"] = [{**template, "agent_id": a, "role": a} for a in ("pay", "ledger")]
    layout = store.create(RunManifest.model_validate(data))
    reports = layout.conflict_reports
    reports.mkdir(parents=True)
    report = json.loads((EXAMPLES / "conflict-report.json").read_text()) | {"run_id": run_id}
    write_json_atomic(reports / "cr-0001.json", report)
    for agent, seconds in (clocks or {}).items():
        event = json.loads((EXAMPLES / "trace-event.json").read_text())
        event |= {"run_id": run_id, "agent_id": agent, "seq": 0, "kind": "termination"}
        event |= {"source": "harness", "unavailable": []}
        event["payload"] = {"budget": {"used": {"wall_clock_s": seconds}}}
        trace = layout.agent(agent).trace
        trace.parent.mkdir(parents=True, exist_ok=True)
        trace.write_text(json.dumps(event) + "\n")
    store.record_termination(layout, "pay", "environment_failure" if env_failure else "completed")
    store.record_termination(layout, "ledger", "completed")
    ended = datetime(2026, 12, 1, tzinfo=UTC)
    store.finalize(layout, "environment_failure" if env_failure else "completed", ended)
    for labeler in ("carol", "bob"):
        label = json.loads((EXAMPLES / "run-labels.json").read_text())
        label |= {"run_id": run_id, "labeler": labeler}
        path = label_file(store.runs_dir, run_id, labeler)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, label)


def test_load_runs_and_compute_from_store(store: RunStore) -> None:
    _store_run(store, "run-l1", "exp-l", "coordinated", env_failure=False)
    _store_run(store, "run-l2", "exp-l", "coordinated", env_failure=True)
    _store_run(store, "run-x1", "exp-other", "coordinated", env_failure=False)

    inputs = load_runs(store, experiment_ids=["exp-l"], labeler="carol")
    assert [i.summary.run_id for i in inputs] == ["run-l1", "run-l2"]
    first, second = inputs
    assert first.seeds == (7,)
    assert (first.env_failure, second.env_failure) == (False, True)
    assert [r.id for r in first.reports] == ["cr-0001"]
    assert [lb.labeler for lb in first.labels] == ["carol", "bob"]  # primary first
    assert [
        lb.labeler for lb in load_runs(store, experiment_ids=["exp-l"], labeler=None)[0].labels
    ] == [
        "bob",
        "carol",
    ]
    assert load_runs(store, experiment_ids=["exp-l"], labeler="dave")[0].labels == ()

    out = compute_metrics(store, experiment_ids=["exp-l"], settings=SETTINGS, now=NOW)
    config = out.configurations["coordinated"]
    assert out.runs == ["run-l1", "run-l2"]
    assert config.invalid_reasons == {"environment_failure": 1}
    assert value(config.environment_failure_rate) == 0.5
    assert config.coordination is not None
    assert out.synthetic is True


def test_agent_time_is_the_longest_agent_and_leaves_grading_out(store: RunStore) -> None:
    """The same agents, once with an hour of grading and once ungraded, took the same time."""
    clocks = {"pay": 12.5, "ledger": 40.0}
    for run_id, graded in (("run-t1", False), ("run-t2", True)):
        _store_run(store, run_id, "exp-t", "baseline-b", env_failure=False, clocks=clocks)
        if graded:
            grade = json.loads((EXAMPLES / "grade-result.json").read_text())
            grade |= {"run_id": run_id, "duration_s": 3600.0}
            write_json_atomic(store.load(run_id).layout.grade, grade)
    out = compute_metrics(store, experiment_ids=["exp-t"], settings=SETTINGS, now=NOW)
    assert [
        r.summary.outcome for r in load_runs(store, experiment_ids=["exp-t"], labeler=None)
    ] == [
        "ungraded",
        "graded",
    ]
    assert out.per_run is not None
    assert [r.agent_wall_clock_s for r in out.per_run] == [40.0, 40.0]


def test_report_matches_a_conflict_whatever_the_path_spelling() -> None:
    from weave_eval.metrics import _norm

    assert _norm("./services/a//b.ts") == _norm("services/a/b.ts") == "services/a/b.ts"
    assert _norm("/services/a/b.ts") == "services/a/b.ts"
    assert _norm("services/x/../a/b.ts") == "services/a/b.ts"


# -- intervals for rates and small samples -------------------------------------------------------


def _ci(e: Estimate) -> tuple[float, float]:
    assert e.ci_low is not None and e.ci_high is not None
    return (e.ci_low, e.ci_high)


def _graded(run_id: str, config: str, seed: int, success: bool | None, **extra: Any) -> RunInput:
    spec = {
        "run_id": run_id,
        "configuration": config,
        "agents": ["solo"],
        "outcome": "graded",
        "success": success,
        "composite": 0.9 if success else 0.3,
        "reward": 0.9 if success else 0.3,
        "criteria": {"functional": 1.0},
        "hard_fails": [],
        "tokens": [100, 10, 20, 200],
        "cost_usd": 1.0,
        "tool_calls": 10,
        "wall_clock_s": 100.0,
        **extra,
    }
    return RunInput(summary(spec, "exp-w"), (seed,), (), (), False)


def _config(name: str, outcomes: Sequence[bool]) -> list[RunInput]:
    return [_graded(f"{name}-{i}", name, i + 1, ok) for i, ok in enumerate(outcomes)]


@pytest.mark.parametrize(
    ("outcomes", "rate", "low", "high"),
    [
        # Wilson score interval at 95%, z = 1.959964.
        ((False, False, False), 0.0, 0.0, 0.561497),
        ((True, True, True), 1.0, 0.438503, 1.0),
        ((True, True, False), 2 / 3, 0.207660, 0.938508),
    ],
    ids=["0of3", "3of3", "2of3"],
)
def test_success_rate_uses_a_wilson_interval(
    outcomes: tuple[bool, ...], rate: float, low: float, high: float
) -> None:
    est = compute(_config("baseline-a", outcomes), "exp-w").configurations["baseline-a"]
    sr = est.success_rate
    assert (sr.interval, sr.unreliable_interval, sr.n) == ("wilson", False, 3)
    assert value(sr) == pytest.approx(rate)
    assert _ci(sr) == pytest.approx((low, high), abs=1e-5)
    assert _ci(sr)[0] < _ci(sr)[1]  # never zero width, unlike the bootstrap's [1, 1] for 3 of 3


@pytest.mark.parametrize(
    ("a", "b", "low", "high"),
    [
        # Newcombe paired (method 10): with both samples constant, phi = 0 and each side is
        # one Wilson half-width.
        ((True, True, True), (True, True, True), -0.561497, 0.561497),
        ((False, False, False), (False, False, False), -0.561497, 0.561497),
        ((False, False, False), (True, True, True), 0.205923, 1.0),
        ((True, True, False), (True, True, True), -0.290508, 0.792340),
    ],
    ids=["3v3", "0v0", "0v3", "2v3"],
)
def test_success_difference_handles_all_success_and_all_failure(
    a: tuple[bool, ...], b: tuple[bool, ...], low: float, high: float
) -> None:
    runs = _config("baseline-a", a) + _config("baseline-b", b)
    diff = next(c for c in compute(runs, "exp-w").comparisons if c.metric == "success_rate")
    assert diff.paired_by_seed is True
    d = diff.difference
    assert (d.interval, d.unreliable_interval) == ("newcombe_paired", False)
    assert value(d) == pytest.approx(sum(b) / 3 - sum(a) / 3)
    assert _ci(d) == pytest.approx((low, high), abs=1e-5)
    lo, hi = _ci(d)
    assert lo < value(d) < hi or hi == 1.0


def test_unpaired_success_difference_uses_newcombe() -> None:
    runs = _config("baseline-a", (True, True, True)) + [
        _graded(f"b-{i}", "baseline-b", 10 + i, True) for i in range(3)
    ]
    diff = next(c for c in compute(runs, "exp-w").comparisons if c.metric == "success_rate")
    assert diff.paired_by_seed is False
    d = diff.difference
    assert d.interval == "newcombe" and value(d) == 0.0
    assert _ci(d) == pytest.approx((-0.561497, 0.561497), abs=1e-5)


def test_bootstrap_intervals_from_fewer_than_five_runs_are_unreliable() -> None:
    from weave_eval.metrics import MIN_BOOTSTRAP_RUNS

    assert MIN_BOOTSTRAP_RUNS == 5
    four = compute(_config("baseline-a", (True, False, True, False)), "exp-w")
    five = compute(_config("baseline-a", (True, False, True, False, True)), "exp-w")
    small, large = four.configurations["baseline-a"], five.configurations["baseline-a"]
    assert small.reward.interval == "bootstrap_percentile" and small.reward.unreliable_interval
    assert large.reward.interval == "bootstrap_percentile" and not large.reward.unreliable_interval
    assert small.success_rate.interval == "wilson" and not small.success_rate.unreliable_interval
    # A difference is judged by its smaller sample: 4 vs 6 unpaired runs is unreliable.
    runs = _config("baseline-a", (True, False, True, False)) + [
        _graded(f"b-{i}", "baseline-b", 20 + i, i % 2 == 0) for i in range(6)
    ]
    reward = next(c for c in compute(runs, "exp-w").comparisons if c.metric == "reward")
    assert reward.paired_by_seed is False and reward.difference.n == 10
    assert reward.difference.unreliable_interval


def test_cost_per_success_unavailable_while_a_valid_run_is_ungraded() -> None:
    ungraded = _graded("a-u", "baseline-a", 9, None, outcome="ungraded", reward=None)
    runs = [*_config("baseline-a", (True, True)), ungraded]
    cps = compute(runs, "exp-w").configurations["baseline-a"].cost_per_successful_run_usd
    assert cps.model_dump() == {
        "value": None,
        "total_cost_usd": 3.0,
        "successful_runs": 2,
        "unavailable_reason": "unavailable: 1 valid runs not graded yet",
    }
