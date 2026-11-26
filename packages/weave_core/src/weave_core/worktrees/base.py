"""Working copies for agents.

Each agent gets an independent clone (self-contained ``.git``), not a ``git worktree``: a worktree's
``.git`` file points at the parent repository by host path, which does not exist inside the
sandbox. The base commit is reproducible: materialization commits the environment's ``repo/`` with
a fixed author, committer, and timestamp, so the same content always yields the same commit hash.

Snapshots never touch the agent's own HEAD, index, or branches: they use a temporary index and
``commit-tree`` and store commits under ``refs/weave/snapshots/<n>``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

FIXED_AUTHOR = "Weave Environment <environment@weave.invalid>"
FIXED_DATE = "2000-01-01T00:00:00+0000"


@dataclass(frozen=True)
class BaseRepo:
    path: Path
    """Bare repository holding the base commit."""
    commit: str


@dataclass(frozen=True)
class AgentCopy:
    agent_id: str
    path: Path
    base_commit: str


@dataclass(frozen=True)
class Snapshot:
    seq: int
    commit: str
    files_changed: int
    paths: tuple[str, ...] = ()
    """Paths that differ from the base commit (``files_changed == len(paths)``)."""


class WorktreeManager(Protocol):
    def materialize(self, repo_dir: Path, dest: Path, *, message: str) -> BaseRepo: ...

    def create_agent_copy(self, base: BaseRepo, agent_id: str, dest: Path) -> AgentCopy: ...

    def snapshot(self, copy: AgentCopy, seq: int) -> Snapshot: ...

    def export(self, copy: AgentCopy, run_repo: Path) -> None:
        """Push the base and all snapshot refs into the run's bare repository."""
        ...

    def final_patch(self, copy: AgentCopy, snapshot: Snapshot) -> str: ...

    def remove(self, copy: AgentCopy) -> None: ...
