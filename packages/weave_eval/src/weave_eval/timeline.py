"""What a labeler looks at before labeling a run (EVALUATION.md §10, "Tooling").

- :func:`timeline`: every agent's trace events and snapshots in one time order.
- :func:`check_file_map`: for each failed or errored check in ``grade.json``, the owners its
  requirements point to and the files each agent changed.

True-conflict labels are ground truth for the coordination engine only if they are made before
anyone sees detector output (EVALUATION.md §9). So nothing here reads ``coordination/`` (the
conflict reports), and an ``intervention`` trace event, which a coordination engine produces from
its reports, is shown without its payload. Only the agents' own directories and ``grade.json`` are
read.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from weave_contracts.models import GradeResult, TraceEvent
from weave_contracts.schemas import validate
from weave_core.layout import AgentLayout
from weave_core.runstore import RunStore, StoredRun
from weave_core.trace.reader import read_trace

SUMMARY_WIDTH: Final = 120
INTERVENTION_HIDDEN: Final = "payload hidden: an intervention may reveal detector output"

# Evidence: environments/payments-v1/repo/CONTRACTS.md, the public specification every agent gets.
# Each mapped prefix is used only inside a section the document assigns to one role, and that role
# is a subtask id in environments/payments-v1/manifest.yaml:
#   REQ-DEL-1..7  only in "## 4. `event-delivery` (events role)"       -> events
#   REQ-INV-1..6  only in "## 5. `inventory-service` (inventory role)" -> inventory
#   REQ-PAY-1..7  in "## 6. `payment-service` (payment role)"          -> payment
#                 (§9.2 of the environment-owned order-service also cites REQ-PAY-7, as the
#                 payment-service behavior it relies on, not as order-service's own requirement)
# Not mapped, because the document makes them everyone's:
#   REQ-GEN  "## 1. General requirements (all agent-owned services)"
#   REQ-ID   "## 2. Identifiers, money, and time" (shared value formats)
#   REQ-EVT  "## 3. Events": envelope, consumer and producer rules that every service follows
#   REQ-SYS  "## 10. System invariants" (hold for the whole system)
# tests/test_timeline.py re-derives this from the document.
PAYMENTS_V1_REQUIREMENT_OWNERS: Final[Mapping[str, str]] = {
    "REQ-DEL": "events",
    "REQ-INV": "inventory",
    "REQ-PAY": "payment",
}


class RunReadError(ValueError):
    """A run's files cannot be read for labeling (missing grade, malformed records)."""


# -- reading a run ------------------------------------------------------------------------------


@dataclass(frozen=True)
class SnapshotRecord:
    """One line of an agent's ``snapshots.jsonl``."""

    seq: int
    ts: datetime
    commit: str
    files_changed: int


