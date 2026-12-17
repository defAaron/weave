"""What one stored run shows, read only from its files (``run-summary`` schema).

A value the files do not show is null and listed in ``unavailable``; nothing is estimated. Sums over
agents are null as soon as one agent's value is. Comparing runs is Stage 6.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from weave_contracts.generated.run_summary_schema import DiagnosticGrade, OutOfAreaEdit
from weave_contracts.models import (
    AgentRecord,
    AgentSummary,
    CombinationSummary,
    GradeResult,
    RunSummary,
    TokenCounts,
    TokenRates,
    TraceEvent,
    UsageTotals,
)
from weave_contracts.schemas import validate
from weave_core.adapters.claude_code import ClaudeCodeAdapter
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.integration import read_record
from weave_core.runstore import RunStore, StoredRun
from weave_core.trace.reader import TraceFormatError, read_trace

TOKEN_FIELDS: Final = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_write": "cache_creation_input_tokens",
    "cache_read": "cache_read_input_tokens",
}
PRICE_TOLERANCE: Final = 1e-6
"""Relative. Far below the factor of five between the two price levels of one request."""


@dataclass(frozen=True)
class _Usage:
    tokens: dict[str, int | None]
    cost_usd: float | None
    tool_calls: int | None
    compactions: int | None
    wall_clock_s: float | None

    def fields(self) -> dict[str, Any]:
        values = {f"tokens.{k}": self.tokens[k] for k in TOKEN_FIELDS}
        scalars = {
            "cost_usd": self.cost_usd,
            "tool_calls": self.tool_calls,
            "compactions": self.compactions,
            "wall_clock_s": self.wall_clock_s,
        }
        missing = [name for name, value in {**values, **scalars}.items() if value is None]
        return {"tokens": TokenCounts(**self.tokens), **scalars, "unavailable": missing}


def _sum(values: Sequence[Any]) -> Any:
    return None if not values or any(v is None for v in values) else sum(values)


def _reported(events: Sequence[TraceEvent], key: str) -> Any:
    """Sum of one field over usage events, or None unless every event has it."""
    return _sum([None if key in e.unavailable else e.payload.get(key) for e in events])


def _is_work(event: TraceEvent) -> bool:
    return event.kind in ("tool_call", "tool_result") or (
        event.kind == "message" and event.payload.get("role") == "assistant"
    )


def _usage_events(record: AgentRecord, events: Sequence[TraceEvent]) -> list[TraceEvent]:
    """Usage events, or none if they do not cover all of the agent's work.

    A model provider reports usage when it finishes. If the agent worked on after its last report
    and was then killed, the sums would be too low. Scripted programs report at any point."""
    usage = [e for e in events if e.kind == "usage"]
    if usage and record.provider != ScriptedAdapter.name:
        last = usage[-1].seq
        if any(e.seq > last and _is_work(e) for e in events):
            return []
    return usage


def _price_step(
    record: AgentRecord,
    events: Sequence[TraceEvent],
    usage: _Usage,
    rates: TokenRates | None,
) -> str | None:
    """docs/providers/claude-code.md: was every request priced below the long-prompt step?"""
    if rates is None or usage.cost_usd is None or None in usage.tokens.values():
        return None
    models = {m for e in events for m in (e.payload.get("model_usage") or {})}
    if len(models) != 1 or not next(iter(models)).startswith(record.model):
        return None  # the rates are for the agent's model alone
    expected = sum(getattr(rates, k) * (usage.tokens[k] or 0) for k in TOKEN_FIELDS) / 1e6
    same = math.isclose(expected, usage.cost_usd, rel_tol=PRICE_TOLERANCE, abs_tol=1e-9)
    return "not_crossed" if same else "mismatch"


def _agent(
    run: StoredRun, record: AgentRecord, rates: TokenRates | None
) -> tuple[AgentSummary, _Usage]:
    trace = run.layout.agent(record.agent_id).trace
    try:
        events = list(read_trace(trace))
    except (OSError, TraceFormatError):
        events = []
    reports = _usage_events(record, events)
    end = next((e for e in events if e.kind == "termination"), None)
    used = ((end.payload.get("budget") or {}) if end else {}).get("used") or {}
    compactions = None
    if end is not None and record.provider == ClaudeCodeAdapter.name:
        compactions = sum(e.payload.get("subtype") == "compact_boundary" for e in events)
    usage = _Usage(
        tokens={k: _reported(reports, name) for k, name in TOKEN_FIELDS.items()},
        cost_usd=_reported(reports, "cost_usd"),
        # Without a termination event the trace may have stopped short.
        tool_calls=sum(e.kind == "tool_call" for e in events) if end else None,
        compactions=compactions,
        wall_clock_s=used.get("wall_clock_s"),
    )
    summary = AgentSummary.model_validate(
        {
            "agent_id": record.agent_id,
            "role": record.role,
            "provider": record.provider,
            "model": record.model,
            "termination_reason": record.termination_reason,
            "termination_detail": record.termination_detail,
            "service_check": (
                record.service_check.model_dump(mode="json") if record.service_check else None
            ),
            "capped": record.termination_reason == "budget_exhausted",
            "price_step": _price_step(record, reports, usage, rates),
            **usage.fields(),
        }
    )
    return summary, usage


def _invalid_reason(run: StoredRun) -> str | None:
    if not run.finalized:
        return "the run never finished (the harness stopped before it could record the end)"
    if run.manifest.outcome == "completed":
        return None
    reason = run.manifest.integration.reason
    failed = [
        f"{a.agent_id}: {a.termination_detail or a.termination_reason}"
        for a in run.manifest.agents
        if a.termination_reason in ("environment_failure", "killed")
    ]
    return f"{run.manifest.outcome} ({'; '.join(failed) or reason or 'no reason recorded'})"


def _out_of_area(run: StoredRun) -> list[OutOfAreaEdit] | None:
    record = read_record(run.layout.integration)
    if record is None:
        return None  # nothing was compared
    return [
        OutOfAreaEdit(agent_id=agent, path=p["path"], change=p["detail"])
        for p in record["problems"]
        if p["kind"] == "out_of_bounds"
        for agent in p["agent_ids"]
    ]


def _read_grade(path: Path) -> GradeResult:
    return GradeResult.model_validate(json.loads(path.read_text("utf-8")))


def _broken_rules(grade: GradeResult) -> list[str]:
    return list(dict.fromkeys(r.rule for r in grade.hard_fail.reasons))


def _diagnostic(run: StoredRun) -> DiagnosticGrade | None:
    if not run.diagnosed:
        return None
    grade = _read_grade(run.layout.diagnostic_grade)
    return DiagnosticGrade(
        composite=grade.composite,
        criteria={c.id: c.score for c in grade.criteria},
        hard_fails=_broken_rules(grade),
    )


def _grading_error(run: StoredRun) -> str | None:
    """Why the last attempt gave no grade. Null if it did, or if there was none."""
    if run.graded or run.diagnosed or not run.layout.grading_attempts.exists():
        return None
    last = run.layout.grading_attempts.read_text("utf-8").splitlines()[-1]
    error: str | None = json.loads(last)["error"]
    return error


def out_of_area_lines(summaries: Sequence[RunSummary]) -> list[str]:
    """Per configuration: how many valid runs had edits outside an agent's area, and which files.
    Runs whose work was never compared with the areas are not counted."""
    lines = []
    for config in dict.fromkeys(s.configuration for s in summaries):
        compared = [
            s.out_of_area_edits
            for s in summaries
            if s.configuration == config and s.valid and s.out_of_area_edits is not None
        ]
        files = Counter(f"{e.agent_id}: {e.path}" for edits in compared for e in edits)
        count = sum(bool(edits) for edits in compared)
        line = f"{config}: out-of-area edits in {count} of {len(compared)} valid run(s)"
        shown = ", ".join(f"{name} (x{n})" for name, n in sorted(files.items()))
        lines.append(line + (f": {shown}" if shown else ""))
    return lines


def summarize(run: StoredRun) -> RunSummary:
    manifest = run.manifest
    experiment = manifest.experiment
    rates = experiment.base_rates if experiment else None
    pairs = [_agent(run, record, rates) for record in manifest.agents]
    usages = [u for _, u in pairs]
    clocks = [u.wall_clock_s for u in usages]
    totals = _Usage(
        tokens={k: _sum([u.tokens[k] for u in usages]) for k in TOKEN_FIELDS},
        cost_usd=_sum([u.cost_usd for u in usages]),
        tool_calls=_sum([u.tool_calls for u in usages]),
        compactions=_sum([u.compactions for u in usages]),
        wall_clock_s=None if None in clocks else max(c for c in clocks if c is not None),
    )

    invalid = _invalid_reason(run)
    grade: GradeResult | None = None
    if invalid is None and run.graded:
        grade = _read_grade(run.layout.grade)
    threshold = experiment.success_threshold if experiment else None
    if threshold is None and grade is not None:
        threshold = grade.success_threshold
    success: bool | None = None
    if invalid is not None:
        outcome = "invalid"
    elif manifest.integration.status == "combination_failed":
        outcome, success = "combination_failed", False
    elif grade is None or threshold is None:
        outcome = "ungraded"
    else:
        outcome = "graded"
        success = not grade.hard_fail.failed and grade.composite >= threshold

    summary = RunSummary.model_validate(
        {
            "schema_version": "1",
            "run_id": manifest.run_id,
            "experiment_id": manifest.experiment_id,
            "configuration": manifest.configuration.id,
            "synthetic": manifest.synthetic,
            "valid": invalid is None,
            "invalid_reason": invalid,
            "outcome": outcome,
            "success": success,
            "success_threshold": threshold,
            "composite": grade.composite if grade else None,
            "reward": grade.reward if grade else None,
            "criteria": {c.id: c.score for c in grade.criteria} if grade else None,
            "hard_fails": _broken_rules(grade) if grade else None,
            "grading_error": _grading_error(run),
            "out_of_area_edits": _out_of_area(run),
            "diagnostic_grade": _diagnostic(run),
            "combination": CombinationSummary(
                status=manifest.integration.status, reason=manifest.integration.reason
            ),
            "capped": any(a.capped for a, _ in pairs),
            "agents": [a for a, _ in pairs],
            "totals": UsageTotals(**totals.fields()),
        }
    )
    validate("run-summary", summary.model_dump(mode="json"))
    return summary


def summarize_run(store: RunStore, run_id: str) -> RunSummary:
    return summarize(store.load(run_id))


def spend_for_ceiling(run: StoredRun) -> float:
    """What a run counts for against a ceiling: reported cost, or an agent's full cap where its cost
    is unknown. Only for the ceiling. Results show unknown cost as unavailable."""
    total = 0.0
    for agent, record in zip(summarize(run).agents, run.manifest.agents, strict=True):
        cap = record.budget.cost_usd
        if agent.cost_usd is not None:
            total += agent.cost_usd
        elif cap is not None:
            total += cap
        elif record.provider != ScriptedAdapter.name:
            raise ValueError(
                f"run {run.manifest.run_id}: agent {agent.agent_id} has neither a known cost nor a "
                "spending cap, so the ceiling cannot be checked"
            )
    return total
