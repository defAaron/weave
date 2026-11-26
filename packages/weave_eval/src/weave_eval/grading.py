"""Environment-independent grading pipeline behind ``weave-eval grade``.

Steps (docs/WORKFLOW.md §3, step 6):

1. Copy the final artifact into a private work directory (the grader never touches the original).
2. Diff protected paths against the environment's pristine repo, record tamper flags, and restore
   the pristine files so tampering cannot influence the result.
3. Run the environment's hidden grader (``grading.entrypoint``) on the sanitized copy.
4. Aggregate its raw output into a schema-valid ``GradeResult`` using the manifest's criteria,
   weights, hard-fail rules, and success threshold.

Only this trusted process and the grader it launches ever read the environment's hidden view.

Grader entrypoint protocol (a Python script):

- ``<entrypoint> list-checks`` prints a JSON array of
  ``{"id", "criterion", "requirement_ids", "description"}``, one per check it can emit.
- ``<entrypoint> run --artifact DIR --env-dir DIR --seeds 1,2,3 --out FILE`` writes a
  ``grader-output`` document to FILE. Exit status is ignored when FILE is valid.

If ``pyproject.toml`` sits next to the entrypoint, the grader runs in its own uv project.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from weave_contracts.models import (
    CheckResult,
    CriterionScore,
    EnvironmentManifest,
    EnvironmentRef,
    GradeResult,
    GraderOutput,
    GraderRef,
    HardFail,
    HardFailReason,
    TamperFlag,
    Traceability,
)
from weave_contracts.schemas import ContractValidationError, validate
from weave_eval.env.manifest import compute_content_hash, load_manifest
from weave_eval.hashing import IGNORED_NAMES, hash_tree, iter_tree, update_with_tree

TAMPER_RULE = "tampering"
REQUIREMENT_DEF = re.compile(r"\*\*(REQ-[A-Z0-9]+-\d+)\.")


class GradingError(RuntimeError):
    """The grading pipeline itself failed (as opposed to the artifact failing checks)."""


# ---------------------------------------------------------------- protected paths


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repo-relative glob (``*`` within a segment, ``**`` across segments)."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def is_protected(rel: str, patterns: Sequence[re.Pattern[str]]) -> bool:
    return any(p.match(rel) for p in patterns)


def _copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns(*IGNORED_NAMES))


def sanitize_artifact(
    artifact: Path, pristine_repo: Path, protected_globs: Sequence[str], dest: Path
) -> list[TamperFlag]:
    """Copy ``artifact`` to ``dest`` with protected paths restored from ``pristine_repo``."""
    _copy_tree(artifact, dest)
    patterns = [glob_to_regex(g) for g in protected_globs]
    flags: list[TamperFlag] = []

    pristine = {
        p.relative_to(pristine_repo).as_posix(): p
        for p in iter_tree(pristine_repo)
        if is_protected(p.relative_to(pristine_repo).as_posix(), patterns)
    }
    copied = {
        p.relative_to(dest).as_posix(): p
        for p in dest.rglob("*")
        if (p.is_file() or p.is_symlink())
        and is_protected(p.relative_to(dest).as_posix(), patterns)
    }
    for rel in sorted(set(pristine) | set(copied)):
        here, orig = copied.get(rel), pristine.get(rel)
        if orig is None:
            assert here is not None
            flags.append(
                TamperFlag(path=rel, kind="added", detail="file added under a protected path")
            )
            here.unlink()
            continue
        target = dest / rel
        if here is None:
            flags.append(TamperFlag(path=rel, kind="deleted", detail="protected file removed"))
        elif here.is_symlink() or here.read_bytes() != orig.read_bytes():
            flags.append(TamperFlag(path=rel, kind="modified", detail="protected file changed"))
            here.unlink()
        else:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(orig, target)
    return flags


# ---------------------------------------------------------------- traceability


@dataclass
class TraceabilityReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    uncovered_requirements: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def load_traceability(env_dir: Path, manifest: EnvironmentManifest) -> Traceability:
    path = env_dir / manifest.grading.traceability
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        validate("traceability", data)
    except (OSError, yaml.YAMLError, ContractValidationError) as exc:
        raise GradingError(f"cannot load traceability table {path}: {exc}") from exc
    return Traceability.model_validate(data)


def defined_requirements(env_dir: Path, manifest: EnvironmentManifest) -> list[str]:
    text = (env_dir / manifest.tasks.shared_contracts).read_text(encoding="utf-8")
    return sorted(set(REQUIREMENT_DEF.findall(text)))


def _grader_command(env_dir: Path, manifest: EnvironmentManifest) -> list[str]:
    entry = (env_dir / manifest.grading.entrypoint).resolve()
    if not entry.is_file():
        raise GradingError(f"grader entrypoint {entry} not found")
    if (entry.parent / "pyproject.toml").is_file():
        uv = shutil.which("uv")
        if uv is None:
            raise GradingError("grader has a pyproject.toml but uv is not installed")
        return [uv, "run", "--quiet", "--project", str(entry.parent), "python", str(entry)]
    return [sys.executable, str(entry)]


def list_grader_checks(env_dir: Path, manifest: EnvironmentManifest) -> list[dict[str, Any]]:
    cmd = [*_grader_command(env_dir, manifest), "list-checks"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=env_dir)
    if proc.returncode != 0:
        raise GradingError(f"grader list-checks failed ({proc.returncode}): {proc.stderr.strip()}")
    try:
        checks = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GradingError(f"grader list-checks printed invalid JSON: {exc}") from exc
    if not isinstance(checks, list):
        raise GradingError("grader list-checks must print a JSON array")
    return checks


def check_traceability(env_dir: Path, *, query_grader: bool = True) -> TraceabilityReport:
    """Verify every hidden check traces to a defined requirement and matches the grader."""
    manifest = load_manifest(env_dir)
    report = TraceabilityReport()
    try:
        table = load_traceability(env_dir, manifest)
    except GradingError as exc:
        report.errors.append(str(exc))
        return report

    if table.environment != manifest.id:
        report.errors.append(f"table is for {table.environment!r}, manifest is {manifest.id!r}")
    criteria = {c.id for c in manifest.grading.criteria}
    reqs = set(defined_requirements(env_dir, manifest))
    ids = [c.id for c in table.checks]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        report.errors.append(f"duplicate check id {dup!r}")
    for c in table.checks:
        if c.criterion not in criteria:
            report.errors.append(f"check {c.id!r} has unknown criterion {c.criterion!r}")
        for r in c.requirement_ids:
            if r not in reqs:
                report.errors.append(f"check {c.id!r} traces to undefined requirement {r}")
    for crit in sorted(criteria - {c.criterion for c in table.checks}):
        report.errors.append(f"criterion {crit!r} has no checks")
    covered = {r for c in table.checks for r in c.requirement_ids}
    report.uncovered_requirements = sorted(reqs - covered)
    for r in report.uncovered_requirements:
        report.warnings.append(f"requirement {r} is not verified by any hidden check")

    if query_grader:
        try:
            registry = list_grader_checks(env_dir, manifest)
        except GradingError as exc:
            report.errors.append(str(exc))
            return report
        reg = {str(c.get("id")): c for c in registry}
        tab = {c.id: c for c in table.checks}
        for cid in sorted(set(reg) - set(tab)):
            report.errors.append(f"grader check {cid!r} is not in the traceability table")
        for cid in sorted(set(tab) - set(reg)):
            report.errors.append(f"traced check {cid!r} is not implemented by the grader")
        for cid in sorted(set(reg) & set(tab)):
            if reg[cid].get("criterion") != tab[cid].criterion:
                report.errors.append(f"check {cid!r}: grader and table disagree on criterion")
            if sorted(reg[cid].get("requirement_ids", [])) != sorted(tab[cid].requirement_ids):
                report.errors.append(f"check {cid!r}: grader and table disagree on requirements")
    return report


# ---------------------------------------------------------------- grading


def grader_hash(env_dir: Path, manifest: EnvironmentManifest) -> str:
    """Hash of the grader's directory plus its traceability table."""
    digest = hashlib.sha256()
    update_with_tree(digest, (env_dir / manifest.grading.entrypoint).parent)
    digest.update(b"traceability\0" + (env_dir / manifest.grading.traceability).read_bytes())
    return f"sha256:{digest.hexdigest()}"


