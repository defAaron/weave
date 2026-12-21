"""One labeler's failure labels and true-conflict ground truth for a stored run (``run-labels``).

Workflow (EVALUATION.md §9 and §10):

1. :func:`draft_labels` gives a starting point. It fills in only what the trace shows directly
   (a budget, timeout or environment-failure termination) and records whether detector output
   (``coordination/reports/``) already exists. ``true_conflicts`` stays null: not labeled yet.
2. The labeler edits the draft as YAML or JSON, using :func:`weave_eval.timeline.timeline` and
   :func:`weave_eval.timeline.check_file_map`, which never show detector output.
3. :func:`load_labels_file` reads the edited file; :func:`write_labels` checks it against the
   schema and the run (:func:`validate_labels`) and stores it at
   ``runs/_labels/<run_id>/<labeler>.json``, read-only. A file is never overwritten: a correction
   is a new labeler id such as ``aaron-2``.

True-conflict labels are ground truth only if they were made without seeing detector output, so
:func:`write_labels` refuses when detector output appeared after the draft was made.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import yaml

from weave_contracts.models import RunLabels
from weave_contracts.schemas import validate
from weave_core.layout import RunLayout, label_file
from weave_core.runstore import RunNotFoundError, RunStore, StoredRun, dumps_json
from weave_eval.timeline import (
    ever_changed_paths,
    read_agent_trace,
    read_grade,
    read_snapshots,
)

RESOURCE_REASONS: Final = ("budget_exhausted", "timeout")
"""Termination reasons that are a budget or timeout stop (``resource_exhaustion``)."""
ENVIRONMENT_REASONS: Final = ("environment_failure",)


class LabelsError(ValueError):
    """Labels were refused: they break the schema or a rule of :func:`validate_labels`."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("labels refused:\n  - " + "\n  - ".join(problems))


def detector_output_present(layout: RunLayout) -> bool:
    """Whether any file exists under the run's ``coordination/reports/`` (it is never read)."""
    root = layout.conflict_reports
    return root.is_dir() and any(p.is_file() for p in root.rglob("*"))


def _termination_ref(run: StoredRun, agent_id: str) -> dict[str, Any]:
    events = read_agent_trace(run.layout.agent(agent_id))
    seqs = [e.seq for e in events if e.kind == "termination"]
    if seqs:
        return {"kind": "trace_event", "agent_id": agent_id, "seq": seqs[-1], "snapshot": None}
    return {"kind": "none", "agent_id": agent_id, "seq": None, "snapshot": None}


