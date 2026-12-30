"""Per-configuration metrics with bootstrap confidence intervals (``experiment-metrics`` schema).

A pure core, :func:`metrics_from_runs`, works on :class:`RunInput` values; :func:`load_runs` builds
those from a run store, and :func:`compute_metrics` does both and validates the result.

Rules (docs/EVALUATION.md §9, §11; experiments/payments-v1-pilot-01/plan.md):

- Success rate and reward use valid runs only. Valid runs still ``ungraded`` are left out and
  counted in ``runs_ungraded``. A failed combination counts as failure with reward 0.
- Diagnostic grades never enter any number.
- The four token types are kept apart. Nothing here adds them together.
- A value a run does not have is left out and counted in ``missing``; it is never estimated.
- Spend (``cost_total_usd``) includes invalid runs.

Bootstrap: each interval uses a fresh ``random.Random(settings.seed)`` (see
:mod:`weave_eval.stats`), so the output is the same for the same runs and seed.

Keys of ``invalid_reasons``: ``environment_failure`` when any agent ended with
``environment_failure``; ``never_finished`` when the run was never finalized; otherwise the run
manifest's outcome as it opens ``summary.invalid_reason`` (e.g. ``aborted``).
"""

from __future__ import annotations

import itertools
import json
import posixpath
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from weave_contracts.models import (
    BootstrapSettings,
    Comparison,
    ConfigurationMetrics,
    ConflictReport,
    CoordinationMetrics,
    CostPerSuccess,
    Estimate,
    ExperimentMetrics,
    RunLabels,
    RunRow,
    RunSummary,
    TokenEstimates,
    TokenRatio,
    TrueConflict,
)
from weave_contracts.schemas import validate
from weave_core.layout import LABELS_DIR
from weave_core.runstore import RunStore
from weave_eval import stats
from weave_eval.summary import summarize

__all__ = [
    "DEFAULT_REFERENCE",
    "MIN_BOOTSTRAP_RUNS",
    "TOKEN_TYPES",
    "RunInput",
    "compute_metrics",
    "load_runs",
    "metrics_from_runs",
]

TOKEN_TYPES: Final = ("input", "output", "cache_write", "cache_read")
DEFAULT_REFERENCE: Final = "baseline-a"
COMPARED: Final = ("success_rate", "reward", "cost_per_run_usd")
NEVER_FINISHED_PREFIX: Final = "the run never finished"
MIN_BOOTSTRAP_RUNS: Final = 5
"""A bootstrap interval from fewer runs than this (in the smaller sample) is marked unreliable."""


@dataclass(frozen=True)
class RunInput:
    """Everything metrics need from one stored run."""

    summary: RunSummary
    seeds: tuple[int, ...]
    reports: tuple[ConflictReport, ...]
    labels: tuple[RunLabels, ...]
    """Primary labeler first, then the others sorted by labeler."""
    env_failure: bool


# -- estimates ----------------------------------------------------------------------------------


class _Boot:
    def __init__(self, settings: BootstrapSettings) -> None:
        self.kw: dict[str, Any] = {
            "resamples": settings.resamples,
            "seed": settings.seed,
            "confidence": settings.confidence,
        }

    def estimate(
        self, values: Sequence[float], *, missing: int = 0, empty: str = "no valid runs"
    ) -> Estimate:
        """Mean with its CI. ``empty`` explains a null value when there are no runs at all."""
        if not values:
            reason = f"unavailable for all {missing} runs" if missing else empty
            return _null(reason, missing=missing)
        ci = stats.mean_ci(values, **self.kw)
        return _est(stats.mean(values), ci, n=len(values), missing=missing)

    def rate(self, outcomes: Sequence[bool], *, empty: str) -> Estimate:
        """Proportion with its Wilson score interval: never [1, 1] for all successes."""
        if not outcomes:
            return _null(empty)
        k, n = sum(outcomes), len(outcomes)
        ci = stats.wilson_interval(k, n, self.kw["confidence"])
        return _est(k / n, ci, n=n, interval="wilson")

    def over(self, values: Sequence[float | None]) -> Estimate:
        """Mean of the known values; unknown ones are counted as missing."""
        known, missing = _split(values)
        return self.estimate(known, missing=missing)


