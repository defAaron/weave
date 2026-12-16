"""Shared decision log: one append-only text file for the agents of one run.

The file is mounted read-write into every agent's sandbox at :data:`LOG_TARGET`, whose path is in
:data:`LOG_ENV`. It is mounted as a single file, so an agent cannot delete or replace it, but **a
bind mount cannot enforce append-only**: an agent can still truncate it or change earlier entries.
:class:`DecisionLog` detects that instead. Each :meth:`~DecisionLog.check` compares the part it has
already seen with a hash. Text that is written and changed between two checks goes unnoticed, so
``rewrites_detected`` is a lower bound.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, Final

LOG_ENV: Final = "WEAVE_DECISION_LOG"
LOG_TARGET: Final = PurePosixPath("/weave/shared/decision-log.md")
_CHUNK: Final = 1 << 20


class DecisionLog:
    """The host side of one run's log. Used from one thread."""

    def __init__(self, path: Path) -> None:
        """Create an empty log at ``path``."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
        self.path = path
        self.rewrites = 0
        self._seen = 0
        self._digest = hashlib.sha256().hexdigest()

    def check(self) -> bool:
        """Read what was added since the last check. False if earlier text changed."""
        digest = hashlib.sha256()
        prefix: str | None = None
        size = 0
        os.chmod(self.path, 0o644)  # an agent may have made it unreadable
        with self.path.open("rb") as fh:
            while size < self._seen:
                chunk = fh.read(min(_CHUNK, self._seen - size))
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
            if size == self._seen:
                prefix = digest.hexdigest()
            while chunk := fh.read(_CHUNK):
                digest.update(chunk)
                size += len(chunk)
        intact = prefix == self._digest
        self.rewrites += not intact
        self._seen, self._digest = size, digest.hexdigest()
        return intact

    def store(self, dest: Path) -> dict[str, Any]:
        """Copy the log to ``dest`` after the agents stopped, and describe it."""
        self.check()
        shutil.copyfile(self.path, dest)
        return {
            "append_only_enforced": False,
            "bytes": self._seen,
            "rewrites_detected": self.rewrites,
            "sha256": self._digest,
        }
