"""Append-only JSON-lines audit log for sandbox launches, refusals, kills, exits, and egress."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REDACTED = "[REDACTED]"


class AuditLog:
    """Thread-safe JSONL writer. Any registered secret value is scrubbed from every record."""

    def __init__(self, path: Path, *, secrets: Iterable[str] = ()) -> None:
        self.path = path
        self._secrets = sorted({s for s in secrets if s}, key=len, reverse=True)
        self._lock = threading.Lock()

    def write(self, event: str, sandbox: str, **fields: Any) -> dict[str, Any]:
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "event": event,
            "sandbox": sandbox,
            **fields,
        }
        line = json.dumps(record, sort_keys=True, default=str)
        for secret in self._secrets:
            line = line.replace(json.dumps(secret)[1:-1], REDACTED)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return record


def read_audit(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