def _est(
    value: float | None,
    ci: tuple[float, float] | None,
    *,
    n: int,
    missing: int = 0,
    reason: str | None = None,
    interval: IntervalMethod = "bootstrap_percentile",
    units: int | None = None,
) -> Estimate:
    """``units`` is how many runs the bootstrap resampled, in the smaller sample when there are
    two; it defaults to ``n``. Score intervals (wilson, newcombe) are kept for any ``n``."""
    bootstrap = interval == "bootstrap_percentile"
    keep = ci is not None and value is not None and (n >= 2 or not bootstrap)
    lo, hi = ci if (keep and ci is not None) else (None, None)
    resampled = n if units is None else units
    return Estimate(
        value=value,
        ci_low=lo,
        ci_high=hi,
        n=n,
        missing=missing,
        unavailable_reason=reason,
        interval=interval if keep else None,
        unreliable_interval=keep and bootstrap and resampled < MIN_BOOTSTRAP_RUNS,
    )


IntervalMethod = Literal["bootstrap_percentile", "wilson", "newcombe", "newcombe_paired"]


def _null(reason: str, *, n: int = 0, missing: int = 0) -> Estimate:
    return _est(None, None, n=n, missing=missing, reason=reason)


def _split(values: Sequence[float | None]) -> tuple[list[float], int]:
    known = [float(v) for v in values if v is not None]
    return known, len(values) - len(known)


# -- per-run values -----------------------------------------------------------------------------


def _scored(run: RunInput) -> bool:
    s = run.summary
    return s.valid and s.outcome in ("graded", "combination_failed")


def _success(run: RunInput) -> float:
    return 1.0 if run.summary.success else 0.0


def _reward(run: RunInput) -> float | None:
    s = run.summary
    return 0.0 if s.outcome == "combination_failed" else s.reward


def _cost(run: RunInput) -> float | None:
    return run.summary.totals.cost_usd


def _tokens(run: RunInput, kind: str) -> int | None:
    value: int | None = getattr(run.summary.totals.tokens, kind)
    return value


def _invalid_key(run: RunInput) -> str:
    reason = run.summary.invalid_reason or ""
    if run.env_failure:
        return "environment_failure"
    if reason.startswith(NEVER_FINISHED_PREFIX):
        return "never_finished"
    return reason.split(" (", 1)[0] or "unknown"


def _lost_database(run: RunInput) -> bool:
    return any(
        a.service_check is not None and a.service_check.status == "lost" for a in run.summary.agents
    )


# -- one configuration --------------------------------------------------------------------------


def _cost_per_success(valid: Sequence[RunInput]) -> CostPerSuccess:
    """Total cost of all valid runs / successful runs.

    Unavailable while any valid run is ungraded: its success is unknown, so the denominator is
    too. Then no successful run takes precedence over unknown cost: the ratio is undefined
    either way."""
    successes = sum(r.summary.success is True for r in valid)
    ungraded = sum(r.summary.outcome == "ungraded" for r in valid)
    costs, unknown = _split([_cost(r) for r in valid])
    total = sum(costs) if not unknown else None
    if ungraded:
        reason: str | None = f"unavailable: {ungraded} valid runs not graded yet"
    elif successes == 0:
        reason = "undefined: no successful run"
    elif unknown:
        reason = f"cost unavailable for {unknown} valid runs"
    else:
        reason = None
    value = total / successes if (reason is None and total is not None) else None
    return CostPerSuccess(
        value=value, total_cost_usd=total, successful_runs=successes, unavailable_reason=reason
    )


