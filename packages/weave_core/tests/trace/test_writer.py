from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.schemas import ContractValidationError
from weave_core.trace import (
    JsonlTraceWriter,
    TraceClosedError,
    TraceFormatError,
    TraceWriter,
    read_trace,
)

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def ticking_clock(start: datetime = T0) -> Iterator[datetime]:
    i = 0
    while True:
        yield start + timedelta(seconds=i)
        i += 1


def make_writer(path: Path, **kwargs: Any) -> JsonlTraceWriter:
    clock = ticking_clock()
    return JsonlTraceWriter(path, "run-1", "payment", clock=lambda: next(clock), **kwargs)


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_satisfies_protocol(tmp_path: Path) -> None:
    writer: TraceWriter = make_writer(tmp_path / "t.jsonl")
    writer.close()


def test_seq_monotonic_and_gap_free(tmp_path: Path) -> None:
    path = tmp_path / "agents" / "payment" / "trace.jsonl"
    with make_writer(path) as writer:
        events = [writer.append("message", {"i": i}, source="provider_native") for i in range(5)]
    assert [e.seq for e in events] == [0, 1, 2, 3, 4]
    recorded = lines(path)
    assert [r["seq"] for r in recorded] == [0, 1, 2, 3, 4]
    assert recorded[0]["ts"] == "2026-01-01T12:00:00.000000Z"
    assert recorded[0] == {
        "schema_version": "1",
        "run_id": "run-1",
        "agent_id": "payment",
        "seq": 0,
        "ts": "2026-01-01T12:00:00.000000Z",
        "kind": "message",
        "source": "provider_native",
        "payload": {"i": 0},
        "unavailable": [],
    }
    assert [e.seq for e in read_trace(path)] == [0, 1, 2, 3, 4]


def test_timestamps_are_converted_to_utc(tmp_path: Path) -> None:
    plus2 = timezone(timedelta(hours=2))
    with JsonlTraceWriter(
        tmp_path / "t.jsonl", "r", "a", clock=lambda: datetime(2026, 1, 1, 14, tzinfo=plus2)
    ) as writer:
        event = writer.append("message", {}, source="harness")
    assert event.ts == T0
    assert lines(tmp_path / "t.jsonl")[0]["ts"] == "2026-01-01T12:00:00.000000Z"


def test_naive_clock_rejected(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    naive = JsonlTraceWriter(path, "r", "a", clock=lambda: datetime(2026, 1, 1))
    with naive as writer, pytest.raises(ValueError, match="timezone-aware"):
        writer.append("message", {}, source="harness")
    assert path.read_bytes() == b""


def test_schema_rejects_bad_kind_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    with make_writer(path) as writer:
        with pytest.raises(ContractValidationError):
            writer.append("thought", {}, source="harness")  # type: ignore[arg-type]
        with pytest.raises(ContractValidationError):
            writer.append("message", {}, source="model")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="serializable"):
            writer.append("message", {"x": object()}, source="harness")
        with pytest.raises(ValueError, match="serializable"):
            writer.append("usage", {"cost_usd": float("nan")}, source="harness")
        with pytest.raises(TypeError):
            writer.append("usage", {}, source="harness", unavailable="cost_usd")
        assert path.read_bytes() == b""
        assert writer.append("message", {}, source="harness").seq == 0


def test_unavailable_deduplicated(tmp_path: Path) -> None:
    with make_writer(tmp_path / "t.jsonl") as writer:
        event = writer.append("usage", {}, source="derived", unavailable=["a", "b", "a"])
    assert event.unavailable == ["a", "b"]


def test_resume_after_partial_last_line(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    with make_writer(path) as writer:
        for i in range(3):
            writer.append("message", {"i": i}, source="provider_native")
    committed = path.read_bytes()
    partial = b'{"schema_version":"1","run_id":"run-1","agent_id":"pay'
    path.write_bytes(committed + partial)

    assert [e.seq for e in read_trace(path)] == [0, 1, 2]
    with pytest.raises(TraceFormatError, match="partial"):
        list(read_trace(path, allow_partial_tail=False))

    with make_writer(path) as writer:
        assert writer.recovered_bytes == len(partial)
        assert path.read_bytes() == committed
        assert writer.next_seq == 3
        assert writer.append("message", {"i": 3}, source="provider_native").seq == 3
    assert [e.seq for e in read_trace(path, allow_partial_tail=False)] == [0, 1, 2, 3]


def test_resume_rejects_foreign_or_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    with make_writer(path) as writer:
        writer.append("message", {}, source="harness")
    with pytest.raises(ValueError, match="belongs to run"):
        JsonlTraceWriter(path, "run-2", "payment")

    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_bytes(path.read_bytes() + b"not json\n")
    with pytest.raises(TraceFormatError, match=":2: invalid JSON"):
        JsonlTraceWriter(corrupt, "run-1", "payment")

    gap = tmp_path / "gap.jsonl"
    record = lines(path)[0]
    gap.write_text(json.dumps(record) + "\n" + json.dumps({**record, "seq": 2}) + "\n")
    with pytest.raises(TraceFormatError, match="seq 2 != expected 1"):
        list(read_trace(gap))


def test_close_idempotent_and_append_after_close(tmp_path: Path) -> None:
    writer = make_writer(tmp_path / "t.jsonl", fsync=False)
    writer.append("message", {}, source="harness")
    writer.close()
    writer.close()
    with pytest.raises(TraceClosedError):
        writer.append("message", {}, source="harness")


def test_concurrent_appends_unique_gap_free(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    threads_n, per_thread = 8, 50
    barrier = threading.Barrier(threads_n)
    with JsonlTraceWriter(path, "run-1", "payment", fsync=False) as writer:

        def work(tid: int) -> None:
            barrier.wait()
            for i in range(per_thread):
                writer.append("message", {"tid": tid, "i": i}, source="harness")

        threads = [threading.Thread(target=work, args=(t,)) for t in range(threads_n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    events = list(read_trace(path, allow_partial_tail=False))
    assert [e.seq for e in events] == list(range(threads_n * per_thread))
    for tid in range(threads_n):
        mine = [e.payload["i"] for e in events if e.payload["tid"] == tid]
        assert mine == list(range(per_thread))
