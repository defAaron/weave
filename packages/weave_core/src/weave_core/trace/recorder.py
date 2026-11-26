"""Tie a provider adapter's output stream to a trace writer and the raw ``stdout.log``.

The harness feeds each stdout line to :meth:`TraceRecorder.record_line` (typically from a reader
thread) and records its own events (instruction, snapshot, intervention, termination) with
``source="harness"``, possibly from other threads. A single lock keeps the events of one line
contiguous. The first record of any kind is preceded by the capability notice from
:func:`~weave_core.trace.normalize.capability_notice`, if any telemetry capability is unverified.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from types import TracebackType
from typing import Any, BinaryIO

from weave_contracts.models import TraceEvent
from weave_core.adapters.base import EventKind, ParsedEvent, ProviderAdapter
from weave_core.budget.base import TerminationReason
from weave_core.capabilities import CapabilityMatrix
from weave_core.layout import AgentLayout
from weave_core.trace.base import TraceWriter
from weave_core.trace.normalize import capability_notice, normalize_event
from weave_core.trace.writer import Clock, JsonlTraceWriter, utc_now

UNPARSED_LIMIT = 2000


@dataclass(frozen=True)
class Recorded:
    """A parsed provider event and the trace event it was recorded as (for budget accounting)."""

    parsed: ParsedEvent
    event: TraceEvent


class TraceRecorder:
    def __init__(
        self,
        writer: TraceWriter,
        adapter: ProviderAdapter,
        stdout_path: Path,
        *,
        capabilities: CapabilityMatrix | None = None,
        fsync: bool = True,
    ) -> None:
        """``capabilities`` overrides ``adapter.capabilities()`` (e.g. the matrix stored with the
        run). The recorder owns ``writer``: :meth:`close` closes it."""
        self.writer = writer
        self.adapter = adapter
        self.capabilities = capabilities if capabilities is not None else adapter.capabilities()
        self._fsync = fsync
        self._lock = threading.RLock()
        self._started = False
        Path(stdout_path).parent.mkdir(parents=True, exist_ok=True)
        self._stdout: BinaryIO | None = Path(stdout_path).open("ab")  # noqa: SIM115

    @classmethod
    def open(
        cls,
        layout: AgentLayout,
        *,
        run_id: str,
        agent_id: str,
        adapter: ProviderAdapter,
        capabilities: CapabilityMatrix | None = None,
        clock: Clock = utc_now,
        fsync: bool = True,
    ) -> TraceRecorder:
        writer = JsonlTraceWriter(layout.trace, run_id, agent_id, clock=clock, fsync=fsync)
        return cls(writer, adapter, layout.stdout, capabilities=capabilities, fsync=fsync)

    def start(self) -> TraceEvent | None:
        """Emit the capability notice once. Called implicitly by every ``record_*`` method."""
        with self._lock:
            if self._started:
                return None
            self._started = True
            notice = capability_notice(self.capabilities)
            if notice is None:
                return None
            payload, unavailable = notice
            return self.writer.append("message", payload, source="harness", unavailable=unavailable)

    def record_line(self, raw_line: str | bytes) -> list[Recorded]:
        """Append the raw line to ``stdout.log`` and record each event the adapter parses from it.

        Blank lines are kept in ``stdout.log`` but not parsed. If the adapter raises, or produces an
        event the trace schema rejects, an ``error`` event with ``source="derived"`` is recorded
        instead so the stream is never silently dropped (the returned ``Recorded.parsed`` is still
        the adapter's event, so budget accounting sees it).
        """
        if isinstance(raw_line, bytes):
            raw = raw_line
            text = raw_line.decode("utf-8", errors="replace")
        else:
            raw = raw_line.encode("utf-8", errors="backslashreplace")
            text = raw_line
        if not raw.endswith(b"\n"):
            raw += b"\n"
        text = text.rstrip("\r\n")
        with self._lock:
            self.start()
            self._write_stdout(raw)
            if not text.strip():
                return []
            try:
                parsed = self.adapter.parse_line(text)
            except Exception as exc:
                parsed = [self._derived_error("adapter_exception", exc, text)]
            out: list[Recorded] = []
            for item in parsed:
                payload, unavailable = normalize_event(item, self.capabilities)
                try:
                    event = self.writer.append(
                        item.kind, payload, source=item.source, unavailable=unavailable
                    )
                except (ValueError, TypeError) as exc:
                    err = self._derived_error("invalid_event", exc, text)
                    event = self.writer.append(err.kind, err.payload, source=err.source)
                out.append(Recorded(item, event))
            return out

    @staticmethod
    def _derived_error(error: str, exc: BaseException, text: str) -> ParsedEvent:
        return ParsedEvent(
            kind="error",
            payload={
                "error": error,
                "detail": f"{type(exc).__name__}: {exc}"[:UNPARSED_LIMIT],
                "unparsed": text[:UNPARSED_LIMIT],
            },
            source="derived",
        )

    def _write_stdout(self, raw: bytes) -> None:
        if self._stdout is None:
            raise RuntimeError("trace recorder is closed")
        self._stdout.write(raw)
        self._stdout.flush()
        if self._fsync:
            os.fsync(self._stdout.fileno())

    # Harness events ---------------------------------------------------------------------------

    def record_harness(
        self, kind: EventKind, payload: Mapping[str, Any], unavailable: Sequence[str] = ()
    ) -> TraceEvent:
        with self._lock:
            self.start()
            return self.writer.append(kind, payload, source="harness", unavailable=unavailable)

    def record_instruction(
        self, prompt_file: Path, *, recorded_path: str | PurePath | None = None
    ) -> TraceEvent:
        """Record which instructions the agent received: path, SHA-256, and size. Never content.

        ``recorded_path`` is the path to write in the trace (e.g. the sandbox-internal path);
        it defaults to ``prompt_file``.
        """
        digest = hashlib.sha256()
        size = 0
        with Path(prompt_file).open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                digest.update(chunk)
                size += len(chunk)
        shown = recorded_path if recorded_path is not None else prompt_file
        return self.record_harness(
            "instruction",
            {"prompt_path": str(shown), "prompt_sha256": digest.hexdigest(), "prompt_bytes": size},
        )

    def record_snapshot(self, seq: int, commit: str, files_changed: Sequence[str]) -> TraceEvent:
        """Record a workspace snapshot (``seq`` is the snapshot's own sequence number)."""
        if isinstance(files_changed, str):
            raise TypeError("files_changed must be a sequence of paths, not a string")
        return self.record_harness(
            "snapshot", {"seq": seq, "commit": commit, "files_changed": list(files_changed)}
        )

    def record_intervention(
        self, intervention_id: str, action: str, detail: Mapping[str, Any] | None = None
    ) -> TraceEvent:
        payload: dict[str, Any] = {"intervention_id": intervention_id, "action": action}
        if detail is not None:
            payload["detail"] = dict(detail)
        return self.record_harness("intervention", payload)

    def record_termination(self, reason: TerminationReason, exit_code: int | None) -> TraceEvent:
        """Record why the agent stopped. A missing exit code is marked unavailable, not guessed."""
        if exit_code is None:
            return self.record_harness("termination", {"reason": reason}, ["exit_code"])
        return self.record_harness("termination", {"reason": reason, "exit_code": exit_code})

    # Lifecycle --------------------------------------------------------------------------------

    def close(self) -> None:
        """Close ``stdout.log`` and the writer. Idempotent."""
        with self._lock:
            stdout, self._stdout = self._stdout, None
        try:
            if stdout is not None:
                stdout.close()
        finally:
            self.writer.close()

    def __enter__(self) -> TraceRecorder:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