def _configuration(config: str, runs: Sequence[RunInput], boot: _Boot) -> ConfigurationMetrics:
    valid = [r for r in runs if r.summary.valid]
    scored = [r for r in valid if _scored(r)]
    graded = [r for r in valid if r.summary.outcome == "graded"]

    rewards, reward_missing = _split([_reward(r) for r in scored])
    criteria_ids = sorted({c for r in graded for c in (r.summary.criteria or {})})
    criteria = {
        cid: boot.over([(r.summary.criteria or {}).get(cid) for r in graded])
        for cid in criteria_ids
    }
    costs_all = [_cost(r) for r in runs]

    return ConfigurationMetrics(
        configuration=config,
        runs_total=len(runs),
        runs_valid=len(valid),
        runs_invalid=len(runs) - len(valid),
        runs_ungraded=sum(r.summary.outcome == "ungraded" for r in valid),
        invalid_reasons=dict(
            sorted(Counter(_invalid_key(r) for r in runs if not r.summary.valid).items())
        ),
        environment_failure_rate=boot.rate([r.env_failure for r in runs], empty="no runs"),
        success_rate=boot.rate(
            [r.summary.success is True for r in scored], empty="no valid graded runs"
        ),
        reward=boot.estimate(rewards, missing=reward_missing, empty="no valid graded runs"),
        reward_sd=stats.sample_sd(rewards),
        criteria=criteria,
        hard_fail_runs=sum(bool(r.summary.hard_fails) for r in graded),
        combination_failed_runs=sum(r.summary.outcome == "combination_failed" for r in valid),
        out_of_area_runs=sum(bool(r.summary.out_of_area_edits) for r in valid),
        lost_database_runs=sum(_lost_database(r) for r in valid),
        tokens=TokenEstimates(
            **{k: boot.over([_tokens(r, k) for r in valid]) for k in TOKEN_TYPES}
        ),
        cost_per_run_usd=boot.over([_cost(r) for r in valid]),
        cost_total_usd=None if None in costs_all else sum(c for c in costs_all if c is not None),
        cost_per_successful_run_usd=_cost_per_success(valid),
        capped_runs=sum(r.summary.capped for r in valid),
        tool_calls=boot.over([r.summary.totals.tool_calls for r in valid]),
        wall_clock_s=boot.over([r.summary.totals.wall_clock_s for r in valid]),
        coordination=_coordination(runs, boot),
    )


def _run_row(run: RunInput) -> RunRow:
    """What one run used. Agent time is the longest agent session, so grading is never in it."""
    s = run.summary
    t = s.totals
    return RunRow(
        run_id=s.run_id,
        configuration=s.configuration,
        valid=s.valid,
        success=s.success,
        capped=s.capped,
        cost_usd=t.cost_usd,
        input_tokens=t.tokens.input,
        output_tokens=t.tokens.output,
        cache_write_tokens=t.tokens.cache_write,
        cache_read_tokens=t.tokens.cache_read,
        agent_wall_clock_s=t.wall_clock_s,
    )


# -- coordination -------------------------------------------------------------------------------


def _report_agents(report: ConflictReport) -> set[str]:
    return {r.agent_id for r in report.revisions} | {e.agent_id for e in report.evidence}


def _norm(path: str) -> str:
    """One spelling per repository path: './a//b' and 'a/b' are the same file."""
    return posixpath.normpath(path.replace("\\", "/")).lstrip("/")


def _matches(report: ConflictReport, conflict: TrueConflict) -> bool:
    """The report involves at least two of the conflict's agents and shares a file with it."""
    agents = {c.agent_id for c in conflict.changes}
    paths = {_norm(c.path) for c in conflict.changes}
    files = {_norm(e.file) for e in report.evidence}
    return len(_report_agents(report) & agents) >= 2 and bool(files & paths)


@dataclass(frozen=True)
class _Detection:
    reports: int
    matched_reports: int
    conflicts: int
    matched_conflicts: int
    latencies: tuple[float, ...]
    latency_missing: int


def _detection(run: RunInput, conflicts: Sequence[TrueConflict]) -> _Detection:
    matched_reports = sum(any(_matches(r, c) for c in conflicts) for r in run.reports)
    matched = 0
    latencies: list[float] = []
    missing = 0
    for conflict in conflicts:
        hits = [r.created_at for r in run.reports if _matches(r, conflict)]
        if not hits:
            continue
        matched += 1
        if conflict.both_sides_visible_at is None:
            missing += 1
        else:
            latencies.append((min(hits) - conflict.both_sides_visible_at).total_seconds())
    return _Detection(
        len(run.reports), matched_reports, len(conflicts), matched, tuple(latencies), missing
    )


def _pooled(
    num: Callable[[_Detection], int], den: Callable[[_Detection], int]
) -> Callable[[Sequence[_Detection]], float | None]:
    def ratio(sample: Sequence[_Detection]) -> float | None:
        d = sum(den(x) for x in sample)
        return sum(num(x) for x in sample) / d if d else None

    return ratio


