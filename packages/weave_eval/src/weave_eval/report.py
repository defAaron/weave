"""Render an ``experiment-metrics`` object (plus optional failure labels) as Markdown or HTML.

The report reads only its inputs. It recomputes no statistic and prints no number that is not in
the metrics object, apart from counts it states as counts (runs read, label files, labels per
category). Numbers are only rounded, by the rules in :data:`ROUNDING_NOTE`.

Both renderers walk the same list of blocks, so the Markdown and HTML reports say the same thing.
The HTML is one self-contained file: inline CSS, no JavaScript, no external requests, every piece
of text escaped. The Markdown escapes ``<``, ``>`` and ``&`` too, so text from the inputs (an
unavailable reason, label evidence) cannot inject markup into a renderer.

Rules from experiments/payments-v1-pilot-01/plan.md ("Token and cost comparison"): cost is the
main comparison and comes before tokens; capped runs sit in the same row as every cost figure;
the four token types stay in separate columns and are never added up; a missing value is shown as
unavailable with its recorded reason, never estimated.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from weave_contracts.models import (
    ConfigurationMetrics,
    CoordinationOverhead,
    CostPerSuccess,
    Estimate,
    ExperimentMetrics,
    RunLabels,
    TokenEstimates,
)

__all__ = [
    "AGENT_TIME_NOTE",
    "INTERVAL_NOTE",
    "OVERHEAD_NOT_RECORDED",
    "ROUNDING_NOTE",
    "SYNTHETIC_BANNER",
    "UNRELIABLE_FLAG",
    "FailureLabelRow",
    "failure_label_table",
    "render_html",
    "render_markdown",
]

SYNTHETIC_BANNER: Final = "SYNTHETIC: scripted runs. A pipeline test, not a result."
OVERHEAD_NOT_RECORDED: Final = "not recorded (Stage 8)"
UNRELIABLE_FLAG: Final = "interval unreliable: under five runs"
ROUNDING_NOTE: Final = (
    "Every number comes from the metrics file and is only rounded: rates as percentages and rate "
    "differences as percentage points (pp) to one decimal, rewards, scores and kappa to three "
    "decimals, token ratios to three decimals, USD to four decimals, tokens to whole numbers with "
    "thousands separators, seconds and tool calls to one decimal. An estimate reads "
    "value [CI low, CI high] (n=runs, missing=runs without the value); no brackets means no "
    "interval. Counts of runs read and of labels are counted from the inputs."
)
INTERVAL_NOTE: Final = (
    "Intervals: success and environment-failure rates use the Wilson score interval, and "
    "differences in success rate use Newcombe's score interval (paired by seed where marked), so "
    "a sample of all successes or all failures still gets an interval of nonzero width. Every "
    f"other interval is a percentile bootstrap. {UNRELIABLE_FLAG}: a bootstrap interval from "
    "fewer than five runs (in the smaller sample, for a difference or ratio), too few for the "
    "bootstrap to be trusted."
)
CAPPED_CAUTION: Final = (
    "Caution: capped runs stopped on their budget, so their cost understates what finishing "
    "would have cost. Do not treat their cost as the cost of the task."
)
AGENT_TIME_NOTE: Final = (
    "Agent time is the wall clock of a run's longest agent session. Combining and grading the "
    "work are left out."
)
TOKEN_TYPES: Final = (
    ("input", "Input"),
    ("output", "Output"),
    ("cache_write", "Cache write"),
    ("cache_read", "Cache read"),
)
CATEGORIES: Final = (  # run-labels schema order
    "incorrect_task_interpretation",
    "incomplete_implementation",
    "context_management_failure",
    "tool_usage_failure",
    "architectural_inconsistency",
    "integration_failure",
    "coordination_failure",
    "regression",
    "insufficient_verification",
    "environment_failure",
    "grader_failure",
    "resource_exhaustion",
)
DASH: Final = "—"

Fmt = Callable[[float], str]


# -- number formats -------------------------------------------------------------------------------


def _clean(text: str) -> str:
    """Drop the sign of a negative zero such as ``-0.0``."""
    return text[1:] if text.startswith("-") and not any(c in "123456789" for c in text) else text


def pct(v: float) -> str:
    return _clean(f"{v * 100:.1f}%")


def pp(v: float) -> str:
    return _clean(f"{v * 100:.1f} pp")


def dec3(v: float) -> str:
    return _clean(f"{v:.3f}")


def usd(v: float) -> str:
    return _clean(f"{v:.4f}")


def tokens(v: float) -> str:
    return _clean(f"{v:,.0f}")


def dec1(v: float) -> str:
    return _clean(f"{v:.1f}")


def estimate(e: Estimate, fmt: Fmt) -> str:
    """``value [ci_low, ci_high] (n=…, missing=…)``, or ``unavailable: <reason>`` verbatim."""
    counts = f"n={e.n}" + (f", missing={e.missing}" if e.missing > 0 else "")
    if e.unreliable_interval:
        counts += f"; {UNRELIABLE_FLAG}"
    if e.value is None:
        reason = e.unavailable_reason or "no reason recorded"
        return f"unavailable: {reason} ({counts})"
    ci = ""
    if e.ci_low is not None and e.ci_high is not None:
        ci = f" [{fmt(e.ci_low)}, {fmt(e.ci_high)}]"
    return f"{fmt(e.value)}{ci} ({counts})"


def _opt(v: float | None, fmt: Fmt, missing: str) -> str:
    return missing if v is None else fmt(v)


# -- document blocks ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Banner:
    text: str


@dataclass(frozen=True)
class Heading:
    level: int
    text: str


@dataclass(frozen=True)
class Para:
    text: str


@dataclass(frozen=True)
class Bullets:
    items: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


Block = Banner | Heading | Para | Bullets | Table


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> Table:
    return Table(tuple(headers), tuple(tuple(r) for r in rows))


# -- failure labels -------------------------------------------------------------------------------


@dataclass(frozen=True)
class FailureLabelRow:
    """Label counts for one category. Confirmed and plausible are never merged."""

    category: str
    primary_confirmed: int
    primary_plausible: int
    contributing_confirmed: int
    contributing_plausible: int
    origin_human: int
    origin_llm_proposed_human_confirmed: int


def failure_label_table(labels: Sequence[RunLabels]) -> list[FailureLabelRow]:
    """One row per category that has at least one label, in the schema's category order.

    Every failure label in every label file given is counted once; labels of different labelers
    for the same run are not merged or deduplicated."""
    count: Counter[tuple[str, str]] = Counter()
    for run_labels in labels:
        for lb in run_labels.failure_labels:
            count[lb.category, f"{lb.role}_{lb.status}"] += 1
            count[lb.category, f"origin_{lb.origin}"] += 1
    seen = {cat for cat, _ in count}
    order = [c for c in CATEGORIES if c in seen] + sorted(seen - set(CATEGORIES))
    return [
        FailureLabelRow(
            category=cat,
            primary_confirmed=count[cat, "primary_confirmed"],
            primary_plausible=count[cat, "primary_plausible"],
            contributing_confirmed=count[cat, "contributing_confirmed"],
            contributing_plausible=count[cat, "contributing_plausible"],
            origin_human=count[cat, "origin_human"],
            origin_llm_proposed_human_confirmed=count[cat, "origin_llm_proposed_human_confirmed"],
        )
        for cat in order
    ]


# -- sections -------------------------------------------------------------------------------------


def _header(m: ExperimentMetrics, title: str | None) -> list[Block]:
    blocks: list[Block] = []
    if m.synthetic:
        blocks.append(Banner(SYNTHETIC_BANNER))
    b = m.bootstrap
    blocks += [
        Heading(1, title or f"Experiment report: {', '.join(m.experiment_ids)}"),
        Bullets(
            (
                f"Experiments: {', '.join(m.experiment_ids)}",
                f"Generated at: {m.generated_at.isoformat()}",
                f"Runs read ({len(m.runs)}): {', '.join(m.runs) if m.runs else 'none'}",
                f"Bootstrap: {b.resamples} resamples, seed {b.seed}, "
                f"confidence {b.confidence}, {b.method} method",
            )
        ),
        Para(ROUNDING_NOTE),
        Para(INTERVAL_NOTE),
    ]
    return blocks


def _runs(configs: Sequence[ConfigurationMetrics]) -> list[Block]:
    rows = [
        (
            c.configuration,
            str(c.runs_total),
            str(c.runs_valid),
            str(c.runs_invalid),
            str(c.runs_ungraded),
            estimate(c.environment_failure_rate, pct),
            str(c.combination_failed_runs),
            str(c.out_of_area_runs),
            str(c.lost_database_runs),
        )
        for c in configs
    ]
    reasons = [
        f"{c.configuration}: "
        + (
            ", ".join(f"{k}: {v}" for k, v in sorted(c.invalid_reasons.items()))
            if c.invalid_reasons
            else "none"
        )
        for c in configs
    ]
    return [
        Heading(2, "Runs"),
        _table(
            (
                "Configuration",
                "Total",
                "Valid",
                "Invalid",
                "Ungraded",
                "Environment failure rate",
                "Combination failed",
                "Out of area",
                "Lost database",
            ),
            rows,
        ),
        Para("Invalid reasons (runs):"),
        Bullets(tuple(reasons)),
        Para(
            "Out-of-area runs are valid runs with edits outside an agent's area. Their diagnostic "
            "grades are excluded from every number in this report."
        ),
    ]


def _success(configs: Sequence[ConfigurationMetrics]) -> list[Block]:
    rows = [
        (
            c.configuration,
            estimate(c.success_rate, pct),
            estimate(c.reward, dec3),
            _opt(c.reward_sd, dec3, "unavailable"),
            str(c.hard_fail_runs),
        )
        for c in configs
    ]
    blocks: list[Block] = [
        Heading(2, "Task success"),
        _table(
            ("Configuration", "Success rate", "Mean reward", "Reward sd", "Hard-fail runs"), rows
        ),
        Para("Mean score per criterion over graded valid runs:"),
    ]
    names = sorted({k for c in configs for k in c.criteria})
    if names:
        blocks.append(
            _table(
                ("Configuration", *names),
                [
                    (
                        c.configuration,
                        *(
                            estimate(c.criteria[k], dec3) if k in c.criteria else DASH
                            for k in names
                        ),
                    )
                    for c in configs
                ],
            )
        )
    else:
        blocks.append(Para("No criterion scores recorded."))
    return blocks


_COMPARED: Final[dict[str, tuple[str, Fmt]]] = {
    "success_rate": ("Success rate", pp),
    "reward": ("Mean reward", dec3),
    "cost_per_run_usd": ("Cost per run (USD)", usd),
}


def _comparisons(m: ExperimentMetrics) -> list[Block]:
    blocks: list[Block] = [Heading(2, "Comparisons")]
    if not m.comparisons:
        return [*blocks, Para("No comparisons: fewer than two configurations.")]
    cfg = m.configurations
    rows = []
    for c in sorted(m.comparisons, key=lambda c: (c.a, c.b, list(_COMPARED).index(c.metric))):
        name, fmt = _COMPARED[c.metric]
        capped = DASH
        if c.metric == "cost_per_run_usd":
            capped = " / ".join(
                str(cfg[x].capped_runs) if x in cfg else "unavailable" for x in (c.a, c.b)
            )
        rows.append(
            (
                c.a,
                c.b,
                name,
                estimate(c.difference, fmt),
                "yes" if c.paired_by_seed else "no",
                capped,
            )
        )
    blocks += [
        _table(
            ("A", "B", "Metric", "Difference (B - A)", "Paired by seed", "Capped runs (A / B)"),
            rows,
        ),
        Para(
            "n counts pairs when paired by seed, otherwise the runs of both configurations. "
            "Success-rate differences are in percentage points."
        ),
    ]
    return blocks


def _cost_per_success(c: CostPerSuccess) -> str:
    if c.value is None:
        return f"unavailable: {c.unavailable_reason or 'no reason recorded'}"
    return usd(c.value)


def _token_cells(t: TokenEstimates) -> tuple[str, ...]:
    return tuple(estimate(getattr(t, key), tokens) for key, _ in TOKEN_TYPES)


def _cost(m: ExperimentMetrics, configs: Sequence[ConfigurationMetrics]) -> list[Block]:
    cost_rows = [
        (
            c.configuration,
            str(c.capped_runs),
            estimate(c.cost_per_run_usd, usd),
            estimate(c.wall_clock_s, dec1),
            _opt(c.cost_total_usd, usd, "unavailable: a run's cost is missing"),
            _cost_per_success(c.cost_per_successful_run_usd),
            _opt(c.cost_per_successful_run_usd.total_cost_usd, usd, "unavailable"),
            str(c.cost_per_successful_run_usd.successful_runs),
        )
        for c in configs
    ]
    blocks: list[Block] = [
        Heading(2, "Cost and tokens"),
        Para(
            "Cost is the main comparison; tokens explain it. Cost is the CLI's reported list "
            "price, not an invoice."
        ),
        _table(
            (
                "Configuration",
                "Capped runs",
                "Cost per run (USD)",
                "Agent time per run (s)",
                "Total cost, all runs (USD)",
                "Cost per successful run (USD)",
                "Cost of valid runs (USD)",
                "Successful runs",
            ),
            cost_rows,
        ),
        Para(
            "Total cost includes invalid runs. Cost per successful run is the cost of all valid "
            "runs, failures included, divided by successful runs."
        ),
        Para(AGENT_TIME_NOTE),
    ]
    if any(c.capped_runs > 0 for c in configs):
        blocks.append(Para(CAPPED_CAUTION))
    blocks += [
        Para(
            "Mean tokens per run, one column per type. The four types are never added together: "
            "cache reads are cheap and would dominate a combined count."
        ),
        _table(
            ("Configuration", *(label for _, label in TOKEN_TYPES)),
            [(c.configuration, *_token_cells(c.tokens)) for c in configs],
        ),
    ]
    if m.token_ratios:
        blocks += [
            Para(
                "Token ratio: mean tokens of the configuration / mean tokens of the reference, "
                "per type."
            ),
            _table(
                ("Configuration", "Reference", *(label for _, label in TOKEN_TYPES)),
                [
                    (
                        r.numerator,
                        r.denominator,
                        *(estimate(getattr(r, key), dec3) for key, _ in TOKEN_TYPES),
                    )
                    for r in sorted(m.token_ratios, key=lambda r: (r.numerator, r.denominator))
                ],
            ),
        ]
    else:
        blocks.append(Para("No token ratios: no reference configuration."))
    blocks += [
        Para("Tool calls, mean per run:"),
        _table(
            ("Configuration", "Tool calls"),
            [(c.configuration, estimate(c.tool_calls, dec1)) for c in configs],
        ),
        *_per_run(m),
    ]
    return blocks


def _per_run(m: ExperimentMetrics) -> list[Block]:
    if m.per_run is None:
        return [Para("Per run: not in this metrics file. Compute the metrics again to add it.")]
    none = "unavailable"
    return [
        Para("Each run, invalid runs included:"),
        _table(
            (
                "Run",
                "Configuration",
                "Valid",
                "Success",
                "Capped",
                "Cost (USD)",
                "Agent time (s)",
                *(label for _, label in TOKEN_TYPES),
            ),
            [
                (
                    r.run_id,
                    r.configuration,
                    "yes" if r.valid else "no",
                    DASH if r.success is None else "yes" if r.success else "no",
                    "yes" if r.capped else "no",
                    _opt(r.cost_usd, usd, none),
                    _opt(r.agent_wall_clock_s, dec1, none),
                    *(_opt(getattr(r, f"{key}_tokens"), tokens, none) for key, _ in TOKEN_TYPES),
                )
                for r in m.per_run
            ],
        ),
    ]


def _overhead_rows(
    configs: Sequence[ConfigurationMetrics],
) -> list[tuple[ConfigurationMetrics, CoordinationOverhead]]:
    return [
        (c, c.coordination.overhead)
        for c in configs
        if c.coordination is not None and c.coordination.overhead is not None
    ]


def _coordination(configs: Sequence[ConfigurationMetrics]) -> list[Block]:
    with_coord = [c for c in configs if c.coordination is not None]
    blocks: list[Block] = [Heading(2, "Coordination")]
    if not with_coord:
        return [*blocks, Para("No configuration has a coordination engine; nothing to report.")]
    rows = []
    for c in with_coord:
        k = c.coordination
        assert k is not None
        rows.append(
            (
                c.configuration,
                str(k.runs_labeled),
                str(k.reports),
                str(k.true_conflicts),
                estimate(k.precision, pct),
                estimate(k.recall, pct),
                estimate(k.detection_latency_s, dec1),
                estimate(k.kappa, dec3),
                "see overhead table" if k.overhead is not None else OVERHEAD_NOT_RECORDED,
            )
        )
    blocks += [
        _table(
            (
                "Configuration",
                "Runs labeled",
                "Reports",
                "True conflicts",
                "Precision",
                "Recall",
                "Detection latency (s)",
                "Kappa",
                "Overhead",
            ),
            rows,
        ),
        Para(
            "Precision: reports matching a true conflict / all reports. Recall: true conflicts "
            "matched by a report / all true conflicts. Kappa: agreement of double-labeled runs."
        ),
    ]
    overhead = _overhead_rows(with_coord)
    if overhead:
        blocks += [
            Para(
                "Coordination overhead per run: the engine's own usage, never mixed into "
                "agent tokens."
            ),
            _table(
                (
                    "Configuration",
                    "Reference",
                    "Capped runs",
                    "Cost (USD)",
                    "Wall clock (s)",
                    *(label for _, label in TOKEN_TYPES),
                ),
                [
                    (
                        c.configuration,
                        o.reference_configuration,
                        str(c.capped_runs),
                        estimate(o.cost_usd, usd),
                        estimate(o.wall_clock_s, dec1),
                        *_token_cells(o.tokens),
                    )
                    for c, o in overhead
                ],
            ),
        ]
    return blocks


def _labels(labels: Mapping[str, Sequence[RunLabels]]) -> list[Block]:
    blocks: list[Block] = [
        Heading(2, "Failure labels"),
        Para(
            "Counts of failure labels by category, from the label files given. Confirmed and "
            "plausible labels are counted separately and never merged. Each label of each label "
            "file counts once."
        ),
    ]
    for config in sorted(labels):
        files = sorted(labels[config], key=lambda lb: (lb.run_id, lb.labeler))
        labelers = sorted({lb.labeler for lb in files})
        blocks += [
            Heading(3, config),
            Para(
                f"Label files: {len(files)}. "
                f"Labelers: {', '.join(labelers) if labelers else 'none'}."
            ),
        ]
        table = failure_label_table(files)
        if not table:
            blocks.append(Para("No failure labels."))
            continue
        blocks.append(
            _table(
                (
                    "Category",
                    "Primary, confirmed",
                    "Primary, plausible",
                    "Contributing, confirmed",
                    "Contributing, plausible",
                    "Origin: human",
                    "Origin: LLM proposed, human confirmed",
                ),
                [
                    (
                        r.category,
                        str(r.primary_confirmed),
                        str(r.primary_plausible),
                        str(r.contributing_confirmed),
                        str(r.contributing_plausible),
                        str(r.origin_human),
                        str(r.origin_llm_proposed_human_confirmed),
                    )
                    for r in table
                ],
            )
        )
        blocks.append(
            _table(
                (
                    "Run",
                    "Labeler",
                    "Category",
                    "Role",
                    "Status",
                    "Confirmed by",
                    "Origin",
                    "Evidence",
                ),
                [
                    (
                        f.run_id,
                        f.labeler,
                        lb.category,
                        lb.role,
                        lb.status,
                        lb.confirmed_by or DASH,
                        lb.origin,
                        lb.evidence,
                    )
                    for f in files
                    for lb in f.failure_labels
                ],
            )
        )
    return blocks


def _blocks(
    m: ExperimentMetrics, labels: Mapping[str, Sequence[RunLabels]] | None, title: str | None
) -> list[Block]:
    configs = [m.configurations[k] for k in sorted(m.configurations)]
    blocks = [
        *_header(m, title),
        *_runs(configs),
        *_success(configs),
        *_comparisons(m),
        *_cost(m, configs),
        *_coordination(configs),
    ]
    if labels is not None:
        blocks += _labels(labels)
    return blocks


# -- Markdown -------------------------------------------------------------------------------------

_MD_SPECIAL = re.compile(r"[\\`*|]|(?<!\w)_|_(?!\w)|\](?=[(\[])")


def _md(text: str) -> str:
    """Plain text to inert Markdown: one line, no HTML, no emphasis, links or table breaks."""
    text = " ".join(text.split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _MD_SPECIAL.sub(lambda mt: "\\" + mt.group(0), text)


def render_markdown(
    metrics: ExperimentMetrics,
    *,
    labels: Mapping[str, Sequence[RunLabels]] | None = None,
    title: str | None = None,
) -> str:
    """The report as Markdown. ``labels`` maps a configuration id to its runs' label files."""
    out: list[str] = []
    for b in _blocks(metrics, labels, title):
        match b:
            case Banner(text):
                out.append(f"> **{_md(text)}**")
            case Heading(level, text):
                out.append(f"{'#' * level} {_md(text)}")
            case Para(text):
                out.append(_md(text))
            case Bullets(items):
                out.append("\n".join(f"- {_md(i)}" for i in items))
            case Table(headers, rows):
                lines = [
                    "| " + " | ".join(_md(h) for h in headers) + " |",
                    "|" + "|".join("---" for _ in headers) + "|",
                    *("| " + " | ".join(_md(c) for c in r) + " |" for r in rows),
                ]
                out.append("\n".join(lines))
    return "\n\n".join(out) + "\n"


