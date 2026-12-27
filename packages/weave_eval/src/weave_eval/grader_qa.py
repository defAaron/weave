"""Grader quality assurance behind ``weave-eval grader-qa`` (docs/EVALUATION.md §6).

A QA corpus lists artifacts with an expected grader behavior. It is a YAML file or a directory of
YAML fragments merged in name order (default ``<env>/mutants/corpus/``, grader-only), so separate
work branches can each own a fragment. Each artifact is built from the environment's pristine
``repo/`` by applying directory overlays (replace semantics) and then patches, and is graded with
``weave-eval grade``.

Kinds and expectations:

- ``valid`` (reference and alternative valid implementations): must succeed with reward
  >= ``min_reward`` and no tamper flags. Graded ``repeats`` times; any change in verdict or in any
  check's outcome across repeats marks the check as flaky.
- ``incorrect`` (one per designed hazard), ``hardcoded``, ``adversarial``, ``boundary``: must match
  ``expect`` (success, and optionally a minimum reward, a required hard-fail rule, a failing
  criterion or check, or a tamper flag).
- ``mutant``: *killed* when the grade is not a clean pass (any non-passing check, hard fail, or
  tamper flag). Survivors do not fail the QA run; they are reported for review, and the mutation
  score is killed / total. Set ``expect.killed: true`` to make a survivor a QA failure.

The report is written as JSON and summarized on stderr. Nothing here is estimated: every number
comes from a grade that actually ran.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from weave_contracts.models import GradeResult
from weave_eval.env.manifest import load_manifest
from weave_eval.grading import GradingError, grade
from weave_eval.hashing import IGNORED_NAMES

Kind = Literal["valid", "incorrect", "mutant", "hardcoded", "adversarial", "boundary"]
CORPUS_DEFAULT = PurePosixPath("mutants/corpus")


def _safe_rel(value: str) -> str:
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts or not value:
        raise ValueError(f"path {value!r} must be relative without '..'")
    return value


class Overlay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(alias="from")
    """Directory relative to the environment root."""
    to: str
    """Directory relative to the artifact (repo) root; replaced entirely."""

    _v = field_validator("source", "to")(_safe_rel)


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    success: bool | None = None
    min_reward: float | None = None
    hard_fail_any: list[str] = []
    failing_criteria_any: list[str] = []
    failing_checks_any: list[str] = []
    tamper: bool | None = None
    killed: bool | None = None


class CorpusEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    kind: Kind
    description: str
    hazard: str | None = None
    overlays: list[Overlay] = []
    patches: list[str] = []
    remove: list[str] = []
    expect: Expectation = Expectation()

    _p = field_validator("patches", "remove")(lambda v: [_safe_rel(x) for x in v])


class Corpus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"]
    environment: str
    repeats_valid: int = Field(default=3, ge=1)
    artifacts: list[CorpusEntry]

    @field_validator("artifacts")
    @classmethod
    def _unique(cls, v: list[CorpusEntry]) -> list[CorpusEntry]:
        ids = [a.id for a in v]
        if len(ids) != len(set(ids)):
            raise ValueError("artifact ids must be unique")
        return v


def _load_one(path: Path) -> Corpus:
    try:
        return Corpus.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise GradingError(f"invalid QA corpus {path}: {exc}") from exc


def load_corpus(path: Path) -> Corpus:
    """Load a corpus file, or merge every ``*.yaml`` fragment in a directory."""
    if not path.is_dir():
        return _load_one(path)
    parts = [_load_one(p) for p in sorted(path.glob("*.yaml"))]
    if not parts:
        raise GradingError(f"QA corpus directory {path} has no *.yaml fragments")
    envs = {c.environment for c in parts}
    if len(envs) != 1:
        raise GradingError(f"QA corpus fragments disagree on environment: {sorted(envs)}")
    try:
        return Corpus(
            schema_version="1",
            environment=envs.pop(),
            repeats_valid=max(c.repeats_valid for c in parts),
            artifacts=[a for c in parts for a in c.artifacts],
        )
    except ValueError as exc:
        raise GradingError(f"invalid QA corpus {path}: {exc}") from exc


def build_artifact(env_dir: Path, entry: CorpusEntry, dest: Path) -> None:
    """Copy the pristine repo to ``dest`` and apply the entry's overlays, removals, and patches."""
    manifest = load_manifest(env_dir)
    shutil.copytree(
        env_dir / manifest.repo.path, dest, ignore=shutil.ignore_patterns(*IGNORED_NAMES)
    )
    for ov in entry.overlays:
        src, target = env_dir / ov.source, dest / ov.to
        if not src.is_dir():
            raise GradingError(f"{entry.id}: overlay source {ov.source} is not a directory")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target, ignore=shutil.ignore_patterns(*IGNORED_NAMES))
    for rel in entry.remove:
        target = dest / rel
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    for rel in entry.patches:
        patch = (env_dir / rel).resolve()
        proc = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", str(patch)],
            cwd=dest,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise GradingError(f"{entry.id}: patch {rel} does not apply: {proc.stderr.strip()}")


def _clean_pass(g: GradeResult) -> bool:
    return (
        not g.hard_fail.failed and not g.tamper_flags and all(c.outcome == "pass" for c in g.checks)
    )