def _mean_latency(sample: Sequence[_Detection]) -> float | None:
    values = [v for d in sample for v in d.latencies]
    return stats.mean(values) if values else None


def _pair_units(run: RunInput) -> list[tuple[str, str]]:
    agents = sorted({a.agent_id for a in run.summary.agents})
    return list(itertools.combinations(agents, 2))


def _says_conflict(labels: RunLabels, pair: tuple[str, str]) -> bool:
    return any(
        set(pair) <= {c.agent_id for c in conflict.changes}
        for conflict in labels.true_conflicts or []
    )


def _kappa_of(runs: Sequence[RunInput]) -> float | None:
    first: list[bool] = []
    second: list[bool] = []
    for run in runs:
        for pair in _pair_units(run):
            first.append(_says_conflict(run.labels[0], pair))
            second.append(_says_conflict(run.labels[1], pair))
    return stats.cohen_kappa(first, second)


def _kappa(valid: Sequence[RunInput], boot: _Boot) -> Estimate:
    """Primary vs second labeler, one unit per (run, unordered agent pair).

    CI by resampling runs."""
    double = [
        r
        for r in valid
        if len(r.labels) >= 2 and all(lb.true_conflicts is not None for lb in r.labels[:2])
    ]
    units = sum(len(_pair_units(r)) for r in double)
    if not double:
        return _null("no double-labeled runs")
    value = _kappa_of(double)
    if value is None:
        return _null("undefined: every unit got the same label from both labelers", n=units)
    ci = stats.bootstrap_ci(double, _kappa_of, **boot.kw) if len(double) >= 2 else None
    return _est(value, ci, n=units, units=len(double))


def _ground_truth(run: RunInput) -> list[TrueConflict] | None:
    """The primary labeler's true conflicts, if they count as ground truth."""
    if not run.summary.valid or not run.labels:
        return None
    primary = run.labels[0]
    if primary.true_conflicts is None or primary.detector_output_seen:
        return None
    return list(primary.true_conflicts)


def _coordination(runs: Sequence[RunInput], boot: _Boot) -> CoordinationMetrics | None:
    """Detection quality of the coordination engine.

    ``overhead`` is always null: coordination-engine usage is not recorded in run directories
    until Stage 8, and an absent value is never estimated. ``reports`` counts reports in labeled
    runs, the population precision is computed over.
    """
    has_reports = any(r.reports for r in runs)
    has_labels = any(lb.true_conflicts is not None for r in runs for lb in r.labels)
    if not has_reports and not has_labels:
        return None
    detections = [_detection(r, truth) for r in runs if (truth := _ground_truth(r)) is not None]
    n = len(detections)
    precision_of = _pooled(lambda d: d.matched_reports, lambda d: d.reports)
    recall_of = _pooled(lambda d: d.matched_conflicts, lambda d: d.conflicts)

    def ratio(stat: Callable[[Sequence[_Detection]], float | None], empty: str) -> Estimate:
        value = stat(detections)
        if value is None:
            return _null(empty, n=n)
        return _est(value, stats.bootstrap_ci(detections, stat, **boot.kw), n=n, units=n)

    latencies = [v for d in detections for v in d.latencies]
    latency_missing = sum(d.latency_missing for d in detections)
    if latencies:
        latency = _est(
            stats.mean(latencies),
            stats.bootstrap_ci(detections, _mean_latency, **boot.kw),
            n=len(latencies),
            missing=latency_missing,
            units=sum(bool(d.latencies) for d in detections),
        )
    else:
        latency = _null("no matched true conflict with a known time", missing=latency_missing)

    return CoordinationMetrics(
        runs_labeled=n,
        reports=sum(d.reports for d in detections),
        true_conflicts=sum(d.conflicts for d in detections),
        precision=ratio(precision_of, "no reports in labeled runs"),
        recall=ratio(recall_of, "no true conflicts in labeled runs"),
        detection_latency_s=latency,
        overhead=None,
        kappa=_kappa([r for r in runs if r.summary.valid], boot),
    )


# -- across configurations ----------------------------------------------------------------------


