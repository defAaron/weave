"""Build small synthetic runs with :class:`RunStore` for the labeling and timeline tests.

Every run is marked ``synthetic``: scripted files, not a model, and never a result. Agents and
their traces, snapshots and final patches are written by hand before the run is finalized.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from weave_contracts.models import RunManifest
from weave_contracts.schemas import schema_dir, validate
from weave_core.layout import RunLayout
from weave_core.runstore import RunStore

EXAMPLES = schema_dir().parent / "examples" / "valid"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ENDED = T0 + timedelta(hours=1)


@dataclass
class AgentSpec:
    agent_id: str
    termination: str = "completed"
    detail: str | None = None
    # (minute offset, files differing from base) per snapshot; the last is final.
    snapshots: Sequence[tuple[int, Sequence[str]]] = ((10, ()),)
    start_minute: int = 0
    write_patch: bool = True
    extra_events: Sequence[tuple[int, str, Mapping[str, Any]]] = field(default_factory=tuple)
    """(minute offset, kind, payload) for additional trace events."""


def commit_for(agent_id: str, seq: int) -> str:
    return hashlib.sha1(f"{agent_id}/{seq}".encode()).hexdigest()


def _ts(minute: int) -> str:
    return (T0 + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")


def manifest(run_id: str, agents: Sequence[str]) -> RunManifest:
    data = json.loads((EXAMPLES / "run-manifest.json").read_text())
    template = data["agents"][0]
    data["run_id"] = run_id
    data["synthetic"] = True
    data["agents"] = [{**template, "agent_id": a, "role": a} for a in agents]
    return RunManifest.model_validate(data)


def patch_text(paths: Sequence[str]) -> str:
    out = []
    for p in paths:
        out.append(
            f"diff --git a/{p} b/{p}\nindex {'0' * 40}..{'1' * 40} 100644\n"
            f"--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-old\n+new\n"
        )
    return "".join(out)


def _write_agent(layout: RunLayout, run_id: str, spec: AgentSpec) -> None:
    agent = layout.agent(spec.agent_id)
    events: list[tuple[int, str, dict[str, Any]]] = [
        (spec.start_minute, "instruction", {"text": f"implement {spec.agent_id}"}),
        *((m, k, dict(p)) for m, k, p in spec.extra_events),
    ]
    snap_lines = []
    for seq, (minute, files) in enumerate(spec.snapshots):
        commit = commit_for(spec.agent_id, seq)
        snap_lines.append(
            json.dumps(
                {"seq": seq, "ts": _ts(minute), "commit": commit, "files_changed": len(files)},
                sort_keys=True,
            )
        )
        final = seq == len(spec.snapshots) - 1
        events.append(
            (
                minute,
                "snapshot",
                {"seq": seq, "commit": commit, "files_changed": list(files), "final": final},
            )
        )
    last_minute = max([m for m, _, _ in events] + [spec.start_minute])
    events.append((last_minute, "termination", {"reason": spec.termination, "detail": spec.detail}))
    events.sort(key=lambda e: e[0])
    lines = []
    for seq, (minute, kind, payload) in enumerate(events):
        record = {
            "schema_version": "1",
            "run_id": run_id,
            "agent_id": spec.agent_id,
            "seq": seq,
            "ts": _ts(minute),
            "kind": kind,
            "source": "harness",
            "payload": payload,
            "unavailable": [],
        }
        validate("trace-event", record)
        lines.append(json.dumps(record, sort_keys=True))
    agent.trace.write_text("\n".join(lines) + "\n", encoding="utf-8")
    agent.snapshots.write_text("".join(f"{line}\n" for line in snap_lines), encoding="utf-8")
    if spec.write_patch and spec.snapshots:
        agent.final_patch.write_text(patch_text(spec.snapshots[-1][1]), encoding="utf-8")


def build_run(
    store: RunStore,
    run_id: str,
    agents: Sequence[AgentSpec],
    *,
    reports_before_finalize: bool = False,
) -> RunLayout:
    layout = store.create(manifest(run_id, [a.agent_id for a in agents]))
    for spec in agents:
        _write_agent(layout, run_id, spec)
        store.record_termination(layout, spec.agent_id, spec.termination, spec.detail)  # type: ignore[arg-type]
    if reports_before_finalize:
        add_report(layout)
    store.finalize(layout, "completed", ENDED)
    return layout


def add_report(layout: RunLayout) -> Path:
    """A stand-in conflict report file. Its contents are a marker the tests look for."""
    reports = layout.conflict_reports
    if layout.root.joinpath("coordination").exists():
        os.chmod(layout.root / "coordination", 0o755)
    reports.mkdir(parents=True, exist_ok=True)
    os.chmod(reports, 0o755)
    path = reports / "report-1.json"
    path.write_text(json.dumps({"marker": "DETECTOR-OUTPUT-MARKER"}) + "\n", encoding="utf-8")
    return path


def checks(*items: tuple[str, Sequence[str], str]) -> list[dict[str, Any]]:
    return [
        {
            "id": cid,
            "criterion": cid.split(".")[0],
            "requirement_ids": list(reqs),
            "outcome": outcome,
            "seeds": [1],
            "duration_s": 1.0,
            "message": None if outcome == "pass" else f"{cid} {outcome}ed",
        }
        for cid, reqs, outcome in items
    ]


def grade_run(store: RunStore, layout: RunLayout, check_items: list[dict[str, Any]]) -> None:
    data: dict[str, Any] = json.loads((EXAMPLES / "grade-result.json").read_text())
    data["run_id"] = layout.run_id
    data["checks"] = check_items
    store.write_grade(layout, data)


def restore_writable(root: Path) -> None:
    if not root.exists():
        return
    os.chmod(root, stat.S_IMODE(root.stat().st_mode) | stat.S_IWUSR)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath) / name
            if not p.is_symlink():
                os.chmod(p, stat.S_IMODE(p.stat().st_mode) | stat.S_IWUSR)
