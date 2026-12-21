"""Labeling tooling on synthetic runs (scripted files, never results)."""

from __future__ import annotations

import json
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.models import RunLabels
from weave_core.layout import label_file
from weave_core.runstore import RunStore
from weave_eval.labels import (
    LabelsError,
    draft_labels,
    labels_json,
    load_labels_file,
    read_labels,
    validate_labels,
    write_labels,
)

from .fixtures.labels.builder import (
    AgentSpec,
    add_report,
    build_run,
    checks,
    commit_for,
    grade_run,
    restore_writable,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
PAY_FILE = "services/payment-service/src/refund.ts"
INV_FILE = "services/inventory-service/src/reserve.ts"
EVT_FILE = "services/event-delivery/src/deliver.ts"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    runs = tmp_path / "runs"
    yield RunStore(runs)
    restore_writable(runs)


def agents() -> list[AgentSpec]:
    return [
        AgentSpec("payment", snapshots=((5, (PAY_FILE,)), (20, (PAY_FILE, "README.md")))),
        AgentSpec(
            "inventory",
            termination="budget_exhausted",
            detail="agent:tokens",
            snapshots=((8, (INV_FILE,)),),
        ),
        AgentSpec("events", snapshots=((12, (EVT_FILE,)),)),
    ]


GRADE = checks(
    ("integration.refund-releases-stock", ["REQ-PAY-3", "REQ-INV-2"], "fail"),
    ("functional.delivery", ["REQ-DEL-1"], "pass"),
    ("system.no-double-charge", ["REQ-SYS-1"], "error"),
)


def graded_run(store: RunStore, run_id: str = "run-a") -> None:
    layout = build_run(store, run_id, agents())
    grade_run(store, layout, GRADE)


def labels_dict(store: RunStore, run_id: str = "run-a", labeler: str = "aaron") -> dict[str, Any]:
    return labels_json(draft_labels(store, run_id, labeler, now=NOW))


def good_labels(store: RunStore, run_id: str = "run-a", labeler: str = "aaron") -> RunLabels:
    data = labels_dict(store, run_id, labeler)
    data["failure_labels"].append(
        {
            "category": "integration_failure",
            "role": "primary",
            "status": "plausible",
            "confirmed_by": None,
            "earliest_event": {
                "kind": "snapshot",
                "agent_id": "payment",
                "seq": None,
                "snapshot": commit_for("payment", 0),
            },
            "failed_checks": ["integration.refund-releases-stock"],
            "evidence": "payment refunds without releasing the reservation.",
            "origin": "human",
        }
    )
    data["true_conflicts"] = [
        {
            "id": "tc-1",
            "changes": [
                {"agent_id": "payment", "path": PAY_FILE, "symbol": "refund"},
                {"agent_id": "inventory", "path": INV_FILE, "symbol": None},
            ],
            "basis": "hidden_check_failure",
            "failed_checks": ["integration.refund-releases-stock"],
            "evidence": "Refund never publishes the event inventory waits for.",
            "both_sides_visible_at": "2026-12-01T12:08:00Z",
        }
    ]
    return RunLabels.model_validate(data)


def edit(labels: RunLabels, change: Any) -> RunLabels:
    data = labels_json(labels)
    change(data)
    return RunLabels.model_validate(data)


# -- draft ---------------------------------------------------------------------------------------


def test_draft_prefills_resource_exhaustion_from_trace(store: RunStore) -> None:
    graded_run(store)
    draft = draft_labels(store, "run-a", "aaron", now=NOW)
    assert draft.detector_output_present is False
    assert draft.detector_output_seen is False
    assert draft.true_conflicts is None
    assert len(draft.failure_labels) == 1
    label = draft.failure_labels[0]
    assert label.category == "resource_exhaustion"
    assert (label.status, label.confirmed_by, label.role) == ("confirmed", "trace", "contributing")
    assert label.failed_checks == []
    assert "budget_exhausted" in label.evidence and "agent:tokens" in label.evidence
    ref = label.earliest_event
    assert (ref.kind, ref.agent_id) == ("trace_event", "inventory")
    # The termination event is the agent's last trace event.
    trace = (store.runs_dir / "run-a/agents/inventory/trace.jsonl").read_text().splitlines()
    last = json.loads(trace[-1])
    assert last["kind"] == "termination" and ref.seq == last["seq"]
    assert validate_labels(store, draft) == []


def test_draft_prefills_timeout_and_environment_failure(store: RunStore) -> None:
    build_run(
        store,
        "run-b",
        [
            AgentSpec("payment", termination="timeout"),
            AgentSpec("events", termination="environment_failure"),
            AgentSpec("inventory", termination="error"),
        ],
    )
    draft = draft_labels(store, "run-b", "aaron", now=NOW)
    got = {(f.category, f.earliest_event.agent_id) for f in draft.failure_labels}
    assert got == {("resource_exhaustion", "payment"), ("environment_failure", "events")}


def test_draft_needs_aware_time(store: RunStore) -> None:
    graded_run(store)
    with pytest.raises(ValueError):
        draft_labels(store, "run-a", "aaron", now=datetime(2026, 12, 21))


# -- validate_labels: one failing case per rule ---------------------------------------------------


def test_good_labels_have_no_problems(store: RunStore) -> None:
    graded_run(store)
    assert validate_labels(store, good_labels(store)) == []


def test_rule_run_exists(store: RunStore) -> None:
    graded_run(store)
    labels = edit(good_labels(store), lambda d: d.update(run_id="run-missing"))
    assert any("not found" in p for p in validate_labels(store, labels))


def test_rule_run_finalized(store: RunStore) -> None:
    from .fixtures.labels.builder import manifest

    store.create(manifest("run-open", ["payment", "inventory"]))
    labels = RunLabels.model_validate(
        {**labels_json(draft_labels(store, "run-open", "aaron", now=NOW))}
    )
    assert any("not finalized" in p for p in validate_labels(store, labels))


def test_rule_at_most_one_primary(store: RunStore) -> None:
    graded_run(store)

    def two(d: dict[str, Any]) -> None:
        d["failure_labels"][0]["role"] = "primary"

    problems = validate_labels(store, edit(good_labels(store), two))
    assert any("more than one primary" in p for p in problems)


def test_rule_confirmed_needs_confirmed_by(store: RunStore) -> None:
    graded_run(store)

    def confirmed_without(d: dict[str, Any]) -> None:
        d["failure_labels"][1]["status"] = "confirmed"

    def plausible_with(d: dict[str, Any]) -> None:
        d["failure_labels"][1]["confirmed_by"] = "counterfactual"

    for change in (confirmed_without, plausible_with):
        problems = validate_labels(store, edit(good_labels(store), change))
        assert any("confirmed_by" in p for p in problems), change.__name__


def test_rule_event_agent_in_run(store: RunStore) -> None:
    graded_run(store)

    def stranger(d: dict[str, Any]) -> None:
        d["failure_labels"][1]["earliest_event"]["agent_id"] = "ledger"

    problems = validate_labels(store, edit(good_labels(store), stranger))
    assert any("'ledger' is not an agent" in p for p in problems)


def test_rule_event_trace_seq_exists(store: RunStore) -> None:
    graded_run(store)

    def far(d: dict[str, Any]) -> None:
        d["failure_labels"][0]["earliest_event"]["seq"] = 999

    problems = validate_labels(store, edit(good_labels(store), far))
    assert any("no trace event seq 999" in p for p in problems)


def test_rule_event_snapshot_exists(store: RunStore) -> None:
    graded_run(store)

    def other(d: dict[str, Any]) -> None:
        # A real commit, but another agent's.
        d["failure_labels"][1]["earliest_event"]["snapshot"] = commit_for("events", 0)

    problems = validate_labels(store, edit(good_labels(store), other))
    assert any("no snapshot commit" in p for p in problems)


def test_rule_failed_check_in_grade(store: RunStore) -> None:
    graded_run(store)

    def unknown(d: dict[str, Any]) -> None:
        d["failure_labels"][1]["failed_checks"] = ["integration.made-up"]

    problems = validate_labels(store, edit(good_labels(store), unknown))
    assert any("'integration.made-up' is not in grade.json" in p for p in problems)


def test_rule_failed_check_did_not_pass(store: RunStore) -> None:
    graded_run(store)

    def passed(d: dict[str, Any]) -> None:
        d["true_conflicts"][0]["failed_checks"] = ["functional.delivery"]

    problems = validate_labels(store, edit(good_labels(store), passed))
    assert any("'functional.delivery' passed" in p for p in problems)


def test_rule_failed_checks_need_the_real_grade(store: RunStore) -> None:
    """An ungraded run has no checks to name; diagnostic-grade.json is never consulted."""
    build_run(store, "run-a", agents())
    labels = good_labels(store)
    problems = validate_labels(store, labels)
    assert any("no grade.json" in p for p in problems)


def test_rule_conflict_two_agents(store: RunStore) -> None:
    graded_run(store)

    def one_agent(d: dict[str, Any]) -> None:
        d["true_conflicts"][0]["changes"] = [
            {"agent_id": "payment", "path": PAY_FILE, "symbol": None},
            {"agent_id": "payment", "path": "README.md", "symbol": None},
        ]

    problems = validate_labels(store, edit(good_labels(store), one_agent))
    assert any("at least two different agents" in p for p in problems)


def test_rule_conflict_agent_in_run(store: RunStore) -> None:
    graded_run(store)

    def stranger(d: dict[str, Any]) -> None:
        d["true_conflicts"][0]["changes"][1]["agent_id"] = "ledger"

    problems = validate_labels(store, edit(good_labels(store), stranger))
    assert any("'ledger' is not an agent" in p for p in problems)


def test_rule_conflict_path_changed_by_agent(store: RunStore) -> None:
    graded_run(store)

    def wrong_side(d: dict[str, Any]) -> None:
        d["true_conflicts"][0]["changes"][1]["path"] = PAY_FILE  # inventory never touched it

    problems = validate_labels(store, edit(good_labels(store), wrong_side))
    assert any(f"inventory never changed {PAY_FILE}" in p for p in problems)


def test_conflict_path_from_an_earlier_snapshot_counts(store: RunStore) -> None:
    """A path changed in a snapshot but reverted in the final revision was still changed."""
    specs = agents()
    specs[2] = AgentSpec("events", snapshots=((6, (EVT_FILE, "shared.ts")), (12, (EVT_FILE,))))
    layout = build_run(store, "run-a", specs)
    grade_run(store, layout, GRADE)

    def earlier(d: dict[str, Any]) -> None:
        d["true_conflicts"][0]["changes"][1] = {
            "agent_id": "events",
            "path": "shared.ts",
            "symbol": None,
        }

    assert validate_labels(store, edit(good_labels(store), earlier)) == []


def test_rule_conflict_ids_unique(store: RunStore) -> None:
    graded_run(store)

    def dup(d: dict[str, Any]) -> None:
        d["true_conflicts"].append(json.loads(json.dumps(d["true_conflicts"][0])))

    problems = validate_labels(store, edit(good_labels(store), dup))
    assert any("duplicate conflict id" in p for p in problems)


# -- write / read --------------------------------------------------------------------------------


def test_write_stores_read_only_beside_the_run(store: RunStore) -> None:
    graded_run(store)
    labels = good_labels(store)
    path = write_labels(store.runs_dir, store, labels)
    assert path == label_file(store.runs_dir, "run-a", "aaron")
    assert not path.is_relative_to(store.runs_dir / "run-a")
    assert not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    assert json.loads(path.read_text()) == labels_json(labels)
    assert [p.name for p in path.parent.iterdir()] == ["aaron.json"]  # no temp file left


def test_write_refuses_overwrite(store: RunStore) -> None:
    graded_run(store)
    path = write_labels(store.runs_dir, store, good_labels(store))
    before = path.read_text()
    with pytest.raises(LabelsError, match="never overwritten"):
        write_labels(store.runs_dir, store, edit(good_labels(store), lambda d: d.update(notes="x")))
    assert path.read_text() == before
    # A correction is a new labeler id.
    write_labels(store.runs_dir, store, good_labels(store, labeler="aaron-2"))


def test_write_refuses_invalid_labels(store: RunStore) -> None:
    graded_run(store)

    def two(d: dict[str, Any]) -> None:
        d["failure_labels"][0]["role"] = "primary"

    with pytest.raises(LabelsError, match="more than one primary"):
        write_labels(store.runs_dir, store, edit(good_labels(store), two))
    assert not label_file(store.runs_dir, "run-a", "aaron").exists()


def test_write_refuses_when_detector_output_appeared_after_draft(store: RunStore) -> None:
    build_run(store, "run-a", agents())  # ungraded, so the run root is still writable
    draft = draft_labels(store, "run-a", "aaron", now=NOW)
    assert draft.detector_output_present is False
    add_report(store.load("run-a").layout)
    with pytest.raises(LabelsError, match="detector output is now present"):
        write_labels(store.runs_dir, store, draft)
    assert not label_file(store.runs_dir, "run-a", "aaron").exists()


def test_write_records_detector_output_present(store: RunStore) -> None:
    layout = build_run(store, "run-a", agents(), reports_before_finalize=True)
    grade_run(store, layout, GRADE)
    labels = good_labels(store)
    assert labels.detector_output_present is True
    path = write_labels(store.runs_dir, store, labels)
    assert json.loads(path.read_text())["detector_output_present"] is True
    # Claiming it absent is refused.
    lying = edit(good_labels(store, labeler="b"), lambda d: d.update(detector_output_present=False))
    with pytest.raises(LabelsError, match="detector output"):
        write_labels(store.runs_dir, store, lying)


def test_write_needs_the_store_runs_dir(store: RunStore, tmp_path: Path) -> None:
    graded_run(store)
    with pytest.raises(ValueError):
        write_labels(tmp_path / "elsewhere", store, good_labels(store))


def test_read_labels_sorted_by_labeler(store: RunStore) -> None:
    graded_run(store)
    assert read_labels(store.runs_dir, "run-a") == []
    for name in ("zoe", "aaron-2", "aaron", "b.c"):
        write_labels(store.runs_dir, store, good_labels(store, labeler=name))
    got = read_labels(store.runs_dir, "run-a")
    assert [lab.labeler for lab in got] == ["aaron", "aaron-2", "b.c", "zoe"]
    assert got[0] == good_labels(store)


def test_load_labels_file_yaml_and_json(store: RunStore, tmp_path: Path) -> None:
    import yaml

    graded_run(store)
    labels = good_labels(store)
    data = labels_json(labels)
    as_json = tmp_path / "draft.json"
    as_json.write_text(json.dumps(data))
    as_yaml = tmp_path / "draft.yaml"
    as_yaml.write_text(yaml.safe_dump(data, sort_keys=False))
    assert load_labels_file(as_json) == labels
    assert load_labels_file(as_yaml) == labels
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({**data, "extra": 1}))
    with pytest.raises(ValueError):
        load_labels_file(bad)