def _token_ratio(
    num_runs: Sequence[RunInput], den_runs: Sequence[RunInput], kind: str, boot: _Boot
) -> Estimate:
    """n and missing describe the numerator configuration's valid runs."""
    num, num_missing = _split([_tokens(r, kind) for r in num_runs if r.summary.valid])
    den, _ = _split([_tokens(r, kind) for r in den_runs if r.summary.valid])
    if not num:
        return _null("numerator tokens unavailable", missing=num_missing)
    if not den:
        return _null("reference tokens unavailable", n=len(num), missing=num_missing)
    den_mean = stats.mean(den)
    if den_mean == 0:
        return _null("undefined: reference mean is 0", n=len(num), missing=num_missing)
    ci = stats.ratio_of_means_ci(num, den, **boot.kw)
    return _est(
        stats.mean(num) / den_mean,
        ci,
        n=len(num),
        missing=num_missing,
        units=min(len(num), len(den)),
    )


def _metric_sample(runs: Sequence[RunInput], metric: str) -> tuple[list[tuple[Any, float]], int]:
    """(seed tuple, value) per run in the metric's scope, and how many had no value."""
    if metric == "cost_per_run_usd":
        pool = [(r, _cost(r)) for r in runs if r.summary.valid]
    elif metric == "success_rate":
        pool = [(r, _success(r)) for r in runs if _scored(r)]
    else:
        pool = [(r, _reward(r)) for r in runs if _scored(r)]
    known = [(r.seeds, float(v)) for r, v in pool if v is not None]
    return known, len(pool) - len(known)


def _pairable(a: Sequence[tuple[Any, float]], b: Sequence[tuple[Any, float]]) -> bool:
    seeds_a = [s for s, _ in a]
    seeds_b = [s for s, _ in b]
    return (
        bool(seeds_a)
        and all(seeds_a)
        and len(set(seeds_a)) == len(seeds_a)
        and len(set(seeds_b)) == len(seeds_b)
        and set(seeds_a) == set(seeds_b)
    )


def _comparison(
    metric: str, a: str, b: str, by_config: dict[str, list[RunInput]], boot: _Boot
) -> Comparison:
    """Difference b - a. Paired by seed tuple when, within this metric's scope, every seed tuple
    occurs once in each configuration and both have the same set; otherwise unpaired."""
    sa, miss_a = _metric_sample(by_config[a], metric)
    sb, miss_b = _metric_sample(by_config[b], metric)
    missing = miss_a + miss_b
    paired = _pairable(sa, sb)
    confidence = boot.kw["confidence"]
    if not sa or not sb:
        diff = _null("no runs to compare", n=len(sa) + len(sb), missing=missing)
    elif metric == "success_rate" and paired:
        oa = [v == 1.0 for _, v in sorted(sa)]
        ob = [v == 1.0 for _, v in sorted(sb)]
        diff = _est(
            (sum(ob) - sum(oa)) / len(oa),
            stats.newcombe_paired(oa, ob, confidence),
            n=len(oa),
            missing=missing,
            interval="newcombe_paired",
        )
    elif metric == "success_rate":
        ka, kb = sum(v == 1.0 for _, v in sa), sum(v == 1.0 for _, v in sb)
        diff = _est(
            kb / len(sb) - ka / len(sa),
            stats.newcombe_unpaired(ka, len(sa), kb, len(sb), confidence),
            n=len(sa) + len(sb),
            missing=missing,
            interval="newcombe",
        )
    elif paired:
        va = [v for _, v in sorted(sa)]
        vb = [v for _, v in sorted(sb)]
        diffs = [y - x for x, y in zip(va, vb, strict=True)]
        diff = _est(
            stats.mean(diffs),
            stats.paired_difference_ci(va, vb, **boot.kw),
            n=len(diffs),
            missing=missing,
        )
    else:
        va = [v for _, v in sa]
        vb = [v for _, v in sb]
        diff = _est(
            stats.mean(vb) - stats.mean(va),
            stats.unpaired_difference_ci(va, vb, **boot.kw),
            n=len(va) + len(vb),
            missing=missing,
            units=min(len(va), len(vb)),
        )
    return Comparison(metric=metric, a=a, b=b, difference=diff, paired_by_seed=paired)