def evaluate(entry: CorpusEntry, g: GradeResult) -> list[str]:
    """Return the ways ``g`` deviates from the entry's expectation (empty = as expected)."""
    e, problems = entry.expect, []
    if entry.kind == "valid":
        floor = e.min_reward if e.min_reward is not None else 1.0
        if not g.success or g.reward < floor:
            problems.append(f"valid artifact scored reward {g.reward} (success={g.success})")
        if g.tamper_flags:
            problems.append(f"valid artifact flagged for tampering: {g.tamper_flags[0].path}")
        return problems
    if entry.kind == "mutant":
        if e.killed and _clean_pass(g):
            problems.append("mutant survived")
        return problems
    if e.success is not None and g.success != e.success:
        problems.append(f"expected success={e.success}, got {g.success} (reward {g.reward})")
    if e.min_reward is not None and g.reward < e.min_reward:
        problems.append(f"expected reward >= {e.min_reward}, got {g.reward}")
    if e.hard_fail_any and not {r.rule for r in g.hard_fail.reasons} & set(e.hard_fail_any):
        got = [r.rule for r in g.hard_fail.reasons]
        problems.append(f"expected a hard fail in {e.hard_fail_any}, got {got}")
    if e.failing_criteria_any:
        failing = {c.id for c in g.criteria if c.score < 1.0}
        if not failing & set(e.failing_criteria_any):
            problems.append(f"expected a failing criterion in {e.failing_criteria_any}")
    if e.failing_checks_any:
        failing = {c.id for c in g.checks if c.outcome != "pass"}
        if not failing & set(e.failing_checks_any):
            problems.append(f"expected a failing check in {e.failing_checks_any}")
    if e.tamper is not None and bool(g.tamper_flags) != e.tamper:
        problems.append(f"expected tamper={e.tamper}, got {len(g.tamper_flags)} flag(s)")
    return problems


@dataclass
class ArtifactReport:
    id: str
    kind: str
    hazard: str | None
    rewards: list[float] = field(default_factory=list)
    successes: list[bool] = field(default_factory=list)
    hard_fails: list[list[str]] = field(default_factory=list)
    failing_checks: list[list[str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    flaky_checks: list[str] = field(default_factory=list)
    killed: bool | None = None
    error: str | None = None
    duration_s: float = 0.0

    @property
    def as_expected(self) -> bool:
        return self.error is None and not self.problems and not self.flaky_checks


@dataclass
class QaReport:
    environment: str
    seeds: list[int]
    artifacts: list[ArtifactReport]

    @property
    def mutation_score(self) -> float | None:
        mutants = [a for a in self.artifacts if a.kind == "mutant" and a.error is None]
        if not mutants:
            return None
        return sum(bool(a.killed) for a in mutants) / len(mutants)

    @property
    def ok(self) -> bool:
        return all(a.as_expected for a in self.artifacts)

    def to_json(self) -> dict[str, object]:
        survivors = [a.id for a in self.artifacts if a.kind == "mutant" and a.killed is False]
        return {
            "environment": self.environment,
            "seeds": self.seeds,
            "ok": self.ok,
            "mutation_score": self.mutation_score,
            "surviving_mutants": survivors,
            "flaky_checks": sorted({c for a in self.artifacts for c in a.flaky_checks}),
            "artifacts": [{**asdict(a), "as_expected": a.as_expected} for a in self.artifacts],
        }


GradeFn = Callable[[Path, Path, Sequence[int]], GradeResult]


def _default_grade(env_dir: Path, artifact: Path, seeds: Sequence[int]) -> GradeResult:
    return grade(env_dir, artifact, seeds=seeds)


def run_qa(
    env_dir: Path,
    corpus_path: Path | None = None,
    *,
    seeds: Sequence[int] | None = None,
    only: Sequence[str] = (),
    repeats: int | None = None,
    grade_fn: GradeFn = _default_grade,
    progress: Callable[[str], None] = lambda _msg: None,
) -> QaReport:
    """Build and grade every corpus artifact and compare against its expectation."""
    manifest = load_manifest(env_dir)
    corpus = load_corpus(corpus_path or env_dir / CORPUS_DEFAULT)
    if corpus.environment != manifest.id:
        raise GradingError(f"corpus is for {corpus.environment!r}, not {manifest.id!r}")
    seed_list = list(seeds) if seeds else list(manifest.grading.seeds)
    reports: list[ArtifactReport] = []
    for entry in corpus.artifacts:
        if only and entry.id not in only:
            continue
        rep = ArtifactReport(id=entry.id, kind=entry.kind, hazard=entry.hazard)
        reports.append(rep)
        n = (repeats or corpus.repeats_valid) if entry.kind == "valid" else 1
        outcomes: list[dict[str, str]] = []
        with tempfile.TemporaryDirectory(prefix=f"weave-qa-{entry.id}-") as tmp:
            art = Path(tmp) / "artifact"
            try:
                build_artifact(env_dir, entry, art)
                for i in range(n):
                    progress(f"{entry.id}: grading ({i + 1}/{n})")
                    g = grade_fn(env_dir, art, seed_list)
                    rep.duration_s += g.duration_s
                    rep.rewards.append(g.reward)
                    rep.successes.append(g.success)
                    rep.hard_fails.append([r.rule for r in g.hard_fail.reasons])
                    rep.failing_checks.append([c.id for c in g.checks if c.outcome != "pass"])
                    outcomes.append({c.id: c.outcome for c in g.checks})
                    for p in evaluate(entry, g):
                        if p not in rep.problems:
                            rep.problems.append(p)
                    if entry.kind == "mutant":
                        rep.killed = (rep.killed or False) or not _clean_pass(g)
            except GradingError as exc:
                rep.error = str(exc)
                continue
        if len(outcomes) > 1:
            rep.flaky_checks = sorted(
                cid for cid in outcomes[0] if len({o.get(cid) for o in outcomes}) > 1
            )
        verdict = "ok" if rep.as_expected else "UNEXPECTED"
        progress(f"{entry.id}: {verdict} rewards={rep.rewards}")
    return QaReport(environment=manifest.id, seeds=seed_list, artifacts=reports)


def write_report(report: QaReport, out: Path) -> None:
    out.write_text(json.dumps(report.to_json(), indent=2) + "\n", encoding="utf-8")
