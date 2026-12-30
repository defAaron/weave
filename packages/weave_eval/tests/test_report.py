"""weave_eval.report on synthetic inputs (tests/fixtures/report). Not results.

Golden files live in ``fixtures/report/expected``. After an intended change to the report, run

    WEAVE_UPDATE_GOLDEN=1 uv run pytest -q packages/weave_eval/tests/test_report.py

to rewrite them, then read the diff before committing. Without the variable a mismatch fails.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.models import (
    CoordinationOverhead,
    Estimate,
    ExperimentMetrics,
    RunLabels,
    TokenEstimates,
)
from weave_contracts.schemas import validate
from weave_eval.report import (
    AGENT_TIME_NOTE,
    INTERVAL_NOTE,
    OVERHEAD_NOT_RECORDED,
    SYNTHETIC_BANNER,
    UNRELIABLE_FLAG,
    FailureLabelRow,
    estimate,
    failure_label_table,
    pct,
    render_html,
    render_markdown,
    usd,
)

FIXTURES = Path(__file__).parent / "fixtures" / "report"
INPUTS = FIXTURES / "inputs"
EXPECTED = FIXTURES / "expected"
UPDATE = os.environ.get("WEAVE_UPDATE_GOLDEN") == "1"
UNAVAILABLE_TITLE = "Fixture report (hand-made inputs, not a result)"
CASES = ("example", "unavailable", "coordination")


def raw(case: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((INPUTS / f"{case}.json").read_text("utf-8"))
    return data


def load(case: str) -> ExperimentMetrics:
    data = raw(case)
    validate("experiment-metrics", data)
    return ExperimentMetrics.model_validate(data)


def labels() -> dict[str, list[RunLabels]]:
    data = json.loads((INPUTS / "labels.json").read_text("utf-8"))["labels"]
    out: dict[str, list[RunLabels]] = {}
    for config, items in data.items():
        for item in items:
            validate("run-labels", item)
        out[config] = [RunLabels.model_validate(i) for i in items]
    return out


def render(case: str, fmt: str) -> str:
    fn = render_markdown if fmt == "md" else render_html
    if case == "unavailable":
        return fn(load(case), title=UNAVAILABLE_TITLE)
    if case == "coordination":
        return fn(load(case), labels=labels())
    return fn(load(case))


# -- golden files ---------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["md", "html"])
@pytest.mark.parametrize("case", CASES)
def test_golden(case: str, fmt: str) -> None:
    path = EXPECTED / f"{case}.{fmt}"
    text = render(case, fmt)
    if UPDATE:
        path.write_text(text, "utf-8")
    assert path.exists(), f"missing golden file {path}; run with WEAVE_UPDATE_GOLDEN=1"
    assert text == path.read_text("utf-8")


def test_deterministic_and_order_independent() -> None:
    data = raw("unavailable")
    data["configurations"] = dict(reversed(list(data["configurations"].items())))
    data["comparisons"] = list(reversed(data["comparisons"]))
    shuffled = ExperimentMetrics.model_validate(data)
    assert render_markdown(shuffled, title=UNAVAILABLE_TITLE) == render("unavailable", "md")
    assert render("coordination", "html") == render("coordination", "html")


# -- synthetic banner -----------------------------------------------------------------------------


def _body(page: str) -> str:
    return page.split("<body>\n", 1)[1]


def test_synthetic_banner_comes_first() -> None:
    for case in ("example", "coordination"):
        assert load(case).synthetic
        md = render(case, "md")
        assert md.splitlines()[0] == f"> **{SYNTHETIC_BANNER}**"
        assert SYNTHETIC_BANNER == "SYNTHETIC: scripted runs. A pipeline test, not a result."
        assert _body(render(case, "html")).startswith(f'<p class="banner">{SYNTHETIC_BANNER}</p>')


def test_no_banner_when_not_synthetic() -> None:
    assert not load("unavailable").synthetic
    assert "SYNTHETIC" not in render("unavailable", "md")
    assert "SYNTHETIC" not in render("unavailable", "html")


# -- every number traces to the input -----------------------------------------------------------

NUMBER = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")


def _walk(node: Any) -> Iterator[Any]:
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)
    else:
        yield node


def allowed_numbers(data: dict[str, Any]) -> set[str]:
    """Each input number in every rounding the report may use, plus numbers inside input strings
    (ids, reasons, dates). Signs are dropped on both sides."""
    out: set[str] = set()
    for leaf in _walk(data):
        if isinstance(leaf, bool) or leaf is None:
            continue
        if isinstance(leaf, int | float):
            v = float(leaf)
            forms = [str(leaf), f"{v:,.0f}", f"{v:.1f}", f"{v:.3f}", f"{v:.4f}", f"{v * 100:.1f}"]
            if v.is_integer():
                forms.append(str(int(v)))
            out |= {f.lstrip("-") for f in forms}
        elif isinstance(leaf, str):
            out |= set(NUMBER.findall(leaf))
    out.add(str(len(data["runs"])))  # documented count: runs read
    return out


@pytest.mark.parametrize("case", CASES)
def test_every_number_comes_from_the_input(case: str) -> None:
    md = render(case, "md").split("\n## Failure labels", 1)[0]  # label counts are tested below
    md = md.replace(OVERHEAD_NOT_RECORDED, "")
    allowed = allowed_numbers(raw(case))
    stray = sorted({tok for tok in NUMBER.findall(md) if tok not in allowed})
    assert stray == []


def test_number_trace_catches_an_invented_number() -> None:
    md = render("example", "md") + "\nmean reward 0.123\n"
    allowed = allowed_numbers(raw("example"))
    assert "0.123" in {tok for tok in NUMBER.findall(md) if tok not in allowed}


# -- cost and tokens ------------------------------------------------------------------------------


def md_tables(md: str, section: str) -> list[list[list[str]]]:
    """Markdown tables of one ``##`` section, as rows of cells (header row first)."""
    body = md.split(f"\n## {section}\n", 1)[1].split("\n## ", 1)[0]
    tables = []
    for chunk in body.split("\n\n"):
        lines = [ln for ln in chunk.splitlines() if ln.startswith("|")]
        if lines:
            rows = [
                [c.strip() for c in re.split(r"(?<!\\)\|", ln)[1:-1]]
                for ln in lines
                if not ln.startswith("|---")
            ]
            tables.append(rows)
    return tables


