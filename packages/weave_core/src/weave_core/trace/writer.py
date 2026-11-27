"""Append-only JSONL trace writer (``runs/<run_id>/agents/<agent_id>/trace.jsonl``).

Durability: each event is serialized, validated against the ``trace-event`` schema, and written as
one ``write`` of ``<json>\\n``, then flushed and (by default) ``fsync``ed. The trailing newline is
the commit marker, so a crash leaves at most one partial final line.

Resume: opening an existing file reads every committed line (validating schema, gap-free ``seq``
from 0, and matching run/agent ids; corruption raises :class:`TraceFormatError`), truncates a
partial final line if present (its byte count is exposed as ``recovered_bytes``), and continues
``seq`` after the last committed event.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO, Final

from weave_contracts.models import TraceEvent
from weave_core.adapters.base import EventKind, EventSource
from weave_core.trace.reader import iter_committed, parse_trace_record

SCHEMA_VERSION: Final = "1"

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_ts(value: datetime) -> str:
    """RFC 3339 UTC timestamp with microseconds and a ``Z`` suffix. Naive datetimes are rejected."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("trace clock must return timezone-aware datetimes")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


class TraceClosedError(RuntimeError):
    """Append on a closed (or broken) writer."""


class JsonlTraceWriter:
    """Thread-safe :class:`~weave_core.trace.base.TraceWriter` backed by a JSONL file."""

    def __init__(
        self,
        path: Path,
        run_id: str,
        agent_id: str,
        *,
        clock: Clock = utc_now,
        fsync: bool = True,
    ) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self.agent_id = agent_id
        self._clock = clock
        self._fsync = fsync
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._next_seq, self.recovered_bytes = self._recover()
        self._fh: BinaryIO | None = self.path.open("ab")

    def _recover(self) -> tuple[int, int]:
        if not self.path.exists():
            return 0, 0
        count = 0
        end = 0
        with self.path.open("rb") as fh:
            for event, offset in iter_committed(fh, str(self.path)):
                end = offset
                if (event.run_id, event.agent_id) != (self.run_id, self.agent_id):
                    raise ValueError(
                        f"{self.path} belongs to run {event.run_id!r} agent {event.agent_id!r}, "
                        f"not run {self.run_id!r} agent {self.agent_id!r}"
                    )
                count += 1
            size = os.fstat(fh.fileno()).st_size
        if size > end:
            with self.path.open("r+b") as fh:
                fh.truncate(end)
                fh.flush()
                os.fsync(fh.fileno())
        return count, size - end

    @property
    def next_seq(self) -> int:
        with self._lock:
            return self._next_seq

    def append(
        self,
        kind: EventKind,
        payload: Mapping[str, Any],
        *,
        source: EventSource,
        unavailable: Sequence[str] = (),
    ) -> TraceEvent:
        """Validate and durably append one event. Raises ``ValueError`` (``ContractValidationError``
        for schema violations) without writing anything if the event is invalid."""
        if isinstance(unavailable, str):
            raise TypeError("unavailable must be a sequence of field names, not a string")
        with self._lock:
            if self._fh is None:
                raise TraceClosedError(f"trace writer for {self.path} is closed")
            record = {
                "schema_version": SCHEMA_VERSION,
                "run_id": self.run_id,
                "agent_id": self.agent_id,
                "seq": self._next_seq,
                "ts": format_ts(self._clock()),
                "kind": kind,
                "source": source,
                "payload": dict(payload),
                "unavailable": list(dict.fromkeys(unavailable)),
            }
            try:
                line = json.dumps(record, allow_nan=False, separators=(",", ":"))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"trace event is not strict-JSON serializable: {exc}") from exc
            event = parse_trace_record(json.loads(line))
            data = (line + "\n").encode("utf-8")
            start = self._fh.tell()
            try:
                self._fh.write(data)
                self._fh.flush()
                if self._fsync:
                    os.fsync(self._fh.fileno())
            except BaseException:
                self._rollback(start)
                raise
            self._next_seq += 1
            return event

    def _rollback(self, offset: int) -> None:
        """Remove a partially written line; if that fails, refuse further appends."""
        fh = self._fh
        if fh is None:
            return
        try:
            fh.truncate(offset)
            fh.seek(offset)
        except OSError:
            self._fh = None
            fh.close()

    def close(self) -> None:
        with self._lock:
            fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            fh.flush()
            if self._fsync:
                os.fsync(fh.fileno())
        finally:
            fh.close()

    def __enter__(self) -> JsonlTraceWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
