from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest

from weave_core.adapters.base import AgentLaunchSpec, LaunchCommand, ParsedEvent
from weave_core.adapters.scripted import AGENT_SCRIPT, ScriptedAdapter
from weave_core.capabilities import Capability, CapabilityEntry, CapabilityMatrix, Status
from weave_core.layout import RunLayout
from weave_core.trace import TraceRecorder, normalize_event, read_trace, summarize

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def clock() -> Iterator[datetime]:
    i = 0
    while True:
        yield T0 + timedelta(seconds=i)
        i += 1


def matrix(**overrides: Status) -> CapabilityMatrix:
    entries = {cap: CapabilityEntry(status=Status.VERIFIED) for cap in Capability}
    for name, status in overrides.items():
        entries[Capability(name)] = CapabilityEntry(status=status)
    return CapabilityMatrix(
        provider="fake", provider_version="0", verified_at=None, entries=entries
    )


class FakeAdapter:
    """Emits whatever ParsedEvents the test queues, regardless of the line."""

    name = "fake"

    def __init__(self, caps: CapabilityMatrix, events: list[ParsedEvent]) -> None:
        self._caps = caps
        self.events = events

    def capabilities(self) -> CapabilityMatrix:
        return self._caps

    def build_command(self, spec: AgentLaunchSpec) -> LaunchCommand:
        return LaunchCommand(argv=["true"])

    def parse_line(self, line: str) -> list[ParsedEvent]:
        if line == "boom":
            raise RuntimeError("adapter bug")
        return list(self.events)


def open_recorder(
    tmp_path: Path, adapter: ScriptedAdapter | FakeAdapter, **kwargs: CapabilityMatrix
) -> tuple[TraceRecorder, Path, Path]:
    layout = RunLayout.for_run(tmp_path / "runs", "run-1").agent("payment")
    ticks = clock()
    recorder = TraceRecorder.open(
        layout,
        run_id="run-1",
        agent_id="payment",
        adapter=adapter,
        clock=lambda: next(ticks),
        fsync=False,
        **kwargs,
    )
    return recorder, layout.trace, layout.stdout