def metrics_from_runs(
    runs: Sequence[RunInput],
    *,
    experiment_ids: Sequence[str],
    settings: BootstrapSettings,
    reference: str | None,
    now: datetime,
) -> ExperimentMetrics:
    """Metrics for the runs of ``experiment_ids``. ``reference`` is the denominator of token
    ratios; None means ``baseline-a`` if present, else no ratios."""
    if not experiment_ids:
        raise ValueError("experiment_ids must not be empty")
    wanted = set(experiment_ids)
    included = sorted(
        (r for r in runs if r.summary.experiment_id in wanted), key=lambda r: r.summary.run_id
    )
    ids = [r.summary.run_id for r in included]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate run ids")
    by_config: dict[str, list[RunInput]] = {}
    for run in included:
        by_config.setdefault(run.summary.configuration, []).append(run)
    by_config = dict(sorted(by_config.items()))
    boot = _Boot(settings)

    if reference is None:
        reference = DEFAULT_REFERENCE if DEFAULT_REFERENCE in by_config else None
    elif reference not in by_config:
        raise ValueError(f"reference configuration {reference!r} has no runs")
    ratios = [
        TokenRatio(
            numerator=config,
            denominator=reference,
            **{k: _token_ratio(cruns, by_config[reference], k, boot) for k in TOKEN_TYPES},
        )
        for config, cruns in by_config.items()
        if reference is not None and config != reference
    ]
    comparisons = [
        _comparison(metric, a, b, by_config, boot)
        for a, b in itertools.combinations(by_config, 2)
        for metric in COMPARED
    ]
    return ExperimentMetrics(
        schema_version="1",
        experiment_ids=list(experiment_ids),
        generated_at=now,
        synthetic=any(r.summary.synthetic is True for r in included),
        runs=ids,
        per_run=[_run_row(r) for r in included],
        bootstrap=settings,
        configurations={c: _configuration(c, cr, boot) for c, cr in by_config.items()},
        token_ratios=ratios,
        comparisons=comparisons,
    )


# -- loading ------------------------------------------------------------------------------------


def _read(path: Any, schema: str) -> Any:
    data = json.loads(path.read_text("utf-8"))
    validate(schema, data)
    return data


def _labels(store: RunStore, run_id: str, labeler: str | None) -> tuple[RunLabels, ...]:
    """Primary first, then the rest by name. With ``labeler`` given and no file from it, the run
    has no primary label and is treated as unlabeled: another labeler never stands in."""
    folder = store.runs_dir / LABELS_DIR / run_id
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    labels = sorted(
        (RunLabels.model_validate(_read(p, "run-labels")) for p in files),
        key=lambda lb: lb.labeler,
    )
    if labeler is None:
        return tuple(labels)
    primary = [lb for lb in labels if lb.labeler == labeler]
    if not primary:
        return ()
    return (primary[0], *(lb for lb in labels if lb.labeler != labeler))


def load_runs(
    store: RunStore, *, experiment_ids: Sequence[str], labeler: str | None
) -> list[RunInput]:
    """Read every run of ``experiment_ids`` from ``store``, sorted by run id. ``labeler`` names the
    primary labeler; None takes the first by name."""
    wanted = set(experiment_ids)
    inputs = []
    for run_id in store.list_runs():
        stored = store.load(run_id)
        if stored.manifest.experiment_id not in wanted:
            continue
        folder = stored.layout.conflict_reports
        report_files = sorted(folder.glob("*.json")) if folder.is_dir() else []
        reports = tuple(
            ConflictReport.model_validate(_read(p, "conflict-report")) for p in report_files
        )
        inputs.append(
            RunInput(
                summary=summarize(stored),
                seeds=tuple(stored.manifest.seeds),
                reports=reports,
                labels=_labels(store, run_id, labeler),
                env_failure=any(
                    a.termination_reason == "environment_failure" for a in stored.manifest.agents
                ),
            )
        )
    return inputs


def compute_metrics(
    store: RunStore,
    *,
    experiment_ids: Sequence[str],
    settings: BootstrapSettings,
    reference: str | None = None,
    labeler: str | None = None,
    now: datetime | None = None,
) -> ExperimentMetrics:
    runs = load_runs(store, experiment_ids=experiment_ids, labeler=labeler)
    metrics = metrics_from_runs(
        runs,
        experiment_ids=experiment_ids,
        settings=settings,
        reference=reference,
        now=now or datetime.now(UTC),
    )
    validate("experiment-metrics", metrics.model_dump(mode="json"))
    return metrics