@pytest.mark.parametrize("case", CASES)
def test_capped_runs_sit_beside_every_cost_figure(case: str) -> None:
    m = load(case)
    md = render(case, "md")
    cost = md_tables(md, "Cost and tokens")[0]
    header = cost[0]
    assert header[:3] == ["Configuration", "Capped runs", "Cost per run (USD)"]
    for row in cost[1:]:
        assert row[1] == str(m.configurations[row[0]].capped_runs)
    if len(m.configurations) > 1:
        comp = md_tables(md, "Comparisons")[0]
        assert comp[0][-1] == "Capped runs (A / B)"
        cost_rows = [r for r in comp[1:] if r[2] == "Cost per run (USD)"]
        assert len(cost_rows) == sum(c.metric == "cost_per_run_usd" for c in m.comparisons)
        for r in cost_rows:
            caps = [m.configurations[x].capped_runs for x in (r[0], r[1])]
            assert r[-1] == f"{caps[0]} / {caps[1]}"


@pytest.mark.parametrize("case", ["example", "unavailable"])
def test_agent_time_sits_beside_cost_and_tokens(case: str) -> None:
    m = load(case)
    md = render(case, "md")
    tables = md_tables(md, "Cost and tokens")
    assert tables[0][0][2:4] == ["Cost per run (USD)", "Agent time per run (s)"]
    per_run = next(t for t in tables if t[0][0] == "Run")
    assert per_run[0][4:7] == ["Capped", "Cost (USD)", "Agent time (s)"]
    assert m.per_run is not None
    assert [r[0] for r in per_run[1:]] == m.runs
    for cells, r in zip(per_run[1:], m.per_run, strict=True):
        seconds = r.agent_wall_clock_s
        assert cells[6] == ("unavailable" if seconds is None else f"{seconds:.1f}")
    assert AGENT_TIME_NOTE in md


def test_metrics_file_without_per_run_rows_still_renders() -> None:
    assert load("coordination").per_run is None
    assert "Per run: not in this metrics file." in render("coordination", "md")


def test_capped_caution_only_when_capped() -> None:
    caution = "their cost understates what finishing would have cost"
    assert load("example").configurations["baseline-a"].capped_runs > 0
    assert caution in render("example", "md")
    assert all(c.capped_runs == 0 for c in load("coordination").configurations.values())
    assert caution not in render("coordination", "md")