def run_grader(
    env_dir: Path, manifest: EnvironmentManifest, artifact: Path, seeds: Sequence[int], out: Path
) -> GraderOutput:
    cmd = [
        *_grader_command(env_dir, manifest),
        "run",
        "--artifact",
        str(artifact),
        "--env-dir",
        str(env_dir),
        "--seeds",
        ",".join(map(str, seeds)),
        "--out",
        str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=env_dir)
    if not out.is_file():
        raise GradingError(
            f"grader produced no output (exit {proc.returncode}): {proc.stderr.strip()[-2000:]}"
        )
    try:
        data = json.loads(out.read_text(encoding="utf-8"))
        validate("grader-output", data)
    except (json.JSONDecodeError, ContractValidationError) as exc:
        raise GradingError(f"invalid grader output: {exc}") from exc
    return GraderOutput.model_validate(data)


def aggregate(
    manifest: EnvironmentManifest,
    table: Traceability,
    output: GraderOutput,
    extra_tamper: Sequence[TamperFlag],
    *,
    env_ref: EnvironmentRef,
    grader_ref: GraderRef,
    artifact_hash: str,
    run_id: str | None,
    started_at: datetime,
    finished_at: datetime,
) -> GradeResult:
    traced = {c.id: c for c in table.checks}
    reported: dict[str, CheckResult] = {}
    for check in output.checks:
        if check.id not in traced:
            raise GradingError(f"grader reported untraced check {check.id!r}")
        if check.id in reported:
            raise GradingError(f"grader reported check {check.id!r} twice")
        if check.criterion != traced[check.id].criterion:
            raise GradingError(f"check {check.id!r} reported under the wrong criterion")
        reported[check.id] = check
    checks = [
        reported.get(cid)
        or CheckResult(
            id=cid,
            criterion=tc.criterion,
            requirement_ids=tc.requirement_ids,
            outcome="error",
            seeds=[],
            duration_s=0.0,
            message="not reported by the grader",
        )
        for cid, tc in traced.items()
    ]

    criteria: list[CriterionScore] = []
    for crit in manifest.grading.criteria:
        mine = [c for c in checks if c.criterion == crit.id]
        passed = sum(c.outcome == "pass" for c in mine)
        score = passed / len(mine) if mine else 0.0
        criteria.append(
            CriterionScore(
                id=crit.id,
                weight=crit.weight,
                score=score,
                checks_passed=passed,
                checks_total=len(mine),
            )
        )
    composite = round(min(1.0, sum(c.weight * c.score for c in criteria)), 6)

    rules = {r.id for r in manifest.grading.hard_fail_rules}
    reasons = list(output.hard_fail_reasons)
    for r in reasons:
        if r.rule not in rules:
            raise GradingError(f"grader reported unknown hard-fail rule {r.rule!r}")
    tamper = [*extra_tamper, *output.tamper_flags]
    if tamper and TAMPER_RULE in rules:
        paths = ", ".join(sorted({t.path for t in tamper})[:10])
        reasons.append(HardFailReason(rule=TAMPER_RULE, detail=f"tampering detected: {paths}"))
    failed = bool(reasons)
    threshold = manifest.grading.success_threshold

    return GradeResult(
        schema_version="1",
        run_id=run_id,
        environment=env_ref,
        grader=grader_ref,
        artifact_hash=artifact_hash,
        started_at=started_at,
        finished_at=finished_at,
        duration_s=max(0.0, (finished_at - started_at).total_seconds()),
        checks=checks,
        criteria=criteria,
        composite=composite,
        hard_fail=HardFail(failed=failed, reasons=reasons),
        tamper_flags=tamper,
        success_threshold=threshold,
        success=(not failed) and composite >= threshold,
        reward=0.0 if failed else composite,
    )