# -- HTML -----------------------------------------------------------------------------------------

_CSS: Final = (
    "body{font-family:system-ui,sans-serif;margin:2rem;max-width:80rem;color:#1a1a1a}"
    "table{border-collapse:collapse;margin:0.5rem 0 1rem}"
    "th,td{border:1px solid #bbb;padding:0.25rem 0.5rem;text-align:left;vertical-align:top}"
    "th{background:#f0f0f0}"
    ".banner{background:#fde68a;border:2px solid #b45309;padding:0.75rem;font-weight:bold}"
)


def _h(text: str) -> str:
    return html.escape(text, quote=True)


def render_html(
    metrics: ExperimentMetrics,
    *,
    labels: Mapping[str, Sequence[RunLabels]] | None = None,
    title: str | None = None,
) -> str:
    blocks = _blocks(metrics, labels, title)
    page_title = next(b.text for b in blocks if isinstance(b, Heading))
    out = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>{_h(page_title)}</title>",
        f"<style>{_CSS}</style>",
        "</head>",
        "<body>",
    ]
    for b in blocks:
        match b:
            case Banner(text):
                out.append(f'<p class="banner">{_h(text)}</p>')
            case Heading(level, text):
                out.append(f"<h{level}>{_h(text)}</h{level}>")
            case Para(text):
                out.append(f"<p>{_h(text)}</p>")
            case Bullets(items):
                out.append("<ul>" + "".join(f"<li>{_h(i)}</li>" for i in items) + "</ul>")
            case Table(headers, rows):
                out.append("<table>")
                out.append("<tr>" + "".join(f"<th>{_h(h)}</th>" for h in headers) + "</tr>")
                out.extend("<tr>" + "".join(f"<td>{_h(c)}</td>" for c in r) + "</tr>" for r in rows)
                out.append("</table>")
    out += ["</body>", "</html>"]
    return "\n".join(out) + "\n"