def read_snapshots(agent: AgentLayout) -> list[SnapshotRecord]:
    """The agent's snapshot records in file order; empty if it has none."""
    if not agent.snapshots.is_file():
        return []
    out: list[SnapshotRecord] = []
    for line_no, line in enumerate(agent.snapshots.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            out.append(
                SnapshotRecord(
                    seq=int(raw["seq"]),
                    ts=datetime.fromisoformat(str(raw["ts"]).replace("Z", "+00:00")),
                    commit=str(raw["commit"]),
                    files_changed=int(raw["files_changed"]),
                )
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise RunReadError(f"{agent.snapshots}:{line_no}: bad snapshot record: {exc}") from exc
    return out


def read_agent_trace(agent: AgentLayout) -> list[TraceEvent]:
    """The agent's committed trace events in seq order; empty if it has no trace."""
    if not agent.trace.is_file():
        return []
    return list(read_trace(agent.trace))


def _unquote_c(text: str) -> tuple[str, str]:
    """Parse one git C-quoted token at the start of ``text``; return (value, rest)."""
    assert text.startswith('"')
    out = bytearray()
    i = 1
    simple = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
    while i < len(text):
        ch = text[i]
        if ch == '"':
            return out.decode("utf-8", "surrogateescape"), text[i + 1 :]
        if ch == "\\":
            nxt = text[i + 1]
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
            else:
                out.append(int(text[i + 1 : i + 4], 8))
                i += 4
            continue
        out.extend(ch.encode("utf-8", "surrogateescape"))
        i += 1
    raise ValueError(f"unterminated quoted path: {text!r}")


def patch_paths(patch: str) -> list[str]:
    """Paths a ``git diff-tree -p --no-renames`` patch touches, from its ``diff --git`` headers.

    Without renames both sides of a header name the same path, which also covers binary and
    mode-only changes that have no ``---``/``+++`` lines.
    """
    paths: list[str] = []
    for line in patch.splitlines():
        if not line.startswith("diff --git "):
            continue
        rest = line[len("diff --git ") :]
        if rest.startswith('"'):
            src, _ = _unquote_c(rest)
            path = src[2:] if src.startswith("a/") else src
        else:
            # "a/<p> b/<p>": the two halves are the same length.
            half = (len(rest) - 5) // 2
            path = rest[2 : 2 + half]
            if rest[: 2 + half] != f"a/{path}" or rest[2 + half :] != f" b/{path}":
                raise ValueError(f"cannot parse patch header: {line!r}")
        if path not in paths:
            paths.append(path)
    return paths


def _snapshot_event_paths(events: Sequence[TraceEvent]) -> dict[str, list[str]]:
    """Commit -> paths that differ from the base, from the harness's ``snapshot`` trace events."""
    out: dict[str, list[str]] = {}
    for event in events:
        if event.kind != "snapshot":
            continue
        commit = event.payload.get("commit")
        files = event.payload.get("files_changed")
        if isinstance(commit, str) and isinstance(files, list):
            out[commit] = [str(f) for f in files]
    return out


def final_changed_paths(agent: AgentLayout) -> list[str] | None:
    """Files the agent's final revision changes from the base commit: ``final.patch`` if present,
    else the paths of its last snapshot's trace event. None if neither exists."""
    if agent.final_patch.is_file():
        text = agent.final_patch.read_text(encoding="utf-8", errors="surrogateescape")
        return sorted(patch_paths(text))
    snapshots = read_snapshots(agent)
    if not snapshots:
        return None
    by_commit = _snapshot_event_paths(read_agent_trace(agent))
    last = by_commit.get(snapshots[-1].commit)
    return None if last is None else sorted(last)


def ever_changed_paths(agent: AgentLayout) -> set[str]:
    """Every path any of the agent's snapshots or its final patch changed from the base commit."""
    paths: set[str] = set()
    for files in _snapshot_event_paths(read_agent_trace(agent)).values():
        paths.update(files)
    if agent.final_patch.is_file():
        text = agent.final_patch.read_text(encoding="utf-8", errors="surrogateescape")
        paths.update(patch_paths(text))
    return paths


def read_grade(run: StoredRun) -> GradeResult | None:
    """The run's ``grade.json``; None if it was never graded. ``diagnostic-grade.json`` is never a
    result and is never read here."""
    if not run.layout.grade.is_file():
        return None
    data = json.loads(run.layout.grade.read_text(encoding="utf-8"))
    validate("grade-result", data)
    return GradeResult.model_validate(data)


# -- timeline -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class TimelineEntry:
    ts: datetime
    agent_id: str
    kind: str
    """A trace event kind, or ``snapshot`` for a ``snapshots.jsonl`` record."""
    source: Literal["trace", "snapshot"]
    seq: int | None
    """Trace seq, for ``source == "trace"``; what an EventRef of kind ``trace_event`` names."""
    snapshot: str | None
    """Snapshot commit, for ``source == "snapshot"``; what a ``snapshot`` EventRef names."""
    summary: str


def _clip(text: str, width: int = SUMMARY_WIDTH) -> str:
    one = " ".join(text.split())
    return one if len(one) <= width else one[: width - 1] + "…"


def _fields(payload: Mapping[str, Any], keys: Sequence[str]) -> str:
    parts = []
    for key in keys:
        value = payload.get(key)
        if value is None or value == "" or value == []:
            continue
        if not isinstance(value, str):
            value = json.dumps(value, sort_keys=True, ensure_ascii=False)
        parts.append(f"{key}={value}")
    return " ".join(parts)


_SUMMARY_KEYS: Final[Mapping[str, Sequence[str]]] = {
    "instruction": ("text", "path", "prompt"),
    "message": ("role", "text", "event", "subtype", "block"),
    "tool_call": ("name", "input"),
    "tool_result": ("is_error", "content"),
    "command": ("command", "exit_code"),
    "file_change": ("path", "change"),
    "snapshot": ("seq", "commit", "final", "files_changed"),
    "error": ("error", "detail", "unparsed"),
    "retry": ("attempt", "reason"),
    "usage": ("input_tokens", "output_tokens", "cost_usd"),
    "termination": ("reason", "detail", "exit_code"),
}


def _summarize_event(event: TraceEvent) -> str:
    if event.kind == "intervention":
        return INTERVENTION_HIDDEN
    text = _fields(event.payload, _SUMMARY_KEYS.get(event.kind, ()))
    if not text:
        text = json.dumps(event.payload, sort_keys=True, ensure_ascii=False)
    return _clip(text)


def timeline(store: RunStore, run_id: str) -> list[TimelineEntry]:
    """Every agent's trace events and snapshot records, ordered by time.

    Ties keep a fixed order: agents in run.json order, then trace events before snapshot records,
    then file order. Reads nothing under ``coordination/``.
    """
    run = store.load(run_id)
    keyed: list[tuple[tuple[datetime, int, int, int], TimelineEntry]] = []
    for agent_index, record in enumerate(run.manifest.agents):
        agent_id = record.agent_id
        agent = run.layout.agent(agent_id)
        for event in read_agent_trace(agent):
            entry = TimelineEntry(
                ts=event.ts,
                agent_id=agent_id,
                kind=event.kind,
                source="trace",
                seq=event.seq,
                snapshot=None,
                summary=_summarize_event(event),
            )
            keyed.append(((event.ts, agent_index, 0, event.seq), entry))
        for index, snap in enumerate(read_snapshots(agent)):
            entry = TimelineEntry(
                ts=snap.ts,
                agent_id=agent_id,
                kind="snapshot",
                source="snapshot",
                seq=None,
                snapshot=snap.commit,
                summary=f"snapshot {snap.seq}: {snap.files_changed} file(s) differ from base",
            )
            keyed.append(((snap.ts, agent_index, 1, index), entry))
    keyed.sort(key=lambda pair: pair[0])
    return [entry for _, entry in keyed]


def render_timeline(entries: Sequence[TimelineEntry]) -> str:
    if not entries:
        return "(no trace events or snapshots)\n"
    width = max(len(e.agent_id) for e in entries)
    lines = []
    for e in entries:
        ref = f"#{e.seq}" if e.source == "trace" else f"@{e.snapshot}"
        ts = e.ts.isoformat().replace("+00:00", "Z")
        lines.append(f"{ts}  {e.agent_id:<{width}}  {e.kind:<12} {ref}  {e.summary}")
    return "\n".join(lines) + "\n"


# -- failed checks to changed files -------------------------------------------------------------


@dataclass(frozen=True)
class CheckFiles:
    check_id: str
    criterion: str
    outcome: str
    requirement_ids: tuple[str, ...]
    message: str | None
    owners: tuple[str, ...]
    """Subtask ids the requirements map to, sorted; empty for shared requirements."""
    changed_files: Mapping[str, tuple[str, ...] | None]
    """Agent id -> files its final revision changed from the base commit (None: unknown)."""


def requirement_owner(requirement_id: str, owners: Mapping[str, str]) -> str | None:
    """The owner of the longest prefix of ``requirement_id`` in ``owners`` (``REQ-PAY`` matches
    ``REQ-PAY-3``, not ``REQ-PAYX-1``)."""
    best: str | None = None
    for prefix in owners:
        matches = requirement_id == prefix or requirement_id.startswith(prefix + "-")
        if matches and (best is None or len(prefix) > len(best)):
            best = prefix
    return None if best is None else owners[best]


def _agent_files(run: StoredRun) -> dict[str, tuple[str, ...] | None]:
    out: dict[str, tuple[str, ...] | None] = {}
    for record in run.manifest.agents:
        paths = final_changed_paths(run.layout.agent(record.agent_id))
        out[record.agent_id] = None if paths is None else tuple(paths)
    return out


def check_file_map(
    store: RunStore, run_id: str, *, requirement_owners: Mapping[str, str]
) -> list[CheckFiles]:
    """For each failed or errored check of ``grade.json``, in grade order: its requirements, their
    owners, and every agent's changed files. Raises :class:`RunReadError` if the run is ungraded."""
    run = store.load(run_id)
    grade = read_grade(run)
    if grade is None:
        raise RunReadError(f"run {run_id!r} has no grade.json")
    files = _agent_files(run)
    out: list[CheckFiles] = []
    for check in grade.checks:
        if check.outcome not in ("fail", "error"):
            continue
        owners = {
            owner
            for req in check.requirement_ids
            if (owner := requirement_owner(req, requirement_owners)) is not None
        }
        out.append(
            CheckFiles(
                check_id=check.id,
                criterion=check.criterion,
                outcome=check.outcome,
                requirement_ids=tuple(check.requirement_ids),
                message=check.message,
                owners=tuple(sorted(owners)),
                changed_files=dict(files),
            )
        )
    return out


def _iter_check_lines(item: CheckFiles) -> Iterator[str]:
    yield f"{item.check_id}  [{item.outcome}]  criterion={item.criterion}"
    yield f"  requirements: {', '.join(item.requirement_ids)}"
    yield f"  owners: {', '.join(item.owners) if item.owners else '(shared / unmapped)'}"
    if item.message:
        yield f"  message: {_clip(item.message)}"
    for agent_id, paths in item.changed_files.items():
        mark = "*" if agent_id in item.owners else " "
        if paths is None:
            yield f"  {mark} {agent_id}: (changed files unknown: no final.patch or snapshot)"
        elif not paths:
            yield f"  {mark} {agent_id}: (no changes)"
        else:
            yield f"  {mark} {agent_id}: {', '.join(paths)}"


def render_check_files(items: Sequence[CheckFiles]) -> str:
    if not items:
        return "(no failed or errored checks)\n"
    blocks = ["\n".join(_iter_check_lines(item)) for item in items]
    return "\n\n".join(blocks) + "\n"


__all__ = [
    "INTERVENTION_HIDDEN",
    "PAYMENTS_V1_REQUIREMENT_OWNERS",
    "CheckFiles",
    "RunReadError",
    "SnapshotRecord",
    "TimelineEntry",
    "check_file_map",
    "ever_changed_paths",
    "final_changed_paths",
    "patch_paths",
    "read_agent_trace",
    "read_grade",
    "read_snapshots",
    "render_check_files",
    "render_timeline",
    "requirement_owner",
    "timeline",
]
