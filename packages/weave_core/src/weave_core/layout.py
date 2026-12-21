"""Immutable run directory layout (ARCHITECTURE.md principle 10: files are the source of truth).

::

    runs/<run_id>/
      run.json                       RunManifest (outcome "running" until finalized)
      capabilities/<provider>.json   CapabilityMatrix the run relied on
      repo.git/                      bare repo: base commit + every snapshot commit
      agents/<agent_id>/
        trace.jsonl                  TraceEvent per line, seq strictly increasing from 0
        stdout.log, stderr.log       raw provider output, for audit
        audit.jsonl                  sandbox audit records (launch spec, mounts, denials, exit)
        snapshots.jsonl              {"seq", "ts", "commit", "files_changed"} per snapshot
        final.patch                  diff from the base commit to the final snapshot
      integration/combination.json   how the agents' revisions were combined (its commit, if any, is
                                     in repo.git); absent if the run was not combined
      decision-log.md                the agents' shared log; only in runs that had one
      decision-log.json              its size, hash, and detected rewrites
      grading-attempts.jsonl         one line per grading attempt: what was checked, image digests,
                                     and why it gave no grade, if it did not
      grade.json                     GradeResult (written after grading)
      diagnostic-grade.json          GradeResult without the out-of-bounds edits that failed the
                                     combination; never a result, and never next to grade.json
      FINALIZED                      marker; afterwards the directory is read-only
      coordination/reports/*.json    ConflictReport per file, written by the coordination engine
                                     (Stage 8); absent in runs without one

    runs/_labels/<run_id>/<labeler>.json
                                     RunLabels (Stage 6), kept outside the sealed run directory.
                                     '_labels' cannot be a run id. Never overwritten.

Run directories are never committed (``runs/`` is git-ignored) and never mounted into sandboxes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def check_id(value: str, pattern: re.Pattern[str], what: str) -> str:
    if not pattern.match(value):
        raise ValueError(f"invalid {what} {value!r}: must match {pattern.pattern}")
    return value


@dataclass(frozen=True)
class AgentLayout:
    root: Path

    @property
    def trace(self) -> Path:
        return self.root / "trace.jsonl"

    @property
    def stdout(self) -> Path:
        return self.root / "stdout.log"

    @property
    def stderr(self) -> Path:
        return self.root / "stderr.log"

    @property
    def audit(self) -> Path:
        return self.root / "audit.jsonl"

    @property
    def snapshots(self) -> Path:
        return self.root / "snapshots.jsonl"

    @property
    def final_patch(self) -> Path:
        return self.root / "final.patch"


@dataclass(frozen=True)
class RunLayout:
    root: Path

    @classmethod
    def for_run(cls, runs_dir: Path, run_id: str) -> RunLayout:
        return cls(runs_dir / check_id(run_id, RUN_ID_RE, "run id"))

    @property
    def run_id(self) -> str:
        return self.root.name

    @property
    def manifest(self) -> Path:
        return self.root / "run.json"

    def capabilities(self, provider: str) -> Path:
        return self.root / "capabilities" / f"{provider}.json"

    @property
    def repo(self) -> Path:
        return self.root / "repo.git"

    def agent(self, agent_id: str) -> AgentLayout:
        return AgentLayout(self.root / "agents" / check_id(agent_id, AGENT_ID_RE, "agent id"))

    @property
    def integration(self) -> Path:
        return self.root / "integration"

    @property
    def decision_log(self) -> Path:
        return self.root / "decision-log.md"

    @property
    def decision_log_record(self) -> Path:
        return self.root / "decision-log.json"

    @property
    def grade(self) -> Path:
        return self.root / "grade.json"

    @property
    def diagnostic_grade(self) -> Path:
        return self.root / "diagnostic-grade.json"

    @property
    def grading_attempts(self) -> Path:
        return self.root / "grading-attempts.jsonl"

    @property
    def finalized_marker(self) -> Path:
        return self.root / "FINALIZED"

    @property
    def conflict_reports(self) -> Path:
        return self.root / "coordination" / "reports"


LABELS_DIR = "_labels"


def label_file(runs_dir: Path, run_id: str, labeler: str) -> Path:
    """Where one labeler's RunLabels for one run live: beside the run, never inside it."""
    check_id(run_id, RUN_ID_RE, "run id")
    check_id(labeler, AGENT_ID_RE, "labeler")
    return runs_dir / LABELS_DIR / run_id / f"{labeler}.json"