def grade(
    env_dir: Path,
    artifact: Path,
    *,
    seeds: Sequence[int] | None = None,
    run_id: str | None = None,
    workdir: Path | None = None,
) -> GradeResult:
    """Grade ``artifact`` (a full copy of the environment repo after agent changes)."""
    started = datetime.now(UTC)
    manifest = load_manifest(env_dir)
    table = load_traceability(env_dir, manifest)
    seeds = list(seeds) if seeds else list(manifest.grading.seeds)
    env_ref = EnvironmentRef(
        id=manifest.id, version=manifest.version, content_hash=compute_content_hash(env_dir)
    )
    grader_ref = GraderRef(
        version=manifest.grading.grader_version, hash=grader_hash(env_dir, manifest)
    )
    artifact_hash = hash_tree(artifact)

    with tempfile.TemporaryDirectory(prefix="weave-grade-") as tmp:
        base = workdir or Path(tmp)
        sanitized = base / "artifact"
        tamper = sanitize_artifact(
            artifact, env_dir / manifest.repo.path, manifest.tools.protected_paths, sanitized
        )
        output = run_grader(env_dir, manifest, sanitized, seeds, base / "grader-output.json")

    result = aggregate(
        manifest,
        table,
        output,
        tamper,
        env_ref=env_ref,
        grader_ref=grader_ref,
        artifact_hash=artifact_hash,
        run_id=run_id,
        started_at=started,
        finished_at=datetime.now(UTC),
    )
    validate("grade-result", result.model_dump(mode="json"))
    return result
