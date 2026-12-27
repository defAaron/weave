"""Timeline and failed-check map on synthetic runs (scripted files, never results)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from weave_core.runstore import RunStore
from weave_eval.timeline import (
    INTERVENTION_HIDDEN,
    PAYMENTS_V1_REQUIREMENT_OWNERS,
    RunReadError,
    check_file_map,
    final_changed_paths,
    patch_paths,
    render_check_files,
    render_timeline,
    requirement_owner,
    timeline,
)

from .fixtures.labels.builder import (
    T0,
    AgentSpec,
    add_report,
    build_run,
    checks,
    commit_for,
    grade_run,
    restore_writable,
)

REPO = Path(__file__).resolve().parents[3]
PAYMENTS = REPO / "environments" / "payments-v1"
PAY_FILE = "services/payment-service/src/refund.ts"
INV_FILE = "services/inventory-service/src/reserve.ts"
EVT_FILE = "services/event-delivery/src/deliver.ts"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    runs = tmp_path / "runs"
    yield RunStore(runs)
    restore_writable(runs)


def specs() -> list[AgentSpec]:
    return [
        AgentSpec(
            "payment",
            snapshots=((5, (PAY_FILE,)), (20, (PAY_FILE, "README.md"))),
            extra_events=(
                (3, "tool_call", {"name": "Edit", "input": {"file_path": PAY_FILE}}),
                (
                    15,
                    "intervention",
                    {"intervention_id": "i-1", "action": "DETECTOR-OUTPUT-MARKER"},
                ),
            ),
        ),
        AgentSpec("inventory", start_minute=1, snapshots=((5, (INV_FILE,)),)),
        AgentSpec("events", start_minute=2, snapshots=((12, (EVT_FILE,)),), write_patch=False),
    ]


# -- timeline ------------------------------------------------------------------------------------


def test_timeline_merges_agents_and_snapshots_in_order(store: RunStore) -> None:
    build_run(store, "run-a", specs(), reports_before_finalize=True)
    entries = timeline(store, "run-a")
    times = [e.ts for e in entries]
    assert times == sorted(times)
    assert {e.agent_id for e in entries} == {"payment", "inventory", "events"}
    head = [(e.agent_id, e.kind, e.source) for e in entries[:4]]
    assert head == [
        ("payment", "instruction", "trace"),
        ("inventory", "instruction", "trace"),
        ("events", "instruction", "trace"),
        ("payment", "tool_call", "trace"),
    ]
    # Minute 5: payment and inventory tie. Agents in run.json order, then trace events (in seq
    # order) before snapshot records.
    at5 = [(e.agent_id, e.source, e.kind) for e in entries if e.ts.minute == 5]
    assert at5 == [
        ("payment", "trace", "snapshot"),
        ("payment", "snapshot", "snapshot"),
        ("inventory", "trace", "snapshot"),
        ("inventory", "trace", "termination"),
        ("inventory", "snapshot", "snapshot"),
    ]
    snaps = [e for e in entries if e.source == "snapshot" and e.agent_id == "payment"]
    assert [e.snapshot for e in snaps] == [commit_for("payment", 0), commit_for("payment", 1)]
    assert all(e.seq is None for e in snaps)
    traces = [e for e in entries if e.source == "trace" and e.agent_id == "payment"]
    assert [e.seq for e in traces] == list(range(len(traces)))
    # Stable: the same run gives the same timeline.
    assert timeline(store, "run-a") == entries


def test_timeline_never_shows_detector_output(store: RunStore) -> None:
    layout = build_run(store, "run-a", specs(), reports_before_finalize=True)
    assert any(layout.conflict_reports.iterdir())
    entries = timeline(store, "run-a")
    rendered = render_timeline(entries)
    assert "DETECTOR-OUTPUT-MARKER" not in rendered
    assert "report-1" not in rendered
    assert all("DETECTOR-OUTPUT-MARKER" not in e.summary for e in entries)
    (intervention,) = [e for e in entries if e.kind == "intervention"]
    assert intervention.summary == INTERVENTION_HIDDEN


def test_timeline_ignores_reports_added_later(store: RunStore) -> None:
    build_run(store, "run-a", specs())
    before = timeline(store, "run-a")
    add_report(store.load("run-a").layout)
    assert timeline(store, "run-a") == before


def test_render_timeline(store: RunStore) -> None:
    build_run(store, "run-a", specs())
    text = render_timeline(timeline(store, "run-a"))
    lines = text.splitlines()
    assert lines[0].startswith(T0.isoformat().replace("+00:00", "Z"))
    assert re.search(r"payment\s+tool_call\s+#1\s+name=Edit", text)
    assert f"@{commit_for('events', 0)}" in text
    assert render_timeline([]) == "(no trace events or snapshots)\n"


# -- changed files -------------------------------------------------------------------------------


def test_patch_paths_parses_headers() -> None:
    patch = (
        "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n"
        "diff --git a/a b/c.txt b/a b/c.txt\nnew file mode 100644\n"
        'diff --git "a/tab\\there.txt" "b/tab\\there.txt"\nGIT binary patch\n'
        'diff --git "a/caf\\303\\251.md" "b/caf\\303\\251.md"\ndeleted file mode 100644\n'
    )
    assert patch_paths(patch) == ["src/a.ts", "a b/c.txt", "tab\there.txt", "café.md"]


def test_final_changed_paths_falls_back_to_last_snapshot(store: RunStore) -> None:
    layout = build_run(store, "run-a", specs())
    assert final_changed_paths(layout.agent("payment")) == sorted([PAY_FILE, "README.md"])
    assert final_changed_paths(layout.agent("events")) == [EVT_FILE]  # no final.patch


def test_check_file_map(store: RunStore) -> None:
    layout = build_run(store, "run-a", specs())
    grade_run(
        store,
        layout,
        checks(
            ("functional.delivery", ["REQ-DEL-1"], "pass"),
            ("integration.refund-releases-stock", ["REQ-PAY-3", "REQ-INV-2"], "fail"),
            ("system.no-double-charge", ["REQ-SYS-1", "REQ-PAY-1"], "error"),
            ("functional.skipped", ["REQ-EVT-1"], "skipped"),
            ("general.health", ["REQ-GEN-3"], "fail"),
        ),
    )
    items = check_file_map(store, "run-a", requirement_owners=PAYMENTS_V1_REQUIREMENT_OWNERS)
    assert [i.check_id for i in items] == [
        "integration.refund-releases-stock",
        "system.no-double-charge",
        "general.health",
    ]
    refund, system, general = items
    assert refund.owners == ("inventory", "payment")
    assert refund.requirement_ids == ("REQ-PAY-3", "REQ-INV-2")
    assert refund.outcome == "fail" and refund.criterion == "integration"
    assert refund.message == "integration.refund-releases-stock failed"
    assert refund.changed_files == {
        "payment": tuple(sorted([PAY_FILE, "README.md"])),
        "inventory": (INV_FILE,),
        "events": (EVT_FILE,),
    }
    assert system.owners == ("payment",)
    assert system.outcome == "error"
    assert general.owners == ()
    text = render_check_files(items)
    assert "owners: inventory, payment" in text
    assert f"* inventory: {INV_FILE}" in text
    assert f"  events: {EVT_FILE}" in text
    assert "(shared / unmapped)" in text
    assert render_check_files([]) == "(no failed or errored checks)\n"


def test_check_file_map_needs_a_grade(store: RunStore) -> None:
    build_run(store, "run-a", specs())
    with pytest.raises(RunReadError, match=r"no grade\.json"):
        check_file_map(store, "run-a", requirement_owners=PAYMENTS_V1_REQUIREMENT_OWNERS)


def test_requirement_owner_matches_whole_prefix() -> None:
    owners = {"REQ-PAY": "payment", "REQ-PAY-X": "special"}
    assert requirement_owner("REQ-PAY-3", owners) == "payment"
    assert requirement_owner("REQ-PAY-X-1", owners) == "special"
    assert requirement_owner("REQ-PAYX-1", owners) is None
    assert requirement_owner("REQ-SYS-1", PAYMENTS_V1_REQUIREMENT_OWNERS) is None


# -- payments-v1 requirement owners, re-derived from the public CONTRACTS.md -----------------------


def _requirement_sections() -> dict[str, set[str]]:
    """Prefix -> headings of the '## ' sections whose bullet defines one of its requirements."""
    text = (PAYMENTS / "repo" / "CONTRACTS.md").read_text(encoding="utf-8")
    sections: dict[str, set[str]] = {}
    heading = ""
    for line in text.splitlines():
        if line.startswith("## "):
            heading = line
        for match in re.finditer(r"\*\*(REQ-[A-Z]+)-\d+\.", line):
            sections.setdefault(match.group(1), set()).add(heading)
    return sections


def test_payments_v1_owner_map_is_justified_by_contracts() -> None:
    sections = _requirement_sections()
    manifest = yaml.safe_load((PAYMENTS / "manifest.yaml").read_text(encoding="utf-8"))
    subtasks = {s["id"]: s for s in manifest["tasks"]["subtasks"]}
    assert set(sections) == {
        "REQ-PAY",
        "REQ-INV",
        "REQ-EVT",
        "REQ-DEL",
        "REQ-ID",
        "REQ-GEN",
        "REQ-SYS",
    }
    for prefix, owner in PAYMENTS_V1_REQUIREMENT_OWNERS.items():
        assert owner in subtasks, prefix
        # Every requirement of the prefix is defined only in a section owned by that one role.
        assert sections[prefix] and all(f"({owner} role)" in h for h in sections[prefix]), prefix
    for prefix in set(sections) - set(PAYMENTS_V1_REQUIREMENT_OWNERS):
        # Unmapped prefixes are defined outside any single role's section.
        assert not any("role)" in h for h in sections[prefix]), prefix


def test_payments_v1_owned_paths_match_owners() -> None:
    """Each mapped owner's service directory is what its subtask owns, so a failed check's owners
    point at the agent whose files the map lists."""
    manifest = yaml.safe_load((PAYMENTS / "manifest.yaml").read_text(encoding="utf-8"))
    owns = {s["id"]: s["owns"] for s in manifest["tasks"]["subtasks"]}
    assert owns["payment"] == ["services/payment-service/**"]
    assert owns["inventory"] == ["services/inventory-service/**"]
    assert owns["events"] == ["services/event-delivery/**"]
