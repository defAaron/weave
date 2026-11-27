"""Read and summarize ``trace.jsonl`` files.

File format: one ``TraceEvent`` JSON object per line, UTF-8, each line terminated by ``\\n``. The
trailing newline is the commit marker: a final segment without one is a partially written line
left by a crash, and readers ignore it (``read_trace``) or it is truncated on resume
(``JsonlTraceWriter``).
Any other malformed content (invalid JSON, schema violations, seq gaps, mixed run or agent ids) is
corruption and raises :class:`TraceFormatError`.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import ValidationError

from weave_contracts.models import TraceEvent
from weave_contracts.schemas import ContractValidationError, validate


class TraceFormatError(ValueError):
    """A committed trace line is malformed, out of sequence, or inconsistent with its file."""

    def __init__(self, where: str, line_no: int, message: str) -> None:
        self.where = where
        self.line_no = line_no
        super().__init__(f"{where}:{line_no}: {message}")


def parse_trace_record(record: Any) -> TraceEvent:
    """Validate one decoded JSON value against the ``trace-event`` schema and return the model."""
    validate("trace-event", record)
    return TraceEvent.model_validate(record)


def _parse_line(raw: bytes, where: str, line_no: int) -> TraceEvent:
    try:
        return parse_trace_record(json.loads(raw))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise TraceFormatError(where, line_no, f"invalid JSON: {exc}") from exc
    except (ContractValidationError, ValidationError) as exc:
        raise TraceFormatError(where, line_no, str(exc)) from exc


def iter_committed(fh: BinaryIO, where: str) -> Iterator[tuple[TraceEvent, int]]:
    """Yield ``(event, end_offset)`` for each committed line of an open binary trace file.

    ``end_offset`` is the byte offset just past that line's newline. Iteration stops silently at a
    partial final line (no newline). Raises :class:`TraceFormatError` on corruption.
    """
    offset = 0
    ids: tuple[str, str] | None = None
    for line_no, raw in enumerate(fh, start=1):
        if not raw.endswith(b"\n"):
            return
        offset += len(raw)
        event = _parse_line(raw, where, line_no)
        expected = line_no - 1
        if event.seq != expected:
            raise TraceFormatError(where, line_no, f"seq {event.seq} != expected {expected}")
        if ids is None:
            ids = (event.run_id, event.agent_id)
        elif (event.run_id, event.agent_id) != ids:
            raise TraceFormatError(
                where,
                line_no,
                f"run/agent id {(event.run_id, event.agent_id)} differs from first line {ids}",
            )
        yield event, offset


def read_trace(path: Path, *, allow_partial_tail: bool = True) -> Iterator[TraceEvent]:
    """Iterate the validated events of a trace file in ``seq`` order (streaming).

    A partial final line is ignored, or raises :class:`TraceFormatError` when
    ``allow_partial_tail`` is false.
    """
    where = str(path)
    with Path(path).open("rb") as fh:
        end = 0
        count = 0
        for event, offset in iter_committed(fh, where):
            end = offset
            count += 1
            yield event
        if not allow_partial_tail and os.fstat(fh.fileno()).st_size != end:
            raise TraceFormatError(where, count + 1, "partial final line (no trailing newline)")


@dataclass(frozen=True)
class TraceSummary:
    """Exact counts over one trace. Nothing is estimated; values not reported are ``None``."""

    events: int
    counts: dict[str, int]
    """Events per kind; kinds that never occur are absent."""
    input_tokens: int | None
    """Sum of integer ``input_tokens`` over usage events; None if no usage event reported it."""
    output_tokens: int | None
    """Sum of integer ``output_tokens`` over usage events; None if no usage event reported it."""
    total_tokens: int | None
    """Sum over usage events of ``total_tokens`` if present, else of the reported input and output
    tokens. None if no usage event reported any token field."""
    tool_calls: int | None
    """Number of ``tool_call`` events; None if the trace marks ``tool_calls`` unavailable (the
    provider's tool calls are not verified visible, so a count would be a lower bound at best)."""
    first_ts: datetime | None
    last_ts: datetime | None
    unavailable: frozenset[str]
    """Every field name any event listed as unavailable."""


def _int_field(payload: dict[str, Any], name: str) -> int | None:
    value = payload.get(name)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _add(total: int | None, value: int | None) -> int | None:
    if value is None:
        return total
    return value if total is None else total + value


def summarize(path: Path) -> TraceSummary:
    """Summarize a trace file. See :class:`TraceSummary` for the exact rules."""
    counts: Counter[str] = Counter()
    unavailable: set[str] = set()
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    for event in read_trace(path):
        counts[event.kind] += 1
        unavailable.update(event.unavailable)
        if first_ts is None:
            first_ts = event.ts
        last_ts = event.ts
        if event.kind != "usage":
            continue
        inp = _int_field(event.payload, "input_tokens")
        out = _int_field(event.payload, "output_tokens")
        input_tokens = _add(input_tokens, inp)
        output_tokens = _add(output_tokens, out)
        total = _int_field(event.payload, "total_tokens")
        if total is None and (inp is not None or out is not None):
            total = (inp or 0) + (out or 0)
        total_tokens = _add(total_tokens, total)
    return TraceSummary(
        events=sum(counts.values()),
        counts=dict(counts),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        tool_calls=None if "tool_calls" in unavailable else counts.get("tool_call", 0),
        first_ts=first_ts,
        last_ts=last_ts,
        unavailable=frozenset(unavailable),
    )
