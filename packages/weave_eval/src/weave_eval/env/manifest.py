"""Load and validate environment manifests (``environments/<id>/manifest.yaml``).

Validation has two layers: the JSON Schema (structure, types, path safety) and the semantic checks
here (cross-references, file existence, isolation of grader-only paths, content hash).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from weave_contracts.models import EnvironmentManifest
from weave_contracts.schemas import ContractValidationError, validate

MANIFEST_NAME = "manifest.yaml"
# Excluded from the content hash: VCS metadata, dependency installs, caches, and OS noise.
HASH_IGNORED_NAMES = frozenset(
    {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", "dist", ".DS_Store"}
)
# Manifest fields that describe the hash itself and are therefore excluded from it.
HASH_EXCLUDED_FIELDS = ("content_hash", "frozen")


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class Issue:
    severity: Severity
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.severity}: [{self.code}] {self.message}"


class ManifestError(Exception):
    """The manifest could not be read or does not satisfy the schema."""


def read_manifest_data(env_dir: Path) -> dict[str, Any]:
    path = env_dir / MANIFEST_NAME
    if not path.is_file():
        raise ManifestError(f"{path} not found")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ManifestError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"{path}: expected a mapping at the top level")
    return data


def load_manifest(env_dir: Path) -> EnvironmentManifest:
    """Read ``manifest.yaml`` and validate it against the schema."""
    data = read_manifest_data(env_dir)
    try:
        validate("environment-manifest", data)
    except ContractValidationError as exc:
        raise ManifestError(str(exc)) from exc
    return EnvironmentManifest.model_validate(data)


def _iter_hashed_files(env_dir: Path) -> Iterator[Path]:
    for path in sorted(env_dir.rglob("*")):
        rel = path.relative_to(env_dir)
        if any(part in HASH_IGNORED_NAMES for part in rel.parts):
            continue
        if path.is_file() and rel.as_posix() != MANIFEST_NAME:
            yield path


def compute_content_hash(env_dir: Path) -> str:
    """Hash every environment file plus the manifest (minus its own hash fields).

    The digest covers relative POSIX paths and bytes, so it is independent of the checkout
    location and of file timestamps.
    """
    digest = hashlib.sha256()
    manifest = {
        k: v for k, v in read_manifest_data(env_dir).items() if k not in HASH_EXCLUDED_FIELDS
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=str)
    digest.update(b"manifest\0" + canonical.encode() + b"\0")
    for path in _iter_hashed_files(env_dir):
        rel = path.relative_to(env_dir).as_posix().encode()
        digest.update(b"file\0" + rel + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return f"sha256:{digest.hexdigest()}"


def _is_within(path: str, parent: str) -> bool:
    p, q = PurePosixPath(path), PurePosixPath(parent)
    return p == q or q in p.parents


def _duplicates(values: list[str]) -> set[str]:
    return {v for v, n in Counter(values).items() if n > 1}


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    state: dict[str, int] = {}  # 1 = visiting, 2 = done

    def visit(node: str, stack: list[str]) -> list[str] | None:
        state[node] = 1
        for nxt in graph.get(node, []):
            if state.get(nxt) == 1:
                return [*stack[stack.index(nxt) :], nxt] if nxt in stack else [node, nxt]
            if nxt not in state and (cycle := visit(nxt, [*stack, nxt])):
                return cycle
        state[node] = 2
        return None

    for node in graph:
        if node not in state and (cycle := visit(node, [node])):
            return cycle
    return None


def check_manifest(env_dir: Path, m: EnvironmentManifest) -> list[Issue]:
    """Semantic checks beyond the JSON Schema. Returns all issues found."""
    issues: list[Issue] = []

    def err(code: str, msg: str) -> None:
        issues.append(Issue(Severity.ERROR, code, msg))

    def warn(code: str, msg: str) -> None:
        issues.append(Issue(Severity.WARNING, code, msg))

    def must_exist(rel: str, what: str, *, is_dir: bool = False) -> None:
        target = env_dir / rel
        ok = target.is_dir() if is_dir else target.is_file()
        if not ok:
            err("missing-path", f"{what} {rel!r} does not exist")

    if env_dir.name != m.id:
        warn("dir-name", f"directory name {env_dir.name!r} differs from manifest id {m.id!r}")

    # ---- uniqueness
    for label, values in (
        ("configuration", [c.id for c in m.configurations]),
        ("subtask", [t.id for t in m.tasks.subtasks]),
        ("role", [t.role for t in m.tasks.subtasks]),
        ("criterion", [c.id for c in m.grading.criteria]),
        ("hard-fail rule", [r.id for r in m.grading.hard_fail_rules]),
        ("runtime service", [s.name for s in m.runtime.services]),
    ):
        for dup in sorted(_duplicates(values)):
            err("duplicate-id", f"duplicate {label} id {dup!r}")

    # ---- task graph
    subtask_ids = {t.id for t in m.tasks.subtasks}
    for t in m.tasks.subtasks:
        for dep in t.depends_on:
            if dep not in subtask_ids:
                err("unknown-dependency", f"subtask {t.id!r} depends on unknown subtask {dep!r}")
            if dep == t.id:
                err("self-dependency", f"subtask {t.id!r} depends on itself")
    graph = {t.id: [d for d in t.depends_on if d in subtask_ids] for t in m.tasks.subtasks}
    if cycle := _find_cycle(graph):
        err("dependency-cycle", "subtask dependency cycle: " + " -> ".join(cycle))

    roles = {t.role for t in m.tasks.subtasks}
    for svc in m.runtime.services:
        if svc.owner_role is not None and svc.owner_role not in roles:
            err("unknown-role", f"service {svc.name!r} owned by unknown role {svc.owner_role!r}")
        if svc.environment_owned and svc.owner_role is not None:
            err("owner-conflict", f"service {svc.name!r} is environment-owned but has an owner")

    # ---- instructions per configuration
    config_ids = {c.id for c in m.configurations}
    for c in m.configurations:
        if c.agents == "whole":
            if c.id not in m.tasks.whole.instructions:
                err("missing-instructions", f"configuration {c.id!r} has no whole-task prompt")
        else:
            for t in m.tasks.subtasks:
                if c.id not in t.instructions:
                    err("missing-instructions", f"configuration {c.id!r} lacks {t.id!r} prompt")
    instruction_maps = [("whole task", m.tasks.whole.instructions)] + [
        (f"subtask {t.id!r}", t.instructions) for t in m.tasks.subtasks
    ]
    for owner, mapping in instruction_maps:
        for cfg, rel in mapping.items():
            if cfg not in config_ids:
                err("unknown-configuration", f"{owner} has instructions for unknown {cfg!r}")
            must_exist(rel, f"instructions for {owner} / {cfg}")

    # ---- grading
    total_weight = sum(c.weight for c in m.grading.criteria)
    if not math.isclose(total_weight, 1.0, abs_tol=1e-9):
        err("criterion-weights", f"criterion weights sum to {total_weight:g}, expected 1")
    if not m.grading.seeds:
        err("no-seeds", "grading.seeds is empty")

    # ---- isolation: grader-only paths never overlap agent-visible paths
    hidden = list(m.grader_only_paths)
    agent_visible = {
        "repo": m.repo.path,
        "shared contracts": m.tasks.shared_contracts,
        "runtime compose file": m.runtime.compose,
        **{
            f"instructions ({owner} / {cfg})": rel
            for owner, mp in instruction_maps
            for cfg, rel in mp.items()
        },
    }
    for label, rel in agent_visible.items():
        for h in hidden:
            if _is_within(rel, h) or _is_within(h, rel):
                err("isolation", f"{label} {rel!r} overlaps grader-only path {h!r}")
    for label, rel in (
        ("grading entrypoint", m.grading.entrypoint),
        ("traceability table", m.grading.traceability),
    ):
        if not any(_is_within(rel, h) for h in hidden):
            err("isolation", f"{label} {rel!r} must live under a grader-only path")
    for h in hidden:
        if not (env_dir / h).exists():
            warn("missing-grader-path", f"grader-only path {h!r} does not exist yet")

    # ---- referenced files
    must_exist(m.repo.path, "repo", is_dir=True)
    must_exist(m.tasks.shared_contracts, "shared contracts")
    must_exist(m.runtime.compose, "runtime compose file")
    if not (env_dir / m.grading.entrypoint).exists():
        err("missing-path", f"grading entrypoint {m.grading.entrypoint!r} does not exist")
    must_exist(m.grading.traceability, "traceability table")
    for lock in m.repo.lockfiles:
        must_exist(f"{m.repo.path}/{lock}", "lockfile")

    # ---- budgets
    per, tot = m.budgets.per_agent, m.budgets.total
    for dim in ("tokens", "cost_usd", "wall_clock_s", "tool_calls"):
        a, b = getattr(per, dim), getattr(tot, dim)
        if a is not None and b is not None and a > b:
            err("budget", f"per-agent {dim} ({a}) exceeds total ({b})")

    # ---- freezing and hash
    if m.frozen and m.content_hash is None:
        err("frozen-unhashed", "frozen environment must set content_hash")
    if m.frozen and m.repo.commit is None:
        err("frozen-unpinned", "frozen environment must pin repo.commit")
    if m.content_hash is not None:
        actual = compute_content_hash(env_dir)
        if actual != m.content_hash:
            err(
                "content-hash", f"content_hash mismatch: manifest {m.content_hash}, actual {actual}"
            )

    return issues


def validate_environment(env_dir: Path) -> tuple[EnvironmentManifest | None, list[Issue]]:
    """Schema + semantic validation. Schema failures are reported as a single error issue."""
    try:
        manifest = load_manifest(env_dir)
    except ManifestError as exc:
        return None, [Issue(Severity.ERROR, "schema", str(exc))]
    return manifest, check_manifest(env_dir, manifest)