def draft_labels(store: RunStore, run_id: str, labeler: str, *, now: datetime) -> RunLabels:
    """A starting point for ``labeler``. Prefills, with ``confirmed_by: trace``, only
    ``resource_exhaustion`` (termination ``budget_exhausted`` or ``timeout``) and
    ``environment_failure`` (termination ``environment_failure``) labels, as ``contributing``: which
    label is primary is the labeler's call. Nothing else is guessed."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    run = store.load(run_id)
    failure_labels: list[dict[str, Any]] = []
    for agent in run.manifest.agents:
        reason = agent.termination_reason
        if reason in RESOURCE_REASONS:
            category = "resource_exhaustion"
        elif reason in ENVIRONMENT_REASONS:
            category = "environment_failure"
        else:
            continue
        detail = f" ({agent.termination_detail})" if agent.termination_detail else ""
        failure_labels.append(
            {
                "category": category,
                "role": "contributing",
                "status": "confirmed",
                "confirmed_by": "trace",
                "earliest_event": _termination_ref(run, agent.agent_id),
                "failed_checks": [],
                "evidence": f"agent {agent.agent_id} terminated: {reason}{detail}",
                "origin": "human",
            }
        )
    data = {
        "schema_version": "1",
        "run_id": run_id,
        "labeler": labeler,
        "labeled_at": now.isoformat(),
        "detector_output_present": detector_output_present(run.layout),
        "detector_output_seen": False,
        "failure_labels": failure_labels,
        "true_conflicts": None,
        "notes": None,
    }
    validate("run-labels", data)
    return RunLabels.model_validate(data)


def labels_json(labels: RunLabels) -> dict[str, Any]:
    """The labels as JSON-ready data, checked against the ``run-labels`` schema."""
    data: dict[str, Any] = labels.model_dump(mode="json")
    validate("run-labels", data)
    return data


def load_labels_file(path: Path) -> RunLabels:
    """Read labels a human edited: YAML for ``.yaml``/``.yml``, JSON otherwise."""
    text = Path(path).read_text(encoding="utf-8")
    raw = yaml.safe_load(text) if path.suffix in (".yaml", ".yml") else json.loads(text)
    labels = RunLabels.model_validate(raw)
    labels_json(labels)
    return labels


# -- validation ---------------------------------------------------------------------------------


def _event_problems(run: StoredRun, where: str, ref: Any, agents: set[str]) -> list[str]:
    if ref.kind == "none":
        return []
    if ref.agent_id is None or ref.agent_id not in agents:
        return [f"{where}: agent {ref.agent_id!r} is not an agent of the run"]
    agent = run.layout.agent(ref.agent_id)
    if ref.kind == "trace_event":
        if ref.seq is None:
            return [f"{where}: kind trace_event needs seq"]
        if ref.seq not in {e.seq for e in read_agent_trace(agent)}:
            return [f"{where}: agent {ref.agent_id} has no trace event seq {ref.seq}"]
        return []
    if ref.snapshot is None:
        return [f"{where}: kind snapshot needs snapshot (a commit)"]
    if ref.snapshot not in {s.commit for s in read_snapshots(agent)}:
        return [f"{where}: agent {ref.agent_id} has no snapshot commit {ref.snapshot}"]
    return []


def validate_labels(store: RunStore, labels: RunLabels) -> list[str]:
    """Problems beyond the schema; empty if the labels fit the run.

    Rules: the run exists and is finalized; at most one primary; ``confirmed`` if and only if
    ``confirmed_by`` is set; every earliest event names an agent of the run and an existing trace
    seq or snapshot commit of it; every failed check id is in ``grade.json`` (never the diagnostic
    grade) and did not pass; every true conflict has changes by at least two agents of the run,
    each to a path that agent changed (any snapshot or its final patch); conflict ids are unique.
    """
    try:
        run = store.load(labels.run_id)
    except (RunNotFoundError, ValueError) as exc:
        return [f"run {labels.run_id!r} not found: {exc}"]
    problems: list[str] = []
    if not run.finalized:
        problems.append(f"run {labels.run_id} is not finalized")
    agents = {a.agent_id for a in run.manifest.agents}

    primaries = [i for i, f in enumerate(labels.failure_labels) if f.role == "primary"]
    if len(primaries) > 1:
        problems.append(f"more than one primary failure label: indexes {primaries}")

    grade = read_grade(run)
    outcomes = {c.id: c.outcome for c in grade.checks} if grade is not None else {}

    def check_ids(where: str, ids: list[str]) -> None:
        if ids and grade is None:
            problems.append(f"{where}: run has no grade.json, so failed checks cannot be named")
            return
        for check_id in ids:
            if check_id not in outcomes:
                problems.append(f"{where}: check {check_id!r} is not in grade.json")
            elif outcomes[check_id] == "pass":
                problems.append(f"{where}: check {check_id!r} passed")

    for i, label in enumerate(labels.failure_labels):
        where = f"failure_labels[{i}]"
        if (label.status == "confirmed") != (label.confirmed_by is not None):
            problems.append(
                f"{where}: status {label.status} with confirmed_by {label.confirmed_by!r} "
                "(confirmed_by is set exactly when status is confirmed)"
            )
        ref = label.earliest_event
        problems.extend(_event_problems(run, f"{where}.earliest_event", ref, agents))
        check_ids(where, label.failed_checks)

    changed: dict[str, set[str]] = {}
    seen_ids: set[str] = set()
    for i, conflict in enumerate(labels.true_conflicts or []):
        where = f"true_conflicts[{i}] ({conflict.id})"
        if conflict.id in seen_ids:
            problems.append(f"{where}: duplicate conflict id")
        seen_ids.add(conflict.id)
        sides = {c.agent_id for c in conflict.changes}
        if len(sides & agents) < 2:
            problems.append(f"{where}: needs changes by at least two different agents of the run")
        for change in conflict.changes:
            if change.agent_id not in agents:
                problems.append(f"{where}: agent {change.agent_id!r} is not an agent of the run")
                continue
            if change.agent_id not in changed:
                changed[change.agent_id] = ever_changed_paths(run.layout.agent(change.agent_id))
            if change.path not in changed[change.agent_id]:
                problems.append(f"{where}: agent {change.agent_id} never changed {change.path}")
        check_ids(where, conflict.failed_checks)
    return problems


# -- storage ------------------------------------------------------------------------------------


def write_labels(runs_dir: Path, store: RunStore, labels: RunLabels) -> Path:
    """Validate and store the labels read-only at ``runs/_labels/<run_id>/<labeler>.json``.

    Refuses (:class:`LabelsError`) if the labels break the schema or :func:`validate_labels`, if
    the file already exists, or if detector output exists now but did not when the draft was made
    (``detector_output_present`` differs from the run's current state).
    """
    if Path(runs_dir).resolve() != Path(store.runs_dir).resolve():
        raise ValueError(f"runs_dir {runs_dir} is not the store's {store.runs_dir}")
    data = labels_json(labels)
    problems = validate_labels(store, labels)
    if problems:
        raise LabelsError(problems)
    path = label_file(runs_dir, labels.run_id, labels.labeler)
    if path.exists():
        raise LabelsError([f"{path} exists; labels are never overwritten (use a new labeler id)"])
    present = detector_output_present(store.load(labels.run_id).layout)
    if present != labels.detector_output_present:
        raise LabelsError(
            [
                f"detector_output_present is {labels.detector_output_present} but detector output "
                f"is {'now present' if present else 'absent'}: draft again"
            ]
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(dumps_json(data))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        try:
            os.link(tmp, path)  # fails if the file appeared meanwhile: never overwrites
        except FileExistsError:
            raise LabelsError([f"{path} exists; labels are never overwritten"]) from None
    finally:
        Path(tmp).unlink(missing_ok=True)
    return path


def read_labels(runs_dir: Path, run_id: str) -> list[RunLabels]:
    """Every labeler's stored labels for the run, sorted by labeler."""
    folder = label_file(runs_dir, run_id, "x").parent
    if not folder.is_dir():
        return []
    out: list[RunLabels] = []
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        validate("run-labels", data)
        labels = RunLabels.model_validate(data)
        if labels.run_id != run_id or labels.labeler != path.stem:
            raise ValueError(f"{path} holds labels of {labels.labeler!r} for {labels.run_id!r}")
        out.append(labels)
    return sorted(out, key=lambda lab: lab.labeler)


__all__ = [
    "ENVIRONMENT_REASONS",
    "RESOURCE_REASONS",
    "LabelsError",
    "detector_output_present",
    "draft_labels",
    "labels_json",
    "load_labels_file",
    "read_labels",
    "validate_labels",
    "write_labels",
]
