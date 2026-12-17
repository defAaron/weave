"""Run store: creates, updates, and finalizes immutable run directories (see ``layout.py``).

Files are the source of truth for results (docs/ARCHITECTURE.md principle 10). Rules:

- Every JSON file is written with sorted keys and a trailing newline, atomically (temp file in the
  same directory, ``fsync``, then ``os.replace``), and ``run.json`` is validated against the
  ``run-manifest`` schema before every write.
- Before finalization, the harness may update the manifest, record capability matrices, and record
  each agent's termination reason (once per agent).
- :meth:`RunStore.finalize` sets ``outcome`` and ``ended_at``, writes the ``FINALIZED`` marker, and
  then removes write permission from every file and directory in the run, **except the run root
  directory**, which stays writable so ``grade.json`` can be created.
- **Grading rule:** grading happens after all agents stop (docs/WORKFLOW.md §3 step 6), so
  :meth:`RunStore.write_grade` is allowed only *after* finalization, exactly once. It writes
  ``grade.json`` read-only and then removes write permission from the run root, which seals the
  directory completely. A run whose combination failed can get ``diagnostic-grade.json`` instead,
  under the same rule. Until then :meth:`RunStore.add_grading_attempt` may append to
  ``grading-attempts.jsonl``. A run that is never graded keeps a writable root (but no writable
  subdirectories and no other writable files); the store itself refuses every other write to a
  finalized run.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from weave_contracts.models import GradeResult, RunManifest, ServiceCheck
from weave_contracts.schemas import validate
from weave_core.budget.base import TerminationReason
from weave_core.capabilities import CapabilityMatrix
from weave_core.layout import AGENT_ID_RE, RUN_ID_RE, RunLayout, check_id

FinalOutcome = Literal["completed", "environment_failure", "aborted"]
FINAL_OUTCOMES: Final = ("completed", "environment_failure", "aborted")
PROVIDER_RE: Final = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_WRITE_BITS: Final = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH


class RunStoreError(RuntimeError):
    """A run-store operation was refused."""


class RunExistsError(RunStoreError):
    pass


class RunNotFoundError(RunStoreError):
    pass


class RunFinalizedError(RunStoreError):
    """The run is finalized (or not yet finalized, for grading) and the operation is not allowed."""


def new_run_id(prefix: str = "run", clock: Callable[[], datetime] | None = None) -> str:
    """Sortable run id ``<prefix>-YYYYMMDDtHHMMSSz-<6 hex>`` (UTC), matching ``RUN_ID_RE``.

    The ISO basic-format ``T``/``Z`` are lowercase because run ids are lowercase. Ids sort by
    creation second for a fixed prefix; ids created within the same second sort arbitrarily.
    """
    now = (clock or (lambda: datetime.now(UTC)))()
    if now.tzinfo is None:
        raise ValueError("clock must return a timezone-aware datetime")
    stamp = now.astimezone(UTC).strftime("%Y%m%dt%H%M%Sz")
    return check_id(f"{prefix}-{stamp}-{secrets.token_hex(3)}", RUN_ID_RE, "run id")


def dumps_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def write_json_atomic(path: Path, data: Any) -> None:
    """Write JSON via a temp file in the same directory and ``os.replace`` (no partial files)."""
    text = dumps_json(data)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _manifest_json(manifest: RunManifest) -> dict[str, Any]:
    data: dict[str, Any] = manifest.model_dump(mode="json")
    validate("run-manifest", data)
    return data


def _drop_write(path: Path) -> None:
    mode = path.lstat().st_mode
    if not stat.S_ISLNK(mode):
        os.chmod(path, stat.S_IMODE(mode) & ~_WRITE_BITS)


@dataclass(frozen=True)
class StoredRun:
    layout: RunLayout
    manifest: RunManifest
    finalized: bool
    graded: bool
    diagnosed: bool = False
    """It has a diagnostic grade, which is not a result."""


class RunStore:
    """Owns ``runs_dir``. One instance per process; manifest updates are serialized by a lock."""

    def __init__(self, runs_dir: Path) -> None:
        self.runs_dir = runs_dir
        self._lock = threading.RLock()

    # -- creation ---------------------------------------------------------------------------

    def create(self, manifest: RunManifest) -> RunLayout:
        """Create ``runs/<run_id>/`` with ``run.json``, ``capabilities/`` and ``agents/<id>/``."""
        layout = RunLayout.for_run(self.runs_dir, manifest.run_id)
        agent_ids = [a.agent_id for a in manifest.agents]
        for agent_id in agent_ids:
            check_id(agent_id, AGENT_ID_RE, "agent id")
        if len(set(agent_ids)) != len(agent_ids):
            raise ValueError(f"duplicate agent ids in manifest: {agent_ids}")
        data = _manifest_json(manifest)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        try:
            layout.root.mkdir()
        except FileExistsError:
            raise RunExistsError(f"run directory already exists: {layout.root}") from None
        (layout.root / "capabilities").mkdir()
        for agent_id in agent_ids:
            layout.agent(agent_id).root.mkdir(parents=True)
        write_json_atomic(layout.manifest, data)
        return layout

    # -- reads ------------------------------------------------------------------------------

    def is_finalized(self, layout: RunLayout) -> bool:
        return layout.finalized_marker.exists()

    def read_manifest(self, layout: RunLayout) -> RunManifest:
        try:
            data = json.loads(layout.manifest.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise RunNotFoundError(f"no run.json in {layout.root}") from None
        validate("run-manifest", data)
        return RunManifest.model_validate(data)

    def load(self, run_id: str) -> StoredRun:
        layout = RunLayout.for_run(self.runs_dir, run_id)
        if not layout.root.is_dir():
            raise RunNotFoundError(f"no run {run_id!r} in {self.runs_dir}")
        return StoredRun(
            layout=layout,
            manifest=self.read_manifest(layout),
            finalized=self.is_finalized(layout),
            graded=layout.grade.exists(),
            diagnosed=layout.diagnostic_grade.exists(),
        )

    def list_runs(self) -> list[str]:
        """Run ids with a ``run.json``, sorted (chronological for ids from :func:`new_run_id`)."""
        if not self.runs_dir.is_dir():
            return []
        return sorted(
            p.name
            for p in self.runs_dir.iterdir()
            if RUN_ID_RE.match(p.name) and (p / "run.json").is_file()
        )

    # -- pre-finalization writes ------------------------------------------------------------

    def _require_open(self, layout: RunLayout) -> None:
        if self.is_finalized(layout):
            raise RunFinalizedError(f"run {layout.run_id} is finalized and read-only")

    def write_capabilities(self, layout: RunLayout, matrix: CapabilityMatrix) -> Path:
        """Record the capability matrix the run relied on (write-once per provider)."""
        with self._lock:
            self._require_open(layout)
            path = layout.capabilities(check_id(matrix.provider, PROVIDER_RE, "provider"))
            data = matrix.model_dump(mode="json")
            if path.exists():
                if json.loads(path.read_text(encoding="utf-8")) == data:
                    return path
                raise RunStoreError(f"different capabilities already recorded at {path}")
            write_json_atomic(path, data)
            return path

    def update_manifest(self, layout: RunLayout, **changes: Any) -> RunManifest:
        """Apply top-level field changes, validate, and rewrite ``run.json`` atomically."""
        with self._lock:
            self._require_open(layout)
            current = self.read_manifest(layout)
            if "run_id" in changes and changes["run_id"] != current.run_id:
                raise RunStoreError("run_id cannot change")
            updated = RunManifest.model_validate({**current.model_dump(), **changes})
            write_json_atomic(layout.manifest, _manifest_json(updated))
            return updated

    def record_termination(
        self,
        layout: RunLayout,
        agent_id: str,
        reason: TerminationReason,
        detail: str | None = None,
        service_check: ServiceCheck | None = None,
    ) -> RunManifest:
        """Set an agent's termination reason and, if known, which limit or provider error it was
        (``termination_detail`` in the schema) and what happened to its watched service. Each agent
        terminates exactly once."""
        with self._lock:
            self._require_open(layout)
            manifest = self.read_manifest(layout)
            agents = [a.model_copy() for a in manifest.agents]
            for agent in agents:
                if agent.agent_id == agent_id:
                    if agent.termination_reason is not None:
                        raise RunStoreError(
                            f"agent {agent_id!r} already terminated: {agent.termination_reason}"
                        )
                    agent.termination_reason = reason
                    agent.termination_detail = detail
                    if service_check is not None:
                        agent.service_check = service_check
                    break
            else:
                raise RunStoreError(f"agent {agent_id!r} is not in run {layout.run_id}")
            return self.update_manifest(layout, agents=agents)

    # -- finalization and grading -----------------------------------------------------------

    def finalize(self, layout: RunLayout, outcome: FinalOutcome, ended_at: datetime) -> RunManifest:
        """Set the outcome, write ``FINALIZED``, and make the run read-only (root excepted).

        A ``completed`` run requires every agent to have a termination reason. Calling this on a
        finalized run raises :class:`RunFinalizedError`.
        """
        if outcome not in FINAL_OUTCOMES:
            raise ValueError(f"outcome must be one of {FINAL_OUTCOMES}, got {outcome!r}")
        if ended_at.tzinfo is None:
            raise ValueError("ended_at must be timezone-aware")
        with self._lock:
            self._require_open(layout)
            manifest = self.read_manifest(layout)
            running = [a.agent_id for a in manifest.agents if a.termination_reason is None]
            if outcome == "completed" and running:
                raise RunStoreError(f"cannot complete run: agents without termination: {running}")
            manifest = self.update_manifest(layout, outcome=outcome, ended_at=ended_at)
            write_json_atomic(
                layout.finalized_marker,
                {"ended_at": ended_at.isoformat(), "outcome": outcome, "run_id": layout.run_id},
            )
            for dirpath, dirnames, filenames in os.walk(layout.root, topdown=False):
                here = Path(dirpath)
                for name in filenames:
                    _drop_write(here / name)
                for name in dirnames:
                    _drop_write(here / name)
            return manifest

    def add_grading_attempt(self, layout: RunLayout, record: Mapping[str, Any]) -> None:
        """Append one line to ``grading-attempts.jsonl`` of a finalized run without a grade."""
        line = json.dumps(dict(record), sort_keys=True, ensure_ascii=False) + "\n"
        with self._lock:
            self._require_gradable(layout)
            with layout.grading_attempts.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())

    def _require_gradable(self, layout: RunLayout) -> None:
        if not self.is_finalized(layout):
            raise RunFinalizedError(
                f"run {layout.run_id} must be finalized before grading (agents still running)"
            )
        if layout.grade.exists() or layout.diagnostic_grade.exists():
            raise RunStoreError(f"run {layout.run_id} is already graded")

    def write_grade(
        self,
        layout: RunLayout,
        grade: GradeResult | Mapping[str, Any],
        *,
        diagnostic: bool = False,
    ) -> Path:
        """Write ``grade.json`` once, after finalization, then seal the run root. ``diagnostic``:
        write ``diagnostic-grade.json`` instead, only for a run whose combination failed."""
        data: Any = grade.model_dump(mode="json") if isinstance(grade, GradeResult) else dict(grade)
        validate("grade-result", data)
        if data.get("run_id") not in (None, layout.run_id):
            raise RunStoreError(f"grade is for run {data['run_id']!r}, not {layout.run_id!r}")
        with self._lock:
            self._require_gradable(layout)
            status = self.read_manifest(layout).integration.status
            if diagnostic != (status == "combination_failed"):
                kind = "diagnostic grade" if diagnostic else "grade"
                raise RunStoreError(f"run {layout.run_id} is {status}: it cannot get a {kind}")
            path = layout.diagnostic_grade if diagnostic else layout.grade
            write_json_atomic(path, data)
            _drop_write(path)
            if layout.grading_attempts.exists():
                _drop_write(layout.grading_attempts)
            _drop_write(layout.root)
            return path