def run_scripted(tmp_path: Path) -> str:
    program = {
        "steps": [
            {"message": "hi"},
            {"usage": {"input_tokens": 10, "output_tokens": 5}},
            {"write": {"path": "out/a.txt", "content": "x"}},
            {"run": "cat out/a.txt"},
            {"usage": {"input_tokens": 7, "output_tokens": 3}},
        ]
    }
    work = tmp_path / "work"
    work.mkdir()
    (work / "program.json").write_text(json.dumps(program))
    proc = subprocess.run(
        [sys.executable, str(AGENT_SCRIPT), "program.json"],
        cwd=work,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def test_scripted_agent_recorded_end_to_end(tmp_path: Path) -> None:
    stdout = run_scripted(tmp_path)
    prompt = tmp_path / "work" / "program.json"
    recorder, trace, stdout_log = open_recorder(tmp_path, ScriptedAdapter())
    with recorder:
        recorder.record_instruction(prompt, recorded_path=PurePosixPath("/weave/input/p.json"))
        recorded = [
            r for line in stdout.splitlines(keepends=True) for r in recorder.record_line(line)
        ]
        recorder.record_snapshot(0, "a" * 40, ["out/a.txt"])
        recorder.record_termination("completed", 0)

    assert stdout_log.read_text() == stdout
    assert sum(r.parsed.usage_tokens or 0 for r in recorded) == 25
    events = list(read_trace(trace, allow_partial_tail=False))
    assert [(e.kind, e.source) for e in events] == [
        ("message", "harness"),  # capability notice: cost reporting unsupported
        ("instruction", "harness"),
        ("message", "provider_native"),
        ("usage", "provider_native"),
        ("tool_call", "provider_native"),
        ("tool_result", "provider_native"),
        ("tool_call", "provider_native"),
        ("tool_result", "provider_native"),
        ("usage", "provider_native"),
        ("message", "provider_native"),
        ("snapshot", "harness"),
        ("termination", "harness"),
    ]
    notice = events[0]
    assert notice.payload["capabilities"] == {"cost_reporting": "unsupported"}
    assert notice.unavailable == ["cost_usd"]
    usage = [e for e in events if e.kind == "usage"]
    assert all(e.unavailable == ["cost_usd"] and "cost_usd" not in e.payload for e in usage)
    assert usage[0].payload == {"input_tokens": 10, "output_tokens": 5}

    instruction = events[1].payload
    assert instruction == {
        "prompt_path": "/weave/input/p.json",
        "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
        "prompt_bytes": prompt.stat().st_size,
    }
    assert events[-2].payload == {"seq": 0, "commit": "a" * 40, "files_changed": ["out/a.txt"]}
    assert events[-1].payload == {"reason": "completed", "exit_code": 0}

    summary = summarize(trace)
    assert summary.events == 12
    assert summary.counts == {
        "message": 3,
        "instruction": 1,
        "usage": 2,
        "tool_call": 2,
        "tool_result": 2,
        "snapshot": 1,
        "termination": 1,
    }
    assert (summary.input_tokens, summary.output_tokens, summary.total_tokens) == (17, 8, 25)
    assert summary.tool_calls == 2
    assert summary.first_ts == T0
    assert summary.last_ts == T0 + timedelta(seconds=11)
    assert summary.unavailable == frozenset({"cost_usd"})


def test_unparseable_and_blank_lines(tmp_path: Path) -> None:
    recorder, trace, stdout_log = open_recorder(tmp_path, ScriptedAdapter())
    with recorder:
        assert recorder.record_line(b"\n") == []
        [bad] = recorder.record_line("not json\n")
    assert bad.event.kind == "error" and bad.event.source == "derived"
    assert stdout_log.read_bytes() == b"\nnot json\n"
    assert [e.kind for e in read_trace(trace)] == ["message", "error"]


def test_capability_matrix_drives_unavailable(tmp_path: Path) -> None:
    caps = matrix(
        tool_call_visibility=Status.UNVERIFIED,
        usage_reporting=Status.UNSUPPORTED,
        cost_reporting=Status.UNVERIFIED,
    )
    usage = ParsedEvent(
        kind="usage",
        payload={"input_tokens": 3, "output_tokens": 4, "cost_usd": 0.5},
        usage_tokens=7,
        cost_usd=0.5,
    )
    recorder, trace, _ = open_recorder(tmp_path, FakeAdapter(caps, [usage]))
    with recorder:
        recorder.record_line("anything")
        recorder.record_termination("killed", None)
    notice, recorded_usage, termination = list(read_trace(trace))
    assert notice.source == "harness"
    assert notice.payload["capabilities"] == {
        "tool_call_visibility": "unverified",
        "usage_reporting": "unsupported",
        "cost_reporting": "unverified",
    }
    assert set(notice.unavailable) == {"tool_calls", "input_tokens", "output_tokens", "cost_usd"}
    assert recorded_usage.payload == {}
    assert recorded_usage.unavailable == ["input_tokens", "output_tokens", "cost_usd"]
    assert termination.payload == {"reason": "killed"}
    assert termination.unavailable == ["exit_code"]

    summary = summarize(trace)
    assert summary.tool_calls is None
    assert summary.total_tokens is None and summary.input_tokens is None
    assert "tool_calls" in summary.unavailable


def test_all_verified_emits_no_notice_and_fills_reported_values(tmp_path: Path) -> None:
    usage = ParsedEvent(kind="usage", payload={"model": "m"}, usage_tokens=42, cost_usd=0.25)
    recorder, trace, _ = open_recorder(tmp_path, FakeAdapter(matrix(), [usage]))
    with recorder:
        recorder.record_line("x")
    [event] = list(read_trace(trace))
    assert event.payload == {"model": "m", "total_tokens": 42, "cost_usd": 0.25}
    assert event.unavailable == ["input_tokens", "output_tokens"]
    summary = summarize(trace)
    assert (summary.input_tokens, summary.output_tokens, summary.total_tokens) == (None, None, 42)
    assert summary.tool_calls == 0


def test_custom_matrix_overrides_adapter(tmp_path: Path) -> None:
    caps = matrix(cost_reporting=Status.VERIFIED)
    recorder, trace, _ = open_recorder(tmp_path, ScriptedAdapter(), capabilities=caps)
    with recorder:
        recorder.record_line('{"type": "usage", "input_tokens": 1, "output_tokens": 2}')
    [event] = list(read_trace(trace))
    # The scripted adapter itself marks cost_usd unavailable; the recorder keeps that mark.
    assert event.unavailable == ["cost_usd"]


def test_adapter_failures_become_derived_errors(tmp_path: Path) -> None:
    bad = ParsedEvent(kind="message", payload={"x": object()})
    recorder, trace, _ = open_recorder(tmp_path, FakeAdapter(matrix(), [bad]))
    with recorder:
        [crash] = recorder.record_line("boom")
        [invalid] = recorder.record_line("y")
    assert crash.event.payload["error"] == "adapter_exception"
    assert invalid.event.payload["error"] == "invalid_event"
    assert invalid.parsed is bad
    assert [(e.kind, e.source) for e in read_trace(trace)] == [("error", "derived")] * 2


def test_intervention_and_close(tmp_path: Path) -> None:
    recorder, _, _ = open_recorder(tmp_path, FakeAdapter(matrix(), []))
    event = recorder.record_intervention("iv-1", "inject", {"conflict": "c-1"})
    assert event.payload == {
        "intervention_id": "iv-1",
        "action": "inject",
        "detail": {"conflict": "c-1"},
    }
    recorder.close()
    recorder.close()
    with pytest.raises(RuntimeError):
        recorder.record_line("x")


def test_normalize_event_leaves_other_kinds_untouched() -> None:
    event = ParsedEvent(kind="tool_call", payload={"name": "shell"}, unavailable=("input",))
    assert normalize_event(event, matrix(cost_reporting=Status.UNSUPPORTED)) == (
        {"name": "shell"},
        ["input"],
    )
