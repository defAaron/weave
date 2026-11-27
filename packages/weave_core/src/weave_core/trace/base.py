"""Trace writing: normalized ``TraceEvent`` lines in ``agents/<agent_id>/trace.jsonl``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from weave_contracts.models import TraceEvent
from weave_core.adapters.base import EventKind, EventSource


class TraceWriter(Protocol):
    def append(
        self,
        kind: EventKind,
        payload: Mapping[str, Any],
        *,
        source: EventSource,
        unavailable: Sequence[str] = (),
    ) -> TraceEvent:
        """Append one event with the next ``seq`` and the current UTC timestamp; flush to disk."""
        ...

    def close(self) -> None: ...