@pytest.mark.parametrize("case", CASES)
def test_four_token_columns_and_no_total(case: str) -> None:
    md = render(case, "md")
    tables = md_tables(md, "Cost and tokens")
    token_tables = [t for t in tables if "Cache read" in t[0]]
    assert token_tables[0][0] == ["Configuration", "Input", "Output", "Cache write", "Cache read"]
    for t in token_tables:
        assert not any("total" in h.lower() for h in t[0])
    assert not re.search(r"total tokens|tokens? total|combined total", md, re.IGNORECASE)


def test_overhead_rendered_with_capped_runs_when_present() -> None:
    m = load("coordination")
    est = Estimate(
        value=0.25,
        ci_low=0.2,
        ci_high=0.3,
        n=5,
        missing=0,
        unavailable_reason=None,
        interval="bootstrap_percentile",
        unreliable_interval=False,
    )
    overhead = CoordinationOverhead(
        tokens=TokenEstimates(input=est, output=est, cache_write=est, cache_read=est),
        cost_usd=est,
        wall_clock_s=est,
        reference_configuration="baseline-c",
    )
    cfg = m.configurations["coordinated"]
    assert cfg.coordination is not None
    coord = cfg.coordination.model_copy(update={"overhead": overhead})
    m.configurations["coordinated"] = cfg.model_copy(update={"coordination": coord})
    md = render_markdown(m)
    assert OVERHEAD_NOT_RECORDED not in md
    table = md_tables(md, "Coordination")[1]
    assert table[0][:4] == ["Configuration", "Reference", "Capped runs", "Cost (USD)"]
    assert table[1][:4] == ["coordinated", "baseline-c", "0", "0.2500 [0.2000, 0.3000] (n=5)"]


# -- unavailable values ---------------------------------------------------------------------------


def _e(value: float | None, ci: tuple[float, float] | None, n: int, **kw: Any) -> Estimate:
    return Estimate(
        value=value,
        ci_low=ci[0] if ci else None,
        ci_high=ci[1] if ci else None,
        n=n,
        missing=kw.get("missing", 0),
        unavailable_reason=kw.get("reason"),
        interval=kw.get("interval", "bootstrap_percentile" if ci else None),
        unreliable_interval=kw.get("unreliable", False),
    )


def test_estimate_format() -> None:
    e = _e(0.42, (0.4, 0.44), 6, missing=1)
    assert estimate(e, usd) == "0.4200 [0.4000, 0.4400] (n=6, missing=1)"
    e = _e(0.42, None, 1)
    assert estimate(e, usd) == "0.4200 (n=1)"
    e = _e(None, None, 0, missing=2, reason="Odd: <x> 7")
    assert estimate(e, usd) == "unavailable: Odd: <x> 7 (n=0, missing=2)"


def test_small_bootstrap_intervals_are_flagged_and_score_intervals_are_not() -> None:
    e = _e(0.42, (0.4, 0.44), 3, unreliable=True)
    assert estimate(e, usd) == f"0.4200 [0.4000, 0.4400] (n=3; {UNRELIABLE_FLAG})"
    e = _e(1.0, (0.4385, 1.0), 3, interval="wilson")
    assert estimate(e, pct) == "100.0% [43.9%, 100.0%] (n=3)"
    md = render("example", "md")
    assert INTERVAL_NOTE in md
    m = load("example")
    flagged = [
        e
        for c in m.configurations.values()
        for e in (c.reward, c.cost_per_run_usd, c.tool_calls)
        if e.unreliable_interval
    ]
    assert flagged, "the example has small bootstrap samples"
    assert md.count(UNRELIABLE_FLAG) >= len(flagged)


def test_null_values_show_their_reason_verbatim() -> None:
    m = load("unavailable")
    md = render("unavailable", "md")
    b = m.configurations["baseline-b"]
    assert b.wall_clock_s.value is None
    assert f"unavailable: {b.wall_clock_s.unavailable_reason}" in md
    for c in m.configurations.values():
        assert c.cost_per_successful_run_usd.value is None
        assert f"unavailable: {c.cost_per_successful_run_usd.unavailable_reason}" in md
    for r in m.token_ratios:
        if r.cache_read.value is None:
            assert f"unavailable: {r.cache_read.unavailable_reason}" in md
    coord = load("coordination").configurations["coordinated"].coordination
    assert coord is not None and coord.overhead is None
    assert OVERHEAD_NOT_RECORDED in render("coordination", "md")


def test_coordination_section_omitted_without_engine() -> None:
    assert all(c.coordination is None for c in load("unavailable").configurations.values())
    md = render("unavailable", "md")
    body = md.split("\n## Coordination\n", 1)[1].split("\n## ", 1)[0]
    assert body.strip() == "No configuration has a coordination engine; nothing to report."


# -- escaping and self-containment ----------------------------------------------------------------

HOSTILE = "<script>alert('x')</script>"


def _hostile_metrics() -> ExperimentMetrics:
    data = raw("unavailable")
    cfg = data["configurations"]["baseline-b"]
    cfg["invalid_reasons"] = {HOSTILE: 1}
    cfg["wall_clock_s"]["unavailable_reason"] = HOSTILE
    data["experiment_ids"] = [HOSTILE]
    return ExperimentMetrics.model_validate(data)


def test_html_escapes_all_input_text() -> None:
    page = render_html(_hostile_metrics(), labels=labels(), title=HOSTILE)
    assert "<script" not in page.lower()
    assert "<img" not in page.lower()
    assert "&lt;script&gt;" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_markdown_renders_input_text_inert() -> None:
    md = render_markdown(_hostile_metrics(), labels=labels(), title=HOSTILE)
    assert "<script" not in md.lower()
    assert "<img" not in md.lower()
    assert "&lt;script&gt;" in md
    assert re.search(r"(?<!\\)\]\(", md) is None  # no link syntax survives
    assert "[link\\](javascript" in md
    evidence_rows = [ln for ln in md.splitlines() if "e2e suite" in ln]
    assert evidence_rows and "e2e suite \\| see" in evidence_rows[0]  # pipe cannot split a cell


@pytest.mark.parametrize("case", CASES)
def test_html_is_self_contained(case: str) -> None:
    page = render(case, "html").lower()
    assert page.startswith("<!doctype html>")
    tags = re.findall(r"<[^>]*>", page)  # input text is escaped, so it holds no tags
    allowed = {"html", "head", "meta", "title", "style", "body", "h1", "h2", "h3", "p", "ul", "li"}
    allowed |= {"table", "tr", "th", "td"}
    names = {re.match(r"</?!?([a-z0-9]+)", t).group(1) for t in tags}  # type: ignore[union-attr]
    assert names <= allowed | {"doctype"}
    for marker in ("src=", "href=", "url(", "@import", "http:", "https:"):
        assert not any(marker in t for t in tags)
    style = page.split("<style>", 1)[1].split("</style>", 1)[0]
    assert "url(" not in style and "@import" not in style
    assert page.count("<style>") == 1


def test_html_and_markdown_say_the_same() -> None:
    md = render("coordination", "md")
    page = render("coordination", "html")
    for cell in ("Precision", "Recall", "Kappa", OVERHEAD_NOT_RECORDED, "integration_failure"):
        assert cell in md and cell in page


# -- failure labels -------------------------------------------------------------------------------


def test_failure_label_counts_keep_confirmed_and_plausible_apart() -> None:
    rows = {r.category: r for r in failure_label_table(labels()["coordinated"])}
    assert rows["integration_failure"] == FailureLabelRow(
        category="integration_failure",
        primary_confirmed=1,
        primary_plausible=1,
        contributing_confirmed=1,
        contributing_plausible=0,
        origin_human=3,
        origin_llm_proposed_human_confirmed=0,
    )
    assert rows["insufficient_verification"].contributing_plausible == 1
    assert rows["insufficient_verification"].contributing_confirmed == 0
    assert rows["coordination_failure"].primary_confirmed == 1
    assert rows["coordination_failure"].origin_llm_proposed_human_confirmed == 1
    assert list(rows) == [
        "integration_failure",
        "coordination_failure",
        "insufficient_verification",
    ]  # schema order


def test_failure_label_section_in_report() -> None:
    md = render("coordination", "md")
    counts = md_tables(md, "Failure labels")[0]
    assert counts[0][1:5] == [
        "Primary, confirmed",
        "Primary, plausible",
        "Contributing, confirmed",
        "Contributing, plausible",
    ]
    assert counts[1] == ["integration_failure", "1", "1", "1", "0", "3", "0"]
    assert "Label files: 3. Labelers: alice, bob." in md
    assert "## Failure labels" not in render("example", "md")


def test_empty_labels_mapping_renders_a_note() -> None:
    md = render_markdown(load("example"), labels={"baseline-a": []})
    assert "### baseline-a" in md and "No failure labels." in md
